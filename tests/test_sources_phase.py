from __future__ import annotations

import httpx
from job_assistant.cli import app
from job_assistant.config import load_preferences
from job_assistant.filters import apply_filters
from job_assistant.normalize import normalize_records
from job_assistant.paths import output_paths
from job_assistant.sources import SourceStatus, already_succeeded_today, load_statuses
from job_assistant.utils import read_json, write_json
from typer.testing import CliRunner

runner = CliRunner()


def test_default_sources_include_headhunter_and_explicit_linkedin_processing():
    preferences = load_preferences()
    assert preferences.sources.headhunter.mode == "api_search"
    assert preferences.sources.email.enabled is True
    assert preferences.sources.email.mode == "imap_read_only"
    assert preferences.sources.email.requires_env == ["EMAIL_IMAP_USER", "EMAIL_IMAP_APP_PASSWORD"]
    assert preferences.sources.linkedin.enabled is True
    assert preferences.sources.linkedin.mode == "manual_or_explicit_playwright"
    assert preferences.sources.linkedin.manual_run_only is True


def test_source_modes_without_explicit_mode():
    sources = load_preferences().sources
    for config, expected in [(sources.email, "imap_read_only"), (sources.linkedin, "manual_or_explicit_playwright")]:
        assert type(config).model_validate(config.model_dump(exclude={"mode"})).mode == expected


def test_status_rewrite_omits_retired_source_and_company_list(tmp_path):
    from job_assistant.sources import status_path, write_statuses

    preferences = load_preferences()
    preferences.outputs.directory = str(tmp_path)
    path = status_path(preferences)
    write_json(path, {"lever": {}, "headhunter": {"company_list_status": "empty_company_list", "records": 3}})
    write_statuses(preferences, load_statuses(preferences))
    saved = read_json(path)
    assert set(saved) == {"headhunter", "email", "linkedin", "linkedin_posts", "telegram"}
    assert "company_list_status" not in saved["headhunter"]
    assert saved["headhunter"]["records"] == 3


def test_email_credential_status_requires_both_nonempty_credentials(monkeypatch, tmp_path):
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )
    monkeypatch.delenv("EMAIL_IMAP_USER", raising=False)
    monkeypatch.delenv("EMAIL_IMAP_APP_PASSWORD", raising=False)
    assert load_statuses(preferences)["email"].credential_status == "missing"

    monkeypatch.setenv("EMAIL_IMAP_USER", "synthetic-user")
    monkeypatch.setenv("EMAIL_IMAP_APP_PASSWORD", "   ")
    assert load_statuses(preferences)["email"].credential_status == "missing"

    monkeypatch.setenv("EMAIL_IMAP_APP_PASSWORD", "synthetic-password")
    assert load_statuses(preferences)["email"].credential_status == "present"


def test_telegram_status_requires_all_local_credentials(monkeypatch, tmp_path):
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )
    for name in ("TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_PHONE"):
        monkeypatch.delenv(name, raising=False)
    status = load_statuses(preferences)["telegram"]
    assert status.mode == "user_api_read_only"
    assert status.priority == "explicit_read_only_allowlist"
    assert status.credential_status == "missing"

    monkeypatch.setenv("TELEGRAM_API_ID", "12345")
    monkeypatch.setenv("TELEGRAM_API_HASH", "synthetic-hash")
    monkeypatch.setenv("TELEGRAM_PHONE", "+995555000000")
    assert load_statuses(preferences)["telegram"].credential_status == "present"


def test_adjacent_role_with_explicit_analyst_duties_requires_review():
    preferences = load_preferences()
    vacancies = normalize_records(
        [
            {
                "query": "feed",
                "record": {
                    "__source": "manual",
                    "manual_source": "manual",
                    "title": "Operations Specialist",
                    "text": "Requirements analysis, BPMN, UML and API integration",
                },
            }
        ],
        preferences,
    )
    filtered = apply_filters(vacancies, preferences)
    assert filtered[0].blocker is False
    assert filtered[0].requires_manual_role_review is True
    assert "explicit BA/SA duties" in filtered[0].role_relevance_breakdown[0]


def test_manual_import_command_does_not_make_http_requests(tmp_path, monkeypatch):
    def fail_request(*args, **kwargs):
        raise AssertionError("manual import must not make HTTP requests")

    monkeypatch.setattr(httpx.Client, "get", fail_request)
    monkeypatch.setattr(httpx.Client, "post", fail_request)
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    fixture = tmp_path / "vacancy.txt"
    fixture.write_text(
        "Business Systems Analyst\nExample Company\nRequirements analysis, BPMN, API integrations and Jira.",
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "import-manual",
            "--source",
            "linkedin",
            "--url",
            "https://linkedin.test/jobs/1",
            "--file",
            str(fixture),
            "--title",
            "Business Systems Analyst",
            "--company",
            "Example Company",
        ],
    )
    assert result.exit_code == 0, result.output
    manual = read_json(preferences.outputs.output_dir() / preferences.outputs.manual_imports_file)
    assert manual[0]["record"]["__source"] == "linkedin"


def test_daily_guard():
    status = SourceStatus(
        source="headhunter", enabled=True, mode="api_search", last_successful_run="2099-01-01T00:00:00+00:00"
    )
    assert already_succeeded_today(status) is False
    today = __import__("datetime").date.today().isoformat()
    status.last_successful_run = f"{today}T00:00:00+00:00"
    assert already_succeeded_today(status) is True


def test_fetch_rejects_unsupported_source_and_preserves_headhunter_snapshot(monkeypatch, tmp_path):
    preferences = load_preferences()
    output_dir = tmp_path / "output"
    preferences.outputs.directory = str(output_dir)
    paths = output_paths(preferences)
    write_json(paths["raw"], [{"record": {"__source": "headhunter", "id": "fixture"}}])
    headhunter_before = paths["raw"].read_bytes()
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)

    result = runner.invoke(app, ["fetch", "--source", " ArbeitNow ", "--force"])

    assert result.exit_code == 1, result.output
    assert "This source is no longer supported by fetch." in result.output
    assert paths["raw"].read_bytes() == headhunter_before
    assert {path.name for path in output_dir.iterdir()} == {paths["raw"].name}
