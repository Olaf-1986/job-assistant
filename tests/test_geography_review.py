import csv
from datetime import UTC, datetime, timedelta
from itertools import permutations

import pytest
from job_assistant import cli
from job_assistant.config import load_preferences
from job_assistant.deduplicate import deduplicate_vacancies
from job_assistant.filters import apply_filters
from job_assistant.models import NormalizedVacancy
from job_assistant.paths import output_paths
from job_assistant.shortlist import sorted_shortlist
from job_assistant.shortlist_history import ShortlistHistory
from job_assistant.utils import read_json_strict, write_json
from typer.testing import CliRunner

from tests.fixtures.headhunter_records import REMOTE_BA

POSTED = datetime(2026, 11, 1, tzinfo=UTC)
GEORGIA = "Remote only from Georgia."
GERMANY = "Remote only from Germany."
BODY = "We gather business requirements and document business processes with stakeholders. " * 4


def _version(location=None, **kwargs):
    fields = dict(
        source="linkedin",
        source_id="test",
        source_url="https://www.linkedin.com/jobs/view/121",
        title="Business Analyst",
        normalized_title="business analyst",
        work_mode="remote",
        description_text=BODY,
        location_restrictions=[location] if location else [],
        publication_date=POSTED,
        fetched_at=POSTED + timedelta(days=12),
    )
    return NormalizedVacancy(**(fields | kwargs))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("freshness", ["missing", "equal", "naive", "received", "partial"])
def test_unresolved_copy_conflict_uses_structured_location_not_read_order(reverse, freshness):
    later = POSTED + timedelta(days=1)
    left = _version("Georgia")
    right = _version(
        "Germany",
        publication_date={"missing": None, "equal": POSTED, "naive": later.replace(tzinfo=None)}.get(freshness, later),
        source_metadata={"publication_date_basis": "received"} if freshness == "received" else {},
        description_completeness="incomplete" if freshness == "partial" else "complete",
    )
    jobs, count = deduplicate_vacancies([right, left] if reverse else [left, right])
    assert count == 1
    result = apply_filters(jobs, load_preferences())[0]
    assert {tuple(v.location_restrictions) for v in result.geography_conflict_versions} == {("Georgia",), ("Germany",)}
    assert not result.blocker
    assert result.international_remote_eligibility is None
    assert sorted_shortlist(jobs, 5, include_seen=True) == []


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_reliably_new_complete_version_resolves_older_tied_conflict_for_all_orders(order):
    copies = [
        _version(description_text=BODY + GERMANY),
        _version(description_text=BODY + "Remote worldwide."),
        _version("Georgia", publication_date=POSTED + timedelta(days=1)),
    ]
    jobs, _ = deduplicate_vacancies([copies[i] for i in order])
    result = apply_filters(jobs, load_preferences())[0]
    assert not result.geography_conflict_versions
    assert result.international_remote_eligibility == "explicit_allowed_location"
    assert result.description_text == BODY
    assert sorted_shortlist(jobs, 5) == [result]


@pytest.mark.parametrize("copy", ["no second copy", "unknown", "alternative", "different vacancy"])
def test_unknown_or_alternative_is_not_an_opposing_version(copy):
    alternative = _version(description_text=BODY + "Remote only from Germany or Georgia.")
    records = {
        "no second copy": [],
        "unknown": [_version()],
        "alternative": [_version("Georgia")],
        "different vacancy": [
            _version(
                "Germany",
                source_id="other",
                source_url="https://www.linkedin.com/jobs/view/9",
                description_text=GERMANY,
            ),
        ],
    }
    jobs, _ = deduplicate_vacancies([alternative, *records[copy]])
    apply_filters(jobs, load_preferences())
    assert not any(job.geography_conflict_versions for job in jobs)
    assert jobs[0] in sorted_shortlist(jobs, 5)


@pytest.mark.parametrize("command", ["shortlist", "shortlist-deduplicated"])
def test_saved_sources_publish_two_copies_for_review_but_not_for_delivery(tmp_path, monkeypatch, command):
    prefs = load_preferences()
    prefs.outputs.directory = str(tmp_path)
    paths = output_paths(prefs)
    monkeypatch.setattr(cli, "load_preferences", lambda: prefs)
    hh = {**REMOTE_BA, "description": f"<p>{BODY}{GERMANY}</p>", "published_at": None}
    tg_url = "https://t.me/fixture/121"
    tg = {
        "__source": "telegram",
        "message_url": tg_url,
        "channel_id": 21,
        "message_id": 121,
        "title": hh["name"],
        "company": hh["employer"]["name"],
        "raw_text": BODY + GEORGIA,
        "work_mode": "remote",
        "apply_url": hh["alternate_url"],
    }
    write_json(paths["raw"], [{"record": hh}])
    write_json(paths["telegram_raw"], [tg])
    target = paths["combined_shortlist" if command == "shortlist" else "deduplicated_shortlist"]
    runner = CliRunner()
    for _ in range(2):
        result = runner.invoke(cli.app, [command, "--include-seen"])
        assert result.exit_code == 0, (result.output, result.exception)
        text = paths["geography_review"].read_text(encoding="utf-8")
        assert all(value in text for value in (GEORGIA, GERMANY, hh["alternate_url"], tg_url, "no reliably newer"))
        assert "- Vacancy URL:" not in target.read_text(encoding="utf-8")
        assert read_json_strict(paths["shortlist_history"])["keys"] == []
    if command == "shortlist":
        assert read_json_strict(paths["summary"])["geography_review_count"] == 1
        saved = NormalizedVacancy.model_validate(read_json_strict(paths["combined_json"])[0])
        assert len(saved.geography_conflict_versions) == 2
        assert sorted_shortlist([saved], 5, include_seen=True) == []
        for key in ("headhunter_shortlist", "linkedin_shortlist", "telegram_shortlist"):
            assert "- Vacancy URL:" not in paths[key].read_text(encoding="utf-8")
        with paths["combined_csv"].open(encoding="utf-8", newline="") as handle:
            row = next(csv.DictReader(handle))
        assert GEORGIA in row["geography_conflict_versions"] and GERMANY in row["geography_conflict_versions"]
    write_json(paths["telegram_raw"], [])
    assert runner.invoke(cli.app, [command]).exit_code == 0
    assert "No conflicting vacancy copies" in paths["geography_review"].read_text(encoding="utf-8")


def test_known_delivery_does_not_propagate_new_aliases_from_a_geography_conflict():
    left = _version("Georgia")
    right = _version("Germany", source_url="https://www.linkedin.com/jobs/view/122")
    jobs, _ = deduplicate_vacancies([left, right])
    history = ShortlistHistory(schema_version=1, keys={"id:linkedin:test"}, reposts={})
    history.mark(jobs, collect_aliases=True)
    assert jobs[0].previously_exported and history.keys == {"id:linkedin:test"}


def test_later_telegram_repost_does_not_override_provider_geography():
    provider = _version(description_text=BODY + GERMANY)
    repost = _version(
        source="telegram",
        source_id="23:42:0",
        source_url="https://t.me/fixture/42",
        apply_url=provider.source_url,
        publication_date=POSTED + timedelta(days=2),
        description_text=BODY + "Can work remotely from Georgia.",
    )
    for order in ([provider, repost], [repost, provider]):
        jobs, _ = deduplicate_vacancies(order)
        assert len(jobs[0].geography_conflict_versions) == 2
