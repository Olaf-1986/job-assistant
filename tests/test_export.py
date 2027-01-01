from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta

import pytest
from job_assistant.config import load_preferences
from job_assistant.export import (
    _csv_value,
    _markdown_title,
    _shortlist_markdown,
    export_all,
    export_deduplicated_shortlist,
    sorted_shortlist,
)
from job_assistant.filters import apply_filters
from job_assistant.models import BatchStats, NormalizedVacancy
from job_assistant.normalize import normalize_records
from job_assistant.scoring import score_vacancies
from job_assistant.utils import read_json_strict

from tests.fixtures.vacancy_records import BUSINESS_ANALYST, ONSITE_OUTSIDE_TBILISI, STRONG_JIRA_ADMIN


def test_shortlist_excludes_blocked_and_orders_deterministically():
    preferences = load_preferences()
    records = [
        {"query": "Jira Administrator", "record": STRONG_JIRA_ADMIN},
        {"query": "Business Analyst", "record": BUSINESS_ANALYST},
        {"query": "Business Analyst", "record": ONSITE_OUTSIDE_TBILISI},
    ]
    vacancies = score_vacancies(apply_filters(normalize_records(records, preferences), preferences), preferences)
    shortlist = sorted_shortlist(vacancies, 50)
    assert all(not item.blocker for item in shortlist)
    assert shortlist[0].score >= shortlist[1].score
    assert len(shortlist) == 2


def test_role_review_is_excluded_from_shortlist_and_exported_separately(tmp_path):
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path)})}
    )
    record = {
        **BUSINESS_ANALYST,
        "name": "Operations Analyst",
        "description": "<p>Elicit and analyze functional requirements with stakeholders.</p>",
    }
    vacancies = score_vacancies(
        apply_filters(normalize_records([{"query": "feed", "record": record}], preferences), preferences), preferences
    )

    summary = export_all([], vacancies, preferences, BatchStats(), ["feed"])

    assert vacancies[0].requires_manual_role_review
    assert sorted_shortlist(vacancies, 50) == []
    assert summary["role_review_count"] == 1
    assert "Operations Analyst" in (tmp_path / "role_review.md").read_text(encoding="utf-8")


def test_export_all_writes_only_canonical_combined_outputs(tmp_path):
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path)})}
    )
    vacancies = normalize_records([{"query": "feed", "record": BUSINESS_ANALYST}], preferences)

    export_all([], vacancies, preferences, BatchStats(), ["feed"])

    assert read_json_strict(tmp_path / "combined_jobs.json") == [
        vacancy.model_dump(mode="json") for vacancy in vacancies
    ]
    assert (tmp_path / "combined_jobs.csv").is_file()
    assert not (tmp_path / "jobs_normalized.json").exists()
    assert not (tmp_path / "jobs.csv").exists()
    assert (tmp_path / preferences.outputs.combined_shortlist_file).exists()
    assert not (tmp_path / "shortlist.md").exists()


def test_scoped_combined_shortlist_preserves_all_data_and_uses_linkedin_url(tmp_path):
    preferences = load_preferences()
    preferences.outputs.directory = str(tmp_path)
    now = datetime.now(UTC)
    vacancies = [
        NormalizedVacancy(
            source=source,
            sources=sources,
            title=title,
            normalized_title=title.lower(),
            source_url=url,
            apply_url=url,
            source_urls=urls,
            score=100,
            fetched_at=now,
            publication_date=now - timedelta(days=age),
        )
        for source, sources, title, url, urls, age in [
            ("headhunter", ["headhunter"], "HH Analyst", "https://hh.ru/vacancy/1", [], 1),
            (
                "headhunter",
                ["headhunter", "linkedin"],
                "Merged Analyst",
                "https://hh.ru/vacancy/2",
                ["https://www.linkedin.com/jobs/view/2"],
                1,
            ),
            ("linkedin", ["linkedin"], "Old Analyst", "https://www.linkedin.com/jobs/view/3", [], 8),
        ]
    ]
    summary = export_all(
        [],
        vacancies,
        preferences,
        BatchStats(),
        [],
        shortlist_source="linkedin",
        published_since=now - timedelta(days=7),
    )
    markdown = (tmp_path / preferences.outputs.combined_shortlist_file).read_text()
    assert "hh.ru" not in markdown
    assert "HH Analyst" not in markdown
    assert "Old Analyst" not in markdown
    assert "https://www.linkedin.com/jobs/view/2" in markdown
    assert summary["shortlist_count"] == 1
    assert summary["shortlist_source"] == "linkedin"
    assert summary["normalized_records"] == 3
    assert vacancies[1].apply_url == "https://hh.ru/vacancy/2"
    export_all([], vacancies, preferences, BatchStats(), [])
    assert "hh.ru" in (tmp_path / preferences.outputs.combined_shortlist_file).read_text()


def test_deduplicated_shortlist_excludes_previous_identity_and_backfills(tmp_path):
    preferences = load_preferences()
    previous = normalize_records([{"query": "old", "record": BUSINESS_ANALYST}], preferences)
    duplicate_record = {**BUSINESS_ANALYST, "name": "Updated Business Analyst"}
    new_record = {
        **BUSINESS_ANALYST,
        "id": "999",
        "alternate_url": "https://hh.ru/vacancy/999",
        "name": "New Business Analyst",
        "description": "<p>New integration analysis role with APIs, SQL, and technical documentation.</p>",
    }
    current = normalize_records(
        [
            {"query": "current", "record": duplicate_record},
            {"query": "current", "record": new_record},
        ],
        preferences,
    )
    path = tmp_path / "deduplicated_shortlist.md"

    preferences.outputs.directory = str(tmp_path)
    export_all([], previous, preferences, BatchStats(), [])
    count = export_deduplicated_shortlist(current, preferences)

    markdown = path.read_text(encoding="utf-8")
    assert count == 1
    assert "New Business Analyst" in markdown
    assert "Updated Business Analyst" not in markdown


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_value_protects_formula_prefixes(prefix):
    assert _csv_value(f"{prefix}untrusted") == f"'{prefix}untrusted"


def test_csv_value_leaves_safe_empty_and_none_values_unchanged():
    assert _csv_value("ordinary text") == "ordinary text"
    assert _csv_value("") == ""
    assert _csv_value(None) == ""


def test_combined_csv_protects_formula_prefixes_and_joined_list_values(tmp_path):
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path)})}
    )
    record = {**BUSINESS_ANALYST, "name": "=SUM(A1:A2)"}
    vacancies = normalize_records([{"query": "feed", "record": record}], preferences)
    vacancies[0] = vacancies[0].model_copy(update={"sources": ["+source", "Remote"]})

    export_all([], vacancies, preferences, BatchStats(), ["feed"])

    with (tmp_path / preferences.outputs.combined_csv_file).open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["title"] == "'=SUM(A1:A2)"
    assert row["sources"] == "'+source; Remote"


def test_markdown_title_sanitizes_injected_structure_and_formatting():
    title = "# [Click](https://evil.test) **bold** <script>\n## injected"

    sanitized = _markdown_title(title)

    assert "\n" not in sanitized
    assert "<script>" not in sanitized
    assert "[Click]" not in sanitized
    assert "**bold**" not in sanitized
    assert sanitized.startswith("\\# ")
    assert "\\#\\# injected" in sanitized


def test_markdown_title_keeps_ordinary_title_visually_unchanged():
    title = "Business Analyst"

    assert _markdown_title(title) == title
    assert f"## 1. {title} - Acme" in _shortlist_markdown(
        [normalize_records([{"query": "feed", "record": {**BUSINESS_ANALYST, "name": title}}], load_preferences())[0]]
    )


@pytest.mark.parametrize("source", ["headhunter", "linkedin"])
def test_shortlist_markdown_omits_optional_fields_for_complete_vacancy(source: str):
    vacancy = normalize_records([{"query": "feed", "record": BUSINESS_ANALYST}], load_preferences())[0]
    vacancy.source = source

    markdown = _shortlist_markdown([vacancy])

    assert "- Vacancy URL:" in markdown
    assert "Application URL" not in markdown
    assert "Description completeness" not in markdown
    assert "\nSource:" not in markdown
    assert "- Source:" not in markdown
    assert "Warnings:" not in markdown


def test_shortlist_markdown_adds_incomplete_description_warning_once():
    vacancy = normalize_records([{"query": "feed", "record": BUSINESS_ANALYST}], load_preferences())[0]
    warning = "incomplete description requires manual review"
    vacancy.description_completeness = "partial"
    vacancy.warnings.append(warning)

    markdown = _shortlist_markdown([vacancy])

    assert markdown.count(warning) == 1


def test_shortlist_markdown_preserves_other_warnings():
    vacancy = normalize_records([{"query": "feed", "record": BUSINESS_ANALYST}], load_preferences())[0]
    vacancy.description_completeness = "partial"
    vacancy.warnings.append("review salary currency")

    markdown = _shortlist_markdown([vacancy])

    assert "Warnings: review salary currency; incomplete description requires manual review" in markdown
