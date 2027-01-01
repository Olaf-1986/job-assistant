from __future__ import annotations

import asyncio
import imaplib
import socket
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import fastapi.routing
import httpx
import pytest
from job_assistant.capture import create_app
from job_assistant.cli import (
    QuickSource,
    QuickWindow,
    _fetch_all_sources,
    _fetch_source,
    app,
    fetch,
    fetch_all,
    linkedin_fetch,
    linkedin_posts_fetch,
    qf_app,
    quick_fetch,
    shortlist,
    telegram_fetch,
)
from job_assistant.config import load_preferences
from job_assistant.linkedin_queue import linkedin_pipeline_outcome, open_next_pending
from job_assistant.models import BatchStats, NormalizedVacancy
from job_assistant.normalize import normalize_records
from job_assistant.paths import output_paths
from job_assistant.persistence import read_headhunter_raw, read_linkedin_manual_raw, rebuild_from_authoritative_sources
from job_assistant.shortlist_history import HISTORY_MARKER
from job_assistant.sources import load_statuses
from job_assistant.telegram_parser import parse_telegram_message
from job_assistant.utils import read_json, write_json
from typer.testing import CliRunner

from tests.fixtures.headhunter_records import HEADHUNTER_RESPONSE
from tests.fixtures.telegram_messages import ORDINARY_VACANCY

runner = CliRunner()


@pytest.mark.parametrize(
    ("window", "days"),
    [("1d", 1), ("2d", 2), ("3d", 3), ("1w", 7), ("10d", 10), ("2w", 14), ("3w", 21), ("1m", 30)],
)
def test_quick_fetch_window_aliases(window, days):
    assert QuickWindow(window).days == days


@pytest.mark.parametrize("source, stage", [("tg", telegram_fetch), ("lj", linkedin_fetch)])
def test_quick_fetch_ten_days_scopes_collection_and_publication(source, stage):
    calls = []

    class RecordingContext:
        meta = {}

        def invoke(self, callback, **kwargs):
            calls.append((callback, kwargs))

    quick_fetch(RecordingContext(), QuickWindow("10d"), QuickSource(source), 5, False)
    assert [callback for callback, _ in calls] == [stage, shortlist]
    assert calls[0][1]["since_days"] == calls[1][1]["since_days"] == 10
    assert calls[0][1]["limit"] is None
    assert calls[0][1]["shortlist_size"] == calls[1][1]["size"] == 5
    assert calls[1][1]["source"] == QuickSource(source).name


def test_qf_entrypoint_exposes_quick_fetch_as_root_command(monkeypatch):
    callbacks = []
    monkeypatch.setattr("job_assistant.cli.typer.run", callbacks.append)

    qf_app()

    assert callbacks == [quick_fetch]


def test_quick_fetch_all_composes_explicit_source_workflows():
    calls = []

    class RecordingContext:
        meta = {}

        def invoke(self, callback, **kwargs):
            calls.append((callback, kwargs))

    quick_fetch(RecordingContext(), QuickWindow.three_days, QuickSource.all, 25, False)

    assert [callback for callback, _ in calls] == [
        fetch_all,
        linkedin_fetch,
        linkedin_posts_fetch,
        telegram_fetch,
        shortlist,
    ]
    assert calls[0][1]["last"].days == 3
    assert calls[1][1]["limit"] is None
    assert calls[1][1]["recheck_shortlist"] is True
    assert calls[1][1]["since_days"] == 3
    assert calls[2][1]["since_days"] == 3
    assert all(kwargs.get("shortlist_size", kwargs.get("size")) == 25 for _, kwargs in calls)
    assert calls[-1][1]["source"] is None


def test_quick_fetch_hh_does_not_run_email_or_manual_sources():
    calls = []

    class RecordingContext:
        meta = {}

        def invoke(self, callback, **kwargs):
            calls.append((callback, kwargs))

    quick_fetch(RecordingContext(), QuickWindow.one_month, QuickSource.headhunter, 10, True)

    assert [callback for callback, _ in calls] == [fetch, shortlist]
    assert calls[0][1]["source"] == "headhunter"
    assert calls[0][1]["force"] is True
    assert calls[0][1]["shortlist_size"] == 10
    assert calls[0][1]["last"].days == 30
    assert calls[-1][1]["source"] == "headhunter"


def test_quick_fetch_li_builds_linkedin_only_shortlist():
    calls = []

    class RecordingContext:
        meta = {}

        def invoke(self, callback, **kwargs):
            calls.append((callback, kwargs))

    quick_fetch(RecordingContext(), QuickWindow.one_week, QuickSource.linkedin, 20, False)

    assert [callback for callback, _ in calls] == [linkedin_fetch, shortlist]
    assert calls[0][1]["limit"] is None
    assert calls[0][1]["recheck_shortlist"] is True
    assert calls[0][1]["since_days"] == 7
    assert {key: value for key, value in calls[-1][1].items() if key != "ctx"} == {
        "source": "linkedin",
        "size": 20,
        "include_seen": False,
        "since_days": 7,
    }


def test_shortlist_size_override_is_temporary(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    observed_sizes = []
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    def fake_rebuild(active_preferences, stats, **kwargs):
        observed_sizes.append(active_preferences.run.shortlist_size)
        return {}

    monkeypatch.setattr("job_assistant.cli.rebuild_from_authoritative_sources", fake_rebuild)

    result = runner.invoke(app, ["shortlist", "-n", "17"])

    assert result.exit_code == 0, result.output
    assert observed_sizes == [17]
    assert preferences.run.shortlist_size != 17


def test_linkedin_received_at_is_used_as_publication_fallback(tmp_path):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)
    write_json(
        paths["manual_imports"],
        [
            {
                "page_url": "https://www.linkedin.com/jobs/view/4452778909",
                "vacancy_title": "Business Analyst",
                "visible_text": "Business Analyst requirements and stakeholder management. " * 10,
                "source_label": "linkedin",
            }
        ],
    )
    write_json(
        paths["email_candidates"],
        [
            {
                "source": "linkedin",
                "external_id": "4452778909",
                "canonical_url": "https://www.linkedin.com/jobs/view/4452778909",
                "received_at": "2026-08-14T05:51:46+00:00",
                "status": "processed",
            }
        ],
    )

    raw = read_linkedin_manual_raw(preferences)
    vacancies = normalize_records(raw, preferences)

    assert vacancies[0].publication_date == datetime(2026, 8, 14, 5, 51, 46, tzinfo=UTC)


def test_linkedin_source_shortlist_excludes_hh_records(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)
    vacancies = [
        NormalizedVacancy(
            source=source,
            sources=[source],
            source_id=title,
            title=title,
            normalized_title=title.lower(),
            score=100,
            fetched_at=datetime(2026, 9, 1, tzinfo=UTC),
        )
        for source, title in [("headhunter", "HH Analyst"), ("linkedin", "LinkedIn Analyst")]
    ]
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    def fake_rebuild(*args, **kwargs):
        from job_assistant.export import export_all

        return export_all([], vacancies, args[0], args[1], [], **kwargs)

    monkeypatch.setattr("job_assistant.cli.rebuild_from_authoritative_sources", fake_rebuild)

    result = runner.invoke(app, ["shortlist", "--source", "li", "-n", "20"])

    assert result.exit_code == 0, result.output
    markdown = paths["linkedin_shortlist"].read_text(encoding="utf-8")
    assert "LinkedIn Analyst" in markdown
    assert "HH Analyst" not in markdown
    assert paths["combined_shortlist"].read_text(encoding="utf-8") == f"{markdown}\n{HISTORY_MARKER}\n"
    assert len(read_json(paths["combined_json"])) == 2
    assert not (paths["dir"] / "shortlist.md").exists()


def test_headhunter_source_shortlist_has_a_dedicated_output(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)
    vacancies = [
        NormalizedVacancy(
            source="headhunter",
            sources=["headhunter"],
            source_id="1",
            title="HH Analyst",
            normalized_title="hh analyst",
            score=100,
            fetched_at=datetime(2026, 9, 1, tzinfo=UTC),
        )
    ]
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    def fake_rebuild(*args, **kwargs):
        from job_assistant.export import export_all

        return export_all([], vacancies, args[0], args[1], [], **kwargs)

    monkeypatch.setattr("job_assistant.cli.rebuild_from_authoritative_sources", fake_rebuild)

    result = runner.invoke(app, ["shortlist", "--source", "hh"])

    assert result.exit_code == 0, result.output
    assert "HH Analyst" in paths["headhunter_shortlist"].read_text(encoding="utf-8")
    assert "HH Analyst" not in paths["linkedin_shortlist"].read_text(encoding="utf-8")


def test_deduplicated_shortlist_accumulates_only_published_identities(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)

    def vacancy(title: str, source_id: str) -> NormalizedVacancy:
        return NormalizedVacancy(
            source="headhunter",
            sources=["headhunter"],
            source_id=source_id,
            title=title,
            normalized_title=title.casefold(),
            score=100,
            fetched_at=datetime(2026, 9, 1, tzinfo=UTC),
        )

    first = vacancy("First Analyst", "1")
    second = vacancy("Second Analyst", "2")
    batches = iter([[first], [first, second]])
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr(
        "job_assistant.cli.prepare_authoritative_vacancies",
        lambda *args, **kwargs: ([], next(batches), 0),
    )

    initial = runner.invoke(app, ["shortlist-deduplicated", "-n", "10"])

    assert initial.exit_code == 0, initial.output
    assert read_json(paths["shortlist_history"])["keys"] == ["id:headhunter:1"]

    updated = runner.invoke(app, ["shortlist-deduplicated", "-n", "10"])

    assert updated.exit_code == 0, updated.output
    markdown = paths["deduplicated_shortlist"].read_text(encoding="utf-8")
    assert "Second Analyst" in markdown
    assert "First Analyst" not in markdown
    assert read_json(paths["shortlist_history"])["keys"] == ["id:headhunter:1", "id:headhunter:2"]


@pytest.mark.parametrize(
    "invalid_baseline",
    [
        "{malformed",
        '{"unexpected": "object"}',
        '[{"title": "missing required normalized vacancy fields"}]',
    ],
    ids=["malformed-json", "wrong-top-level", "invalid-record-schema"],
)
def test_deduplicated_shortlist_rejects_invalid_baseline_without_mutating_files(
    monkeypatch, tmp_path, invalid_baseline
):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)
    paths["dir"].mkdir(parents=True)
    paths["previous_combined_shortlist"].write_text(invalid_baseline, encoding="utf-8")
    paths["deduplicated_shortlist"].write_text("existing shortlist\n", encoding="utf-8")
    before_baseline = paths["previous_combined_shortlist"].read_bytes()
    before_shortlist = paths["deduplicated_shortlist"].read_bytes()
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    for _ in range(2):
        result = runner.invoke(app, ["shortlist-deduplicated", "-n", "10"])

        assert result.exit_code == 1
        assert "Invalid previous-combined baseline" in result.output
        assert paths["previous_combined_shortlist"].read_bytes() == before_baseline
        assert paths["deduplicated_shortlist"].read_bytes() == before_shortlist
        assert list(paths["dir"].glob("previous_combined_shortlist.json.corrupt-*")) == []
    assert not paths["shortlist_history"].exists()


def test_linkedin_source_shortlist_excludes_records_older_than_window(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)
    now = datetime.now(UTC)
    vacancies = [
        NormalizedVacancy(
            source="linkedin",
            sources=["linkedin"],
            source_id=title,
            title=title,
            normalized_title=title.lower(),
            publication_date=publication_date,
            score=100,
            fetched_at=now,
        )
        for title, publication_date in [
            ("Old LinkedIn Analyst", now - timedelta(days=8)),
            ("Fresh LinkedIn Analyst", now - timedelta(days=2)),
            ("Undated LinkedIn Analyst", None),
        ]
    ]
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    def fake_rebuild(*args, **kwargs):
        from job_assistant.export import export_all

        return export_all([], vacancies, args[0], args[1], [], **kwargs)

    monkeypatch.setattr("job_assistant.cli.rebuild_from_authoritative_sources", fake_rebuild)

    result = runner.invoke(app, ["shortlist", "--source", "li", "--since-days", "7", "-n", "20"])

    assert result.exit_code == 0, result.output
    markdown = paths["linkedin_shortlist"].read_text(encoding="utf-8")
    assert "Old LinkedIn Analyst" not in markdown
    assert "Fresh LinkedIn Analyst" in markdown
    assert "Undated LinkedIn Analyst" in markdown


@pytest.fixture(autouse=True)
def run_fastapi_sync_endpoints_inline(monkeypatch):
    async def run_inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(fastapi.routing, "run_in_threadpool", run_inline)


def post_to_app(app, url: str, base_url: str = "http://localhost", **kwargs) -> httpx.Response:
    async def post() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
            return await asyncio.wait_for(client.post(url, **kwargs), timeout=5)

    return asyncio.run(post())


def temp_preferences(tmp_path: Path):
    preferences = load_preferences()
    return preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )


def test_fetch_all_runs_exactly_headhunter():
    assert _fetch_all_sources() == ["headhunter"]


def test_linkedin_fetch_is_actionable_without_starting_playwright(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "job_assistant.cli.fetch_pending_linkedin",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Playwright fetch must not start")),
    )
    monkeypatch.setattr(
        "job_assistant.cli.run_login",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Playwright login must not start")),
    )
    raw, stats, skipped = _fetch_source(temp_preferences(tmp_path), "linkedin", force=False)
    assert raw == []
    assert skipped == "manual_or_explicit_playwright"
    assert "capture-server" in stats.errors[0]
    assert "Chromium extension" in stats.errors[0]
    assert "linkedin-fetch" in stats.errors[0]
    assert "Playwright never starts through `fetch` or `fetch-all`" in stats.errors[0]


def test_fetch_all_cli_never_starts_linkedin_playwright(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    automatic_sources: list[str] = []

    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr(
        "job_assistant.cli.fetch_pending_linkedin",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Playwright fetch must not start")),
    )
    monkeypatch.setattr(
        "job_assistant.cli.run_login",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Playwright login must not start")),
    )

    def fake_fetch_source(preferences, source, force, since_days=None):
        automatic_sources.append(source)
        return [], __import__("job_assistant.models", fromlist=["BatchStats"]).BatchStats(), None

    class EmailResult:
        candidates = []
        headhunter_raw = []
        stats = __import__("job_assistant.models", fromlist=["BatchStats"]).BatchStats()

    monkeypatch.setattr("job_assistant.cli._fetch_source", fake_fetch_source)
    monkeypatch.setattr("job_assistant.cli.sync_email_alerts", lambda *args, **kwargs: EmailResult())
    monkeypatch.setattr("job_assistant.cli.mark_status", lambda *args, **kwargs: None)
    monkeypatch.setattr("job_assistant.cli.rebuild_from_authoritative_sources", lambda *args, **kwargs: {})

    result = runner.invoke(app, ["fetch-all", "--force"])

    assert result.exit_code == 0, result.output
    assert automatic_sources == ["headhunter"]


@pytest.mark.parametrize(
    ("window", "expected_days"),
    [
        ("day", 1),
        ("2-days", 2),
        ("3-days", 3),
        ("week", 7),
        ("2-weeks", 14),
        ("3-weeks", 21),
        ("month", 30),
    ],
)
def test_fetch_all_last_window_applies_to_headhunter_and_email(monkeypatch, tmp_path, window, expected_days):
    preferences = temp_preferences(tmp_path)
    headhunter_windows: list[int | None] = []
    email_windows: list[int] = []

    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    def fake_fetch_source(preferences, source, force, since_days=None):
        headhunter_windows.append(since_days)
        return [], BatchStats(), None

    class EmailResult:
        candidates = []
        headhunter_raw = []
        stats = BatchStats()

    def fake_email_sync(preferences, since_days, *, include_applications=False, headhunter_snapshot, hh_access_blocked):
        assert include_applications is True
        assert headhunter_snapshot == [] and hh_access_blocked is False
        email_windows.append(since_days)
        return EmailResult()

    monkeypatch.setattr("job_assistant.cli._fetch_source", fake_fetch_source)
    monkeypatch.setattr("job_assistant.cli.sync_email_alerts", fake_email_sync)
    monkeypatch.setattr("job_assistant.cli.mark_status", lambda *args, **kwargs: None)
    monkeypatch.setattr("job_assistant.cli.rebuild_from_authoritative_sources", lambda *args, **kwargs: {})

    result = runner.invoke(app, ["fetch-all", "--force", "--last", window])

    assert result.exit_code == 0, result.output
    assert headhunter_windows == [expected_days]
    assert email_windows == [expected_days]


def test_fetch_all_skips_email_sync_when_email_is_disabled(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    disabled_sources = preferences.sources.model_copy(
        update={"email": preferences.sources.email.model_copy(update={"enabled": False})}
    )
    preferences = preferences.model_copy(update={"sources": disabled_sources})
    sync_calls: list[object] = []

    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr(
        "job_assistant.connectors.headhunter.HeadHunterConnector.fetch",
        lambda self: ([{"query": "email-disabled", "record": HEADHUNTER_RESPONSE["items"][0]}], BatchStats()),
    )
    monkeypatch.setattr("job_assistant.cli.sync_email_alerts", lambda *args, **kwargs: sync_calls.append(args))

    result = runner.invoke(app, ["fetch-all", "--force"])

    assert result.exit_code == 0, result.output
    assert sync_calls == []
    combined = read_json(preferences.outputs.output_dir() / preferences.outputs.combined_json_file)
    assert [(item["source"], item["source_id"]) for item in combined] == [
        ("headhunter", str(HEADHUNTER_RESPONSE["items"][0]["id"]))
    ]


def test_linkedin_source_status_is_explicit_queue_processing(tmp_path):
    status = load_statuses(temp_preferences(tmp_path))["linkedin"]
    assert status.enabled is True
    assert status.mode == "manual_or_explicit_playwright"
    assert status.priority == "explicit_queue_processing"


def test_capture_endpoint_authentication_payload_and_explicit_title_company(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    capture_app = create_app()
    payload = {
        "page_url": "https://linkedin.test/jobs/1",
        "document_title": "Fallback Browser Title",
        "vacancy_title": "LinkedIn System Analyst",
        "company": "LinkedIn Acme",
        "visible_text": (
            "Skip to search\nLinkedIn System Analyst\n"
            "Overview of the position and collaboration context.\n"
            "Requirements\nRequirements analysis, BPMN and API integrations are required for this role.\n"
            "This description contains enough substantive context for filtering and persistence.\n"
            "People also viewed\nRecommended jobs must not be imported."
        ),
        "selected_text": "",
        "hostname": "linkedin.test",
        "captured_at": "2026-01-01T00:00:00Z",
        "source_label": "linkedin",
    }
    assert post_to_app(capture_app, "/api/v1/manual-capture", json=payload).status_code == 401
    bad_payload = {**payload, "page_url": "file:///tmp/x"}
    assert (
        post_to_app(
            capture_app, "/api/v1/manual-capture", json=bad_payload, headers={"x-job-assistant-token": "secret"}
        ).status_code
        == 422
    )
    assert (
        post_to_app(
            capture_app, "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
        ).status_code
        == 200
    )

    combined = read_json(preferences.outputs.output_dir() / preferences.outputs.combined_json_file)
    assert combined[0]["source"] == "linkedin"
    assert combined[0]["title"] == "LinkedIn System Analyst"
    assert combined[0]["company"] == "LinkedIn Acme"
    assert combined[0]["requirements_text"].startswith("Requirements")
    assert "Recommended jobs" not in combined[0]["description_text"]
    manual = read_json(preferences.outputs.output_dir() / preferences.outputs.manual_imports_file)
    assert manual[0]["record"]["__source"] == "linkedin"


def test_linkedin_queue_capture_matches_by_job_id_and_updates_status(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    write_json(
        candidates_path,
        [
            {
                "source": "linkedin",
                "external_id": "111",
                "title": "LinkedIn Analyst",
                "company": "Queue Co",
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/111",
                "received_at": "2026-01-01T00:00:00+00:00",
                "message_id": "m1",
                "status": "pending",
            }
        ],
    )
    monkeypatch.setattr(
        "job_assistant.capture.open_next_pending",
        lambda prefs: {"opened": False, "queue_id": None, "url": None, "error": None},
    )

    payload = {
        "page_url": "https://www.linkedin.com/jobs/view/111/?trk=email",
        "document_title": "LinkedIn Analyst",
        "vacancy_title": "LinkedIn Analyst",
        "company": "Queue Co",
        "visible_text": "Business Analyst requirements analysis BPMN API integrations.",
        "selected_text": "",
        "hostname": "www.linkedin.com",
        "captured_at": "2026-01-02T00:00:00Z",
        "source_label": "linkedin",
    }
    result = post_to_app(
        create_app(), "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )

    assert result.status_code == 200
    assert result.json()["queue"]["matched"] is True
    candidates = read_json(candidates_path)
    assert candidates[0]["status"] == "processed"
    assert candidates[0]["captured_at"] == "2026-01-02T00:00:00Z"
    assert candidates[0]["pipeline_outcome"] in {"shortlisted", "blocked"}
    manual = read_json(preferences.outputs.output_dir() / preferences.outputs.manual_imports_file)
    assert len(manual) == 1
    assert manual[0]["record"]["__source"] == "linkedin"


def test_legacy_authoritative_records_get_source_tags_at_known_boundaries(tmp_path):
    preferences = temp_preferences(tmp_path)
    raw_path = preferences.outputs.output_dir() / preferences.outputs.raw_file
    manual_path = preferences.outputs.output_dir() / preferences.outputs.manual_imports_file
    write_json(raw_path, [{"query": "legacy", "record": {"id": "legacy-hh", "name": "Business Analyst"}}])
    write_json(manual_path, [{"query": "legacy", "record": {"page_url": "https://linkedin.test/jobs/1"}}])

    assert read_headhunter_raw(preferences)[0]["record"]["__source"] == "headhunter"
    assert read_linkedin_manual_raw(preferences)[0]["record"]["__source"] == "linkedin"


def test_authoritative_source_boundary_rejects_conflicting_source(tmp_path):
    preferences = temp_preferences(tmp_path)
    raw_path = preferences.outputs.output_dir() / preferences.outputs.raw_file
    write_json(raw_path, [{"query": "conflict", "record": {"__source": "linkedin"}}])

    with pytest.raises(ValueError, match="Conflicting source at HeadHunter raw store"):
        read_headhunter_raw(preferences)


def test_linkedin_queue_duplicate_capture_does_not_append_again(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    write_json(
        preferences.outputs.output_dir() / preferences.outputs.email_candidates_file,
        [
            {
                "source": "linkedin",
                "external_id": "222",
                "title": "LinkedIn Analyst",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/222",
                "received_at": None,
                "message_id": "m2",
                "status": "pending",
            }
        ],
    )
    monkeypatch.setattr(
        "job_assistant.capture.open_next_pending",
        lambda prefs: {"opened": False, "queue_id": None, "url": None, "error": None},
    )
    payload = {
        "page_url": "https://www.linkedin.com/jobs/view/222",
        "document_title": "LinkedIn Analyst",
        "vacancy_title": "LinkedIn Analyst",
        "company": "Acme",
        "visible_text": "Business Analyst requirements analysis BPMN API integrations.",
        "selected_text": "",
        "hostname": "www.linkedin.com",
        "captured_at": "2026-01-02T00:00:00Z",
        "source_label": "linkedin",
    }
    capture_app = create_app()

    first = post_to_app(
        capture_app, "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )
    second = post_to_app(
        capture_app, "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )

    assert first.json()["status"] == "saved"
    assert second.json()["status"] == "duplicate"
    manual = read_json(preferences.outputs.output_dir() / preferences.outputs.manual_imports_file)
    assert len(manual) == 1


def test_linkedin_queue_unmatched_capture_preserves_queue_and_imports(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    candidates = [
        {
            "source": "linkedin",
            "external_id": "333",
            "title": "Queued",
            "company": None,
            "location": None,
            "canonical_url": "https://www.linkedin.com/jobs/view/333",
            "received_at": None,
            "message_id": "m3",
            "status": "pending",
        }
    ]
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    write_json(candidates_path, candidates)
    payload = {
        "page_url": "https://www.linkedin.com/jobs/view/999",
        "document_title": "Other Analyst",
        "vacancy_title": "Other Analyst",
        "company": "Acme",
        "visible_text": "Business Analyst requirements analysis BPMN API integrations.",
        "selected_text": "",
        "hostname": "www.linkedin.com",
        "captured_at": "2026-01-02T00:00:00Z",
        "source_label": "linkedin",
    }

    result = post_to_app(
        create_app(), "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )

    assert result.status_code == 200
    assert result.json()["queue"]["matched"] is False
    assert read_json(candidates_path) == candidates
    assert len(read_json(preferences.outputs.output_dir() / preferences.outputs.manual_imports_file)) == 1


def test_linkedin_queue_capture_invokes_pipeline(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    write_json(
        preferences.outputs.output_dir() / preferences.outputs.email_candidates_file,
        [
            {
                "source": "linkedin",
                "external_id": "444",
                "title": "Queued",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/444",
                "received_at": None,
                "message_id": "m4",
                "status": "pending",
            }
        ],
    )
    monkeypatch.setattr(
        "job_assistant.capture.open_next_pending",
        lambda prefs: {"opened": False, "queue_id": None, "url": None, "error": None},
    )
    calls = []
    monkeypatch.setattr(
        "job_assistant.capture.rebuild_with_authoritative_vacancies",
        lambda prefs, stats: calls.append((prefs, stats)) or ({}, []),
    )
    payload = {
        "page_url": "https://www.linkedin.com/jobs/view/444",
        "document_title": "Queued",
        "vacancy_title": "Queued",
        "company": "Acme",
        "visible_text": "Business Analyst requirements analysis BPMN API integrations.",
        "selected_text": "",
        "hostname": "www.linkedin.com",
        "captured_at": "2026-01-02T00:00:00Z",
        "source_label": "linkedin",
    }

    result = post_to_app(
        create_app(), "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )

    assert result.status_code == 200
    assert len(calls) == 1
    assert calls[0][1].raw_records_received == 1


def test_linkedin_capture_processed_blocked_outcome_and_opens_next(monkeypatch, tmp_path):
    from job_assistant.export import export_all

    preferences = temp_preferences(tmp_path)
    prior = normalize_records(
        [{"query": "Business Analyst", "record": {"__source": "headhunter", **HEADHUNTER_RESPONSE["items"][0]}}],
        preferences,
    )
    export_all([], prior, preferences, BatchStats(), ["Business Analyst"])
    history_path = output_paths(preferences)["shortlist_history"]
    history_before = history_path.read_bytes()
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    write_json(
        candidates_path,
        [
            {
                "source": "linkedin",
                "external_id": "555",
                "title": "Software Developer",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/555",
                "received_at": None,
                "message_id": "m5",
                "status": "opened",
            },
            {
                "source": "linkedin",
                "external_id": "666",
                "title": "Next",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/666",
                "received_at": None,
                "message_id": "m6",
                "status": "pending",
            },
        ],
    )
    monkeypatch.setattr("job_assistant.linkedin_queue.open_url_default_browser", lambda url: (True, None))
    payload = {
        "page_url": "https://www.linkedin.com/jobs/view/555",
        "document_title": "Software Developer",
        "vacancy_title": "Software Developer",
        "company": "Acme",
        "visible_text": "Python developer engineer coding implementation.",
        "selected_text": "",
        "hostname": "www.linkedin.com",
        "captured_at": "2026-01-02T00:00:00Z",
        "source_label": "linkedin",
    }

    result = post_to_app(
        create_app(), "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )

    assert result.status_code == 200, result.text
    body = result.json()
    assert body["next_opened"] is True
    assert body["next_queue_id"] == 2
    candidates = read_json(candidates_path)
    assert candidates[0]["status"] == "processed"
    assert candidates[0]["pipeline_outcome"] == "blocked"
    assert candidates[0]["blocker_reasons"]
    assert candidates[1]["status"] == "opened"
    combined = read_json(output_paths(preferences)["combined_json"])
    card = next(
        item
        for item in combined
        if item.get("source") == "linkedin"
        and any("/jobs/view/555" in str(url) for url in [item.get("source_url"), *item.get("source_urls", [])])
    )
    assert candidates[0]["score"] == card["score"]
    assert candidates[0]["blocker_reasons"] == card["blocker_reasons"]
    assert history_path.read_bytes() == history_before


def test_linkedin_pipeline_outcome_uses_computed_vacancy_without_reading_combined_json(monkeypatch):
    vacancy = NormalizedVacancy(
        source="linkedin",
        sources=["linkedin"],
        source_id="555",
        source_url="https://www.linkedin.com/jobs/view/555",
        source_urls=["https://www.linkedin.com/jobs/view/555"],
        title="Software Developer",
        normalized_title="software developer",
        fetched_at=datetime.now(UTC),
        blocker=True,
        blocker_reasons=["clearly irrelevant profession before description evaluation"],
        score=0,
    )
    monkeypatch.setattr(
        "job_assistant.linkedin_queue.read_json_strict", lambda *args: pytest.fail("unexpected file read")
    )

    assert linkedin_pipeline_outcome([vacancy], "555") == {
        "pipeline_outcome": "blocked",
        "score": 0,
        "blocker_reasons": ["clearly irrelevant profession before description evaluation"],
    }


def test_linkedin_capture_preserves_processed_result_when_next_open_fails(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    token_path = tmp_path / "token"
    token_path.write_text("secret", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    write_json(
        candidates_path,
        [
            {
                "source": "linkedin",
                "external_id": "777",
                "title": "LinkedIn Analyst",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/777",
                "received_at": None,
                "message_id": "m7",
                "status": "pending",
            },
            {
                "source": "linkedin",
                "external_id": "888",
                "title": "Next",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/888",
                "received_at": None,
                "message_id": "m8",
                "status": "pending",
            },
        ],
    )
    monkeypatch.setattr("job_assistant.linkedin_queue.open_url_default_browser", lambda url: (False, "mock failure"))
    payload = {
        "page_url": "https://www.linkedin.com/jobs/view/777",
        "document_title": "LinkedIn Analyst",
        "vacancy_title": "LinkedIn Analyst",
        "company": "Acme",
        "visible_text": "Business Analyst requirements analysis BPMN API integrations.",
        "selected_text": "",
        "hostname": "www.linkedin.com",
        "captured_at": "2026-01-02T00:00:00Z",
        "source_label": "linkedin",
    }

    result = post_to_app(
        create_app(), "/api/v1/manual-capture", json=payload, headers={"x-job-assistant-token": "secret"}
    )

    assert result.status_code == 200, result.text
    body = result.json()
    assert body["next_opened"] is False
    assert "next_open_failed" in body["warning"]
    candidates = read_json(candidates_path)
    assert candidates[0]["status"] == "processed"
    assert candidates[1]["status"] == "pending"
    assert candidates[1]["last_open_error"] == "mock failure"


def test_linkedin_queue_command_rejects_malformed_entries(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    original = [
        {
            "source": "linkedin",
            "external_id": "",
            "title": "Broken",
            "company": None,
            "location": None,
            "canonical_url": "https://www.linkedin.com/jobs/view/",
            "received_at": None,
            "message_id": "m5",
            "status": "pending",
        }
    ]
    write_json(candidates_path, original)

    result = runner.invoke(app, ["linkedin-queue", "--status"])

    assert result.exit_code == 1
    assert "Invalid LinkedIn queue" in result.output
    assert read_json(candidates_path) == original


@pytest.mark.parametrize("initial_status", ["pending", "manual_capture_required"])
def test_linkedin_queue_next_open_opens_first_pending_and_marks_opened(monkeypatch, tmp_path, initial_status):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    opened = []
    monkeypatch.setattr(
        "job_assistant.linkedin_queue.open_url_default_browser", lambda url: opened.append(url) or (True, None)
    )
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    write_json(
        candidates_path,
        [
            {
                "source": "linkedin",
                "external_id": "111",
                "title": "First",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/111",
                "received_at": None,
                "message_id": "m1",
                "status": initial_status,
            },
            {
                "source": "linkedin",
                "external_id": "222",
                "title": "Second",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/222",
                "received_at": None,
                "message_id": "m2",
                "status": "pending",
            },
        ],
    )

    result = runner.invoke(app, ["linkedin-queue", "--next", "--open"])

    assert result.exit_code == 0, result.output
    assert opened == ["https://www.linkedin.com/jobs/view/111"]
    candidates = read_json(candidates_path)
    assert candidates[0]["status"] == "opened"
    assert candidates[0]["opened_at"]
    assert "Opened https://www.linkedin.com/jobs/view/111" in result.output


def test_linkedin_queue_open_requires_next(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    write_json(preferences.outputs.output_dir() / preferences.outputs.email_candidates_file, [])

    result = runner.invoke(app, ["linkedin-queue", "--open"])

    assert result.exit_code == 1
    assert "--open is only supported" in result.output


def test_linkedin_queue_open_failure_remains_pending_retryable(tmp_path):
    preferences = temp_preferences(tmp_path)
    candidates_path = preferences.outputs.output_dir() / preferences.outputs.email_candidates_file
    write_json(
        candidates_path,
        [
            {
                "source": "linkedin",
                "external_id": "111",
                "title": "First",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/111",
                "received_at": None,
                "message_id": "m1",
                "status": "pending",
            }
        ],
    )

    result = open_next_pending(preferences, opener=lambda url: (False, "mock open failed"))

    candidates = read_json(candidates_path)
    assert result["opened"] is False
    assert candidates[0]["status"] == "pending"
    assert candidates[0]["last_open_error"] == "mock open failed"


def test_linkedin_queue_open_no_pending(tmp_path):
    preferences = temp_preferences(tmp_path)
    write_json(
        preferences.outputs.output_dir() / preferences.outputs.email_candidates_file,
        [
            {
                "source": "linkedin",
                "external_id": "111",
                "title": "First",
                "company": None,
                "location": None,
                "canonical_url": "https://www.linkedin.com/jobs/view/111",
                "received_at": None,
                "message_id": "m1",
                "status": "opened",
            }
        ],
    )

    result = open_next_pending(preferences, opener=lambda url: (_ for _ in ()).throw(AssertionError("should not open")))

    assert result == {"opened": False, "queue_id": None, "url": None, "error": None}


def test_manual_capture_normalization_uses_explicit_title_company(tmp_path):
    preferences = temp_preferences(tmp_path)
    vacancies = normalize_records(
        [
            {
                "query": "manual_capture",
                "record": {
                    "__source": "linkedin",
                    "source_label": "linkedin",
                    "page_url": "https://linkedin.test/jobs/1",
                    "document_title": "Browser Title",
                    "vacancy_title": "System Analyst",
                    "company": "Acme",
                    "visible_text": "Requirements and UML documentation",
                    "hostname": "linkedin.test",
                    "captured_at": "now",
                },
            }
        ],
        preferences,
    )
    assert vacancies[0].source == "linkedin"
    assert vacancies[0].title == "System Analyst"
    assert vacancies[0].company == "Acme"
    assert vacancies[0].imported_manually is True


def test_rebuild_uses_only_headhunter_raw_and_linkedin_captures(tmp_path):
    preferences = temp_preferences(tmp_path)
    paths = {
        "raw": preferences.outputs.output_dir() / preferences.outputs.raw_file,
        "manual": preferences.outputs.output_dir() / preferences.outputs.manual_imports_file,
        "combined": preferences.outputs.output_dir() / preferences.outputs.combined_json_file,
    }
    hh_raw = [{"query": "Business Analyst", "sample": "remote", "record": HEADHUNTER_RESPONSE["items"][0]}]
    write_json(paths["raw"], hh_raw)
    write_json(
        paths["manual"],
        [
            {
                "query": "manual_capture",
                "record": {
                    "__source": "manual_capture",
                    "source_label": "linkedin",
                    "page_url": "https://linkedin.test/jobs/2",
                    "document_title": "Old",
                    "vacancy_title": "LinkedIn Analyst",
                    "company": "LinkedIn Co",
                    "visible_text": "Requirements analysis, BPMN and API integrations.",
                    "hostname": "linkedin.test",
                    "captured_at": "now",
                },
            },
            {
                "query": "manual_capture",
                "record": {
                    "__source": "manual_capture",
                    "source_label": "other",
                    "page_url": "https://other.test/jobs/1",
                    "document_title": "Other Analyst",
                    "visible_text": "Requirements BPMN API",
                    "hostname": "other.test",
                    "captured_at": "now",
                },
            },
        ],
    )
    write_json(
        paths["combined"],
        [
            {"source": "wellfound_browser", "title": "Stale Fixture", "source_url": "https://wellfound.com/jobs/1"},
            {"source": "habr_browser", "title": "Stale Habr"},
        ],
    )

    rebuild_from_authoritative_sources(preferences)

    combined = read_json(paths["combined"])
    assert {item["source"] for item in combined} == {"headhunter", "linkedin"}
    assert all("wellfound" not in str(item).lower() and "habr" not in str(item).lower() for item in combined)


def test_headhunter_refresh_preserves_linkedin_capture(tmp_path):
    preferences = temp_preferences(tmp_path)
    manual_path = preferences.outputs.output_dir() / preferences.outputs.manual_imports_file
    combined_path = preferences.outputs.output_dir() / preferences.outputs.combined_json_file
    write_json(
        manual_path,
        [
            {
                "query": "manual_capture",
                "record": {
                    "__source": "manual_capture",
                    "source_label": "linkedin",
                    "page_url": "https://linkedin.test/jobs/2",
                    "document_title": "Old",
                    "vacancy_title": "LinkedIn Analyst",
                    "company": "LinkedIn Co",
                    "visible_text": "Requirements analysis, BPMN and API integrations.",
                    "hostname": "linkedin.test",
                    "captured_at": "now",
                },
            }
        ],
    )

    rebuild_from_authoritative_sources(
        preferences,
        headhunter_raw=[{"query": "Business Analyst", "sample": "remote", "record": HEADHUNTER_RESPONSE["items"][0]}],
    )

    sources = {item["source"] for item in read_json(combined_path)}
    assert sources == {"headhunter", "linkedin"}


def test_failed_headhunter_run_does_not_replace_valid_linkedin_data(tmp_path):
    preferences = temp_preferences(tmp_path)
    manual_path = preferences.outputs.output_dir() / preferences.outputs.manual_imports_file
    combined_path = preferences.outputs.output_dir() / preferences.outputs.combined_json_file
    write_json(
        manual_path,
        [
            {
                "query": "manual_capture",
                "record": {
                    "__source": "manual_capture",
                    "source_label": "linkedin",
                    "page_url": "https://linkedin.test/jobs/2",
                    "document_title": "Old",
                    "vacancy_title": "LinkedIn Analyst",
                    "company": "LinkedIn Co",
                    "visible_text": "Requirements analysis, BPMN and API integrations.",
                    "hostname": "linkedin.test",
                    "captured_at": "now",
                },
            }
        ],
    )
    rebuild_from_authoritative_sources(preferences)

    before = read_json(combined_path)
    assert {item["source"] for item in before} == {"linkedin"}
    raw, stats, skipped = _fetch_source(preferences, "linkedin", force=False)
    assert raw == []
    assert skipped == "manual_or_explicit_playwright"
    assert read_json(combined_path) == before


@pytest.mark.parametrize("command", [["fetch", "--source", "headhunter", "--force"], ["fetch-all", "--force"]])
@pytest.mark.parametrize("partial_response", [False, True])
def test_failed_headhunter_refresh_preserves_authoritative_stores(monkeypatch, tmp_path, command, partial_response):
    preferences = temp_preferences(tmp_path)
    preferences.sources.email.enabled = False
    raw_path = preferences.outputs.output_dir() / preferences.outputs.raw_file
    manual_path = preferences.outputs.output_dir() / preferences.outputs.manual_imports_file
    combined_path = preferences.outputs.output_dir() / preferences.outputs.combined_json_file
    hh_raw = [{"query": "Business Analyst", "sample": "remote", "record": HEADHUNTER_RESPONSE["items"][0]}]
    write_json(raw_path, hh_raw)
    write_json(
        manual_path,
        [
            {
                "query": "manual_capture",
                "record": {
                    "__source": "manual_capture",
                    "source_label": "linkedin",
                    "page_url": "https://linkedin.test/jobs/2",
                    "document_title": "Old",
                    "vacancy_title": "LinkedIn Analyst",
                    "company": "LinkedIn Co",
                    "visible_text": "Requirements analysis, BPMN and API integrations.",
                    "hostname": "linkedin.test",
                    "captured_at": "now",
                },
            }
        ],
    )
    telegram_path = output_paths(preferences)["telegram_raw"]
    telegram_record = parse_telegram_message(ORDINARY_VACANCY, preferences).target_records[0]
    write_json(telegram_path, [{"query": "telegram:test", "record": telegram_record}])
    rebuild_from_authoritative_sources(preferences)
    before = read_json(combined_path)
    before_manual = read_json(manual_path)
    before_telegram = read_json(telegram_path)

    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    def failed_fetch(self):
        from job_assistant.models import BatchStats

        partial = [{"query": "partial", "record": {**HEADHUNTER_RESPONSE["items"][0], "id": "partial-new"}}]
        return partial if partial_response else [], BatchStats(errors=["mock_headhunter_failure"])

    monkeypatch.setattr("job_assistant.connectors.headhunter.HeadHunterConnector.fetch", failed_fetch)
    result = runner.invoke(app, command)

    assert result.exit_code == 0, result.output
    after = read_json(combined_path)
    assert [(item["source"], item["title"], item.get("company")) for item in after] == [
        (item["source"], item["title"], item.get("company")) for item in before
    ]
    assert read_json(manual_path) == before_manual
    assert read_json(telegram_path) == before_telegram
    assert read_json(raw_path) == [
        {
            "query": "Business Analyst",
            "sample": "remote",
            "record": {"__source": "headhunter", **HEADHUNTER_RESPONSE["items"][0]},
        }
    ]


@pytest.mark.parametrize(
    ("text", "status", "reason"),
    [
        (
            "Requirements analysis and stakeholder management for remote business analysts.",
            "expired",
            "LinkedIn vacancy is no longer accepting applications",
        ),
        (
            "Exigences, expérience, responsabilités et compétences. " * 10,
            "captured",
            "unsupported LinkedIn job-content language: fr",
        ),
    ],
)
def test_shared_pipeline_preserves_linkedin_blocker_after_cross_source_merge(tmp_path, text, status, reason):
    preferences = temp_preferences(tmp_path)
    paths = output_paths(preferences)
    shared_url = "https://www.linkedin.com/jobs/view/9001"
    write_json(
        paths["raw"],
        [{"query": "test", "record": {**HEADHUNTER_RESPONSE["items"][0], "alternate_url": shared_url}}],
    )
    write_json(
        paths["manual_imports"],
        [
            {
                "query": "test",
                "record": {
                    "__source": "linkedin",
                    "page_url": shared_url,
                    "vacancy_title": "Business Analyst",
                    "company": "Acme",
                    "visible_text": text,
                    "linkedin_status": status,
                },
            }
        ],
    )

    for _ in range(2):
        summary = rebuild_from_authoritative_sources(preferences)
        combined = read_json(paths["combined_json"])

        assert len(combined) == 1
        assert combined[0]["sources"] == ["headhunter", "linkedin"]
        assert combined[0]["blocker"] is True
        assert reason in combined[0]["blocker_reasons"]
        assert text.strip() in combined[0]["description_text"]
        assert summary["duplicates_merged"] == 1
        assert summary["blocked_count"] == 1
        assert summary["shortlist_count"] == 0
        assert reason in paths["blocked"].read_text(encoding="utf-8")
        assert shared_url not in paths["combined_shortlist"].read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "email_error",
    [
        imaplib.IMAP4.error("imap failure password=SYNTHETIC"),
        ssl.SSLError("ssl failure secret=SYNTHETIC"),
        socket.gaierror(-2, "network failure token=SYNTHETIC"),
    ],
)
def test_fetch_all_isolates_email_failures_and_finishes_pipeline(monkeypatch, tmp_path, email_error):
    preferences = temp_preferences(tmp_path)
    combined_path = preferences.outputs.output_dir() / preferences.outputs.combined_json_file
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr(
        "job_assistant.connectors.headhunter.HeadHunterConnector.fetch",
        lambda self: (
            [{"query": "Business Analyst", "sample": "remote", "record": HEADHUNTER_RESPONSE["items"][0]}],
            BatchStats(requests_made=1, raw_records_received=1),
        ),
    )
    monkeypatch.setattr(
        "job_assistant.cli.sync_email_alerts",
        lambda *args, **kwargs: (_ for _ in ()).throw(email_error),
    )

    result = runner.invoke(app, ["fetch-all", "--force"])

    assert result.exit_code == 0, result.output
    after = read_json(combined_path)
    assert [(item["source"], item["source_id"]) for item in after] == [
        ("headhunter", str(HEADHUNTER_RESPONSE["items"][0]["id"]))
    ]
    assert "errors" in result.output
    assert "email request=imap_sync" in result.output
    assert "SYNTHETIC" not in result.output
    assert "=REDACTED" in result.output
    email_status = load_statuses(preferences)["email"]
    assert email_status.status == "error"
    assert email_status.last_error is not None
    assert "SYNTHETIC" not in email_status.last_error
    assert "=REDACTED" in email_status.last_error


@pytest.mark.parametrize(
    "email_error",
    [
        imaplib.IMAP4.error("imap failure password=SYNTHETIC"),
        ssl.SSLError("ssl failure secret=SYNTHETIC"),
        socket.gaierror(-2, "network failure token=SYNTHETIC"),
    ],
)
def test_email_sync_cli_sanitizes_ordinary_email_failures(monkeypatch, tmp_path, email_error):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr(
        "job_assistant.cli.sync_email_alerts",
        lambda *args, **kwargs: (_ for _ in ()).throw(email_error),
    )

    result = runner.invoke(app, ["email-sync", "--since-days", "30"])

    assert result.exit_code == 1
    assert "Email sync failed:" in result.output
    assert "SYNTHETIC" not in result.output
    assert "=REDACTED" in result.output
    assert "Traceback" not in result.output


def test_email_sync_cli_dry_run_does_not_require_live_services(monkeypatch, tmp_path):
    preferences = temp_preferences(tmp_path)
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    class Result:
        candidates = []
        headhunter_raw = []
        linkedin_queue_count = 0
        processed_message_count = 0
        stats = __import__("job_assistant.models", fromlist=["BatchStats"]).BatchStats()
        dry_run = True

    monkeypatch.setattr("job_assistant.cli.sync_email_alerts", lambda *args, **kwargs: Result())
    result = runner.invoke(app, ["email-sync", "--since-days", "30", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "dry-run:" in result.output
    assert "True" in result.output
