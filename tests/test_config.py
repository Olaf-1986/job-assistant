from __future__ import annotations

from pathlib import Path

import pytest
from job_assistant.config import ConfigLoadError, TelegramSourceConfig, load_preferences
from job_assistant.env import load_project_env


def test_config_validation_accepts_default_preferences():
    preferences = load_preferences()
    assert preferences.run.pages_per_query * preferences.sources.headhunter.per_page == 300
    assert not hasattr(preferences.queries, "excluded_target_titles")
    assert not hasattr(preferences.blockers, "citizenship_patterns")
    assert preferences.sources.linkedin.enabled is True
    assert preferences.sources.linkedin.mode == "manual_or_explicit_playwright"
    assert preferences.sources.linkedin.manual_run_only is True
    assert preferences.sources.telegram.enabled is True
    assert preferences.sources.telegram.mode == "user_api_read_only"
    assert preferences.sources.telegram.manual_run_only is True
    assert not hasattr(preferences.sources, "habr_browser")
    assert not hasattr(preferences.sources, "wellfound_browser")


def test_telegram_source_lists_resolve_enabled_channels():
    telegram = TelegramSourceConfig.model_validate(
        {
            "enabled": True,
            "telegram_core_sources": ["@Example_Core", "example_shared"],
            "telegram_trial_sources": ["example_trial", "example_excluded", "example_shared"],
            "telegram_excluded_sources": ["@Example_Excluded"],
        }
    )

    assert telegram.enabled_sources == ["example_core", "example_shared", "example_trial"]


def test_config_includes_temporary_andersen_exclusion():
    exclusion = load_preferences().blockers.temporary_company_exclusions[0]

    assert exclusion.company == "Andersen"
    assert exclusion.until.isoformat() == "2026-11-08"


def test_config_includes_requested_company_exclusions():
    blockers = load_preferences().blockers

    assert blockers.permanent_company_exclusions == ["Bank of Georgia"]
    temporary = {exclusion.company: exclusion.until.isoformat() for exclusion in blockers.temporary_company_exclusions}
    assert temporary == {
        "Andersen": "2026-11-08",
        "Reiz tech": "2026-11-06",
        "Specific-Group": "2026-11-06",
        "Keepgo": "2026-11-06",
        "Dotmatics": "2026-11-06",
        "Mad Brains": "2026-11-06",
        "Selecty": "2026-11-06",
        "Sibedge": "2026-11-06",
        "Научсофт": "2026-11-06",
    }


def test_config_validation_rejects_invalid_yaml(tmp_path: Path):
    path = tmp_path / "preferences.yaml"
    path.write_text("run: []", encoding="utf-8")
    with pytest.raises(ConfigLoadError):
        load_preferences(path)


def test_project_env_loads_without_overriding_shell_environment(monkeypatch, tmp_path: Path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "JOB_ASSISTANT_TEST_FROM_ENV=from-dotenv\nJOB_ASSISTANT_TEST_PRECEDENCE=from-dotenv\n", encoding="utf-8"
    )
    monkeypatch.delenv("JOB_ASSISTANT_TEST_FROM_ENV", raising=False)
    monkeypatch.setenv("JOB_ASSISTANT_TEST_PRECEDENCE", "from-shell")
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)

    assert load_project_env(tmp_path) is True

    assert __import__("os").getenv("JOB_ASSISTANT_TEST_FROM_ENV") == "from-dotenv"
    assert __import__("os").getenv("JOB_ASSISTANT_TEST_PRECEDENCE") == "from-shell"


def test_cli_loads_project_env_before_config_imports():
    import inspect

    import job_assistant.cli as cli

    source = inspect.getsource(cli)
    assert source.index("load_project_env()") < source.index("from .config import")
