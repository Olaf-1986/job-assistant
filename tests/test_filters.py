from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from job_assistant.config import load_preferences
from job_assistant.filters import apply_filters, apply_hard_blockers, contains_phrase
from job_assistant.language import (
    detect_language,
    detect_linkedin_content_language,
    explicit_unsupported_language_requirements,
    has_explicit_german_requirement,
)
from job_assistant.location import detect_work_mode
from job_assistant.normalize import normalize_record

from tests.fixtures.headhunter_records import REMOTE_BA
from tests.fixtures.vacancy_records import (
    BUSINESS_ANALYST,
    FOREIGN_CITIZENSHIP,
    GEORGIAN_AUTH,
    HYBRID_TBILISI,
    ONSITE_OUTSIDE_TBILISI,
    PURE_DEVELOPER,
)


def normalized(raw):
    preferences = load_preferences()
    vacancy = normalize_record(raw, "Business Analyst", preferences)
    assert vacancy is not None
    return apply_hard_blockers(vacancy, preferences)


def test_hard_blockers_cover_developer_location_and_foreign_citizenship():
    assert normalized(PURE_DEVELOPER).blocker is True
    assert normalized(ONSITE_OUTSIDE_TBILISI).blocker is True
    assert normalized(FOREIGN_CITIZENSHIP).blocker is True


def test_tbilisi_hybrid_and_georgian_work_auth_are_not_blocked():
    assert normalized(HYBRID_TBILISI).blocker is False
    georgia = normalized(GEORGIAN_AUTH)
    assert georgia.blocker is False
    assert georgia.warnings


@pytest.mark.parametrize("naive", [False, True])
@pytest.mark.parametrize("days", [-1, 1])
def test_explicit_deadline_blocks_only_expired_vacancies(naive, days):
    expiry = datetime.now(UTC) + timedelta(days=days)
    if naive:
        expiry = expiry.replace(tzinfo=None)
    vacancy = normalized(BUSINESS_ANALYST).model_copy(update={"expiry_date": expiry})
    filtered = apply_hard_blockers(vacancy, load_preferences())
    assert ("vacancy application deadline has passed" in filtered.blocker_reasons) is (days < 0)


def test_old_publication_without_explicit_deadline_remains_eligible():
    vacancy = normalized(BUSINESS_ANALYST).model_copy(
        update={"publication_date": datetime(2020, 1, 1, tzinfo=UTC), "expiry_date": None}
    )
    assert not apply_hard_blockers(vacancy, load_preferences()).blocker


@pytest.mark.parametrize(
    ("salary_max", "currency", "period"),
    [
        (200_000, "RUB", None),
        (200_000, "RUR", None),
        (200_000 / 87, "USD", None),
        (200_000 / 87, "$", None),
        (200_000 / 33, "GEL", None),
        (200_000 / 33, "lari", None),
        (2_400_000, "RUB", "year"),
    ],
)
def test_salary_max_at_threshold_is_not_blocked(salary_max, currency, period):
    vacancy = normalized(BUSINESS_ANALYST).model_copy(
        update={"salary_max": salary_max, "salary_currency": currency, "salary_period": period}
    )

    filtered = apply_hard_blockers(vacancy, load_preferences())

    assert "maximum monthly salary is below 200000 RUB equivalent" not in filtered.blocker_reasons


@pytest.mark.parametrize(
    ("salary_max", "currency", "period"),
    [
        (200_001, "RUB", None),
        (200_001 / 87, "USD", None),
        (200_001 / 33, "GEL", None),
        (2_400_012, "RUB", "year"),
        (100_000, "EUR", None),
        (None, "RUB", None),
        (10_000, "RUB", "week"),
    ],
)
def test_salary_max_above_threshold_or_not_comparable_is_not_salary_blocked(salary_max, currency, period):
    vacancy = normalized(BUSINESS_ANALYST).model_copy(
        update={"salary_max": salary_max, "salary_currency": currency, "salary_period": period}
    )

    filtered = apply_hard_blockers(vacancy, load_preferences())

    assert not any("maximum monthly salary" in reason for reason in filtered.blocker_reasons)


@pytest.mark.parametrize(
    ("salary_min", "currency", "period"),
    [
        (149_999, "RUB", None),
        (149_999 / 87, "USD", None),
        (149_999 / 87, "$", None),
        (149_999 / 33, "GEL", None),
        (149_999 / 33, "lari", None),
        (1_799_988, "RUB", "year"),
    ],
)
def test_salary_min_below_150000_without_upper_bound_is_blocked(salary_min, currency, period):
    vacancy = normalized(BUSINESS_ANALYST).model_copy(
        update={
            "salary_min": salary_min,
            "salary_max": None,
            "salary_currency": currency,
            "salary_period": period,
        }
    )

    filtered = apply_hard_blockers(vacancy, load_preferences())

    assert "minimum monthly salary is below 150000 RUB equivalent" in filtered.blocker_reasons


@pytest.mark.parametrize(
    ("salary_min", "currency", "period"),
    [
        (150_000, "RUB", None),
        (150_000 / 87, "USD", None),
        (150_000 / 33, "GEL", None),
        (1_800_000, "RUB", "year"),
        (100_000, "EUR", None),
        (None, "RUB", None),
        (10_000, "RUB", "week"),
    ],
)
def test_salary_min_at_threshold_or_not_comparable_without_upper_bound_is_not_blocked(salary_min, currency, period):
    vacancy = normalized(BUSINESS_ANALYST).model_copy(
        update={
            "salary_min": salary_min,
            "salary_max": None,
            "salary_currency": currency,
            "salary_period": period,
        }
    )

    filtered = apply_hard_blockers(vacancy, load_preferences())

    assert not any("minimum monthly salary" in reason for reason in filtered.blocker_reasons)


def test_salary_min_below_150000_is_blocked_even_when_upper_bound_exists():
    vacancy = normalized(BUSINESS_ANALYST).model_copy(
        update={"salary_min": 149_999, "salary_max": 250_000, "salary_currency": "RUB", "salary_period": None}
    )
    filtered = apply_hard_blockers(vacancy, load_preferences())
    assert "minimum monthly salary is below 150000 RUB equivalent" in filtered.blocker_reasons


def test_headhunter_open_ended_salary_below_150000_is_blocked_after_normalization():
    raw = {
        "__source": "headhunter",
        **REMOTE_BA,
        "id": "open-ended-low-salary",
        "salary": {"from": 100_000, "to": None, "currency": "RUR", "gross": True},
    }
    vacancy = normalize_record(raw, "Business Analyst", load_preferences())
    assert vacancy is not None

    filtered = apply_hard_blockers(vacancy, load_preferences())

    assert filtered.salary_min == 100_000
    assert filtered.salary_max is None
    assert "minimum monthly salary is below 150000 RUB equivalent" in filtered.blocker_reasons


def test_generic_work_auth_compensation_sentence_is_not_blocked():
    raw = {
        **BUSINESS_ANALYST,
        "description": (
            "<p>Remote role. Applicants must be authorized to work in the location. "
            "The salary for this role is competitive.</p>"
        ),
    }
    vacancy = normalized(raw)
    assert vacancy.blocker is False


def test_token_boundaries_for_intern_and_ai():
    assert contains_phrase("internal tooling", "intern") is False
    assert contains_phrase("maintain data", "ai") is False
    assert contains_phrase("AI platform", "ai") is True


def test_unknown_work_mode_does_not_default_to_remote():
    preferences = load_preferences()
    assert detect_work_mode("Business analyst in product team", preferences) == "unknown"


def test_german_language_and_requirement_detection():
    assert detect_language("Aufgaben und Anforderungen mit Deutschkenntnisse") == "de"
    assert detect_language("Business Analyst in Tbilisi / Тбилиси. Requirements analysis and BPMN.") == "en"
    assert detect_language("Системный аналитик. Анализ требований, BPMN, документация и интеграции.") == "ru"
    assert has_explicit_german_requirement("Fließend Deutsch erforderlich") is True


def test_linkedin_content_language_detection_is_conservative_for_non_english_latin_text():
    assert detect_linkedin_content_language("Requirements analysis and stakeholder management") == "en"
    assert detect_linkedin_content_language("Системный аналитик. Анализ требований и документация") == "ru"
    assert detect_linkedin_content_language("Anforderungen, Erfahrung und Verantwortlichkeiten mit Deutsch") == "de"
    assert detect_linkedin_content_language("Exigences, expérience, responsabilités et compétences") == "fr"


def test_explicit_german_requirement_blocks():
    preferences = load_preferences()
    vacancy = normalize_record(
        {**BUSINESS_ANALYST, "description": "<p>Requirements analysis. Fließend Deutsch erforderlich.</p>"},
        "Business Analyst",
        preferences,
    )
    assert vacancy is not None
    filtered = apply_filters([vacancy], preferences)[0]
    assert filtered.blocker is True
    assert "explicit German language requirement" in filtered.blocker_reasons


def test_explicit_greek_requirement_from_linkedin_vacancy_blocks():
    preferences = load_preferences()
    vacancy = normalize_record(
        {
            "__source": "linkedin",
            "page_url": "https://www.linkedin.com/jobs/view/language-regression",
            "vacancy_title": "Business Analyst",
            "company": "Example Co",
            "source_label": "linkedin",
            "visible_text": (
                "Requirements analysis and stakeholder management. Excellent command of the English & Greek language."
            ),
        },
        "manual_capture",
        preferences,
    )
    assert vacancy is not None

    filtered = apply_filters([vacancy], preferences)[0]

    assert filtered.blocker is True
    assert "explicit Greek language requirement" in filtered.blocker_reasons


@pytest.mark.parametrize(
    "text",
    [
        "English language is required.",
        "Fluent in Russian.",
        "Excellent command of English and Spanish languages.",
    ],
)
def test_allowed_language_requirements_do_not_block(text):
    assert explicit_unsupported_language_requirements(text) == []


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("French language is mandatory.", "French"),
        ("Must speak Polish.", "Polish"),
        ("German proficiency at C1 level.", "German"),
        ("Excellent command of the Klingon language.", "Klingon"),
        ("Обязательно свободное владение грузинским языком.", "Georgian"),
    ],
)
def test_other_explicit_language_requirements_are_detected(text, language):
    assert explicit_unsupported_language_requirements(text) == [language]


@pytest.mark.parametrize(
    "text",
    [
        "Fluent in German, both written and spoken",
        "Fluent German, both written and spoken",
        "Proficient in German, both written and spoken",
        "Native German speaker",
        "Fluent in English and German, both written and spoken",
        "Proficient in English, Russian and German",
        "Fluent in English, Russian, and German",
        "Fluent in written and spoken German",
        "Fluent in business German",
        "Proficient in conversational German",
        "Professional fluency in both English and German",
        "Fluent in English and in German",
        "Proficient in English (C1) and German",
        "Fluent in\nGerman, both written and spoken",
        "Fluent\tin\tGerman, both written and spoken",
        "Fließend Deutsch in Wort und Schrift",
        "Fliessend Deutsch in Wort und Schrift",
    ],
)
def test_fluency_requirement_does_not_need_extra_whitespace(text):
    assert explicit_unsupported_language_requirements(text) == ["German"]


@pytest.mark.parametrize("language", ["English", "Russian", "Spanish"])
def test_supported_fluency_requirements_remain_allowed(language):
    assert explicit_unsupported_language_requirements(f"Fluent in {language}, both written and spoken") == []


def test_language_mentions_without_a_demand_do_not_block():
    text = (
        "Experience working with German clients in a multilingual European environment. "
        "Python is the required programming language."
    )

    assert explicit_unsupported_language_requirements(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Develop native iOS integrations for German customers",
        "Proficient in Python while working with German clients",
    ],
)
def test_skill_qualification_does_not_turn_customer_language_into_requirement(text):
    assert explicit_unsupported_language_requirements(text) == []
    vacancy = normalize_record(
        {**BUSINESS_ANALYST, "description": f"<p>Requirements analysis. {text}.</p>"},
        "Business Analyst",
        load_preferences(),
    )
    assert vacancy is not None
    filtered = apply_hard_blockers(vacancy, load_preferences())
    assert "explicit German language requirement" not in filtered.blocker_reasons


def test_bare_atlassian_engineering_title_stays_blocked():
    preferences = load_preferences()
    vacancy = normalize_record(
        {
            **BUSINESS_ANALYST,
            "name": "Atlassian Platform Engineer",
            "description": "<p>Build internal platform with Jira integrations.</p>",
        },
        "Atlassian",
        preferences,
    )
    assert vacancy is not None
    filtered = apply_filters([vacancy], preferences)[0]
    assert filtered.blocker is True
    assert "pure developer or engineering role" in filtered.blocker_reasons


def test_adjacent_title_with_explicit_analyst_duties_requires_role_review():
    preferences = load_preferences()
    weak = normalize_record(
        {
            **BUSINESS_ANALYST,
            "name": "Operations Specialist",
            "description": "<p>Requirements gathering with stakeholders.</p>",
        },
        "Business Analyst",
        preferences,
    )
    strong = normalize_record(
        {
            **BUSINESS_ANALYST,
            "name": "Operations Specialist",
            "description": "<p>Requirements gathering, BPMN and API integrations.</p>",
        },
        "Business Analyst",
        preferences,
    )
    assert weak is not None
    assert strong is not None
    assert apply_filters([weak], preferences)[0].requires_manual_role_review is True
    reviewed = apply_filters([strong], preferences)[0]
    assert reviewed.blocker is False
    assert reviewed.requires_manual_role_review is True


def test_role_relevance_three_state_regressions():
    preferences = load_preferences()

    def classify(title: str, description: str):
        vacancy = normalize_record(
            {**BUSINESS_ANALYST, "name": title, "description": f"<p>{description}</p>"},
            "Business Analyst",
            preferences,
        )
        assert vacancy is not None
        return apply_filters([vacancy], preferences)[0]

    ai_manager = classify("AI Operations Manager", "Requirements, Jira, SQL, API integrations and documentation.")
    developer = classify("Software Developer", "Business analysis, requirements gathering, user stories and BPMN.")
    operations = classify("Operations Analyst", "Elicit and analyze functional requirements with stakeholders.")
    finance = classify("Finance System Analyst", "Support financial production systems.")
    business = classify("Business Analyst", "Requirements gathering.")
    atlassian = classify("Atlassian Administrator", "Administer Jira workflows and permissions.")

    assert ai_manager.blocker and not ai_manager.requires_manual_role_review
    assert developer.blocker and not developer.requires_manual_role_review
    assert not operations.blocker and operations.requires_manual_role_review
    assert not finance.blocker and not finance.requires_manual_role_review
    assert not business.blocker and not business.requires_manual_role_review
    assert not atlassian.blocker and not atlassian.requires_manual_role_review
