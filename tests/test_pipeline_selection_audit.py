import pytest
from job_assistant.config import load_preferences
from job_assistant.filters import LOW_MAX_SALARY_REASON, LOW_MIN_SALARY_REASON, apply_hard_blockers
from job_assistant.language import has_advanced_spanish_requirement, has_explicit_german_requirement
from job_assistant.location import classify_remote_eligibility
from job_assistant.normalize import normalize_record
from job_assistant.telegram_parser import parse_telegram_message

from tests.fixtures.headhunter_records import REMOTE_BA
from tests.fixtures.telegram_messages import ORDINARY_VACANCY_TEXT, telegram_message


def _telegram(text):
    return parse_telegram_message(telegram_message(text), load_preferences()).target_records[0]


def _filtered(raw):
    preferences = load_preferences()
    vacancy = normalize_record(raw, "synthetic", preferences)
    assert vacancy is not None
    return apply_hard_blockers(vacancy, preferences)


@pytest.mark.parametrize("location", ["Only from Germany or Georgia", "РФ или Грузия"])
def test_eligible_country_alternative_and_legacy_telegram_label(location):
    raw = _telegram(ORDINARY_VACANCY_TEXT.replace("Remote worldwide", "Remote, " + location))
    assert raw["international_remote_eligibility"] == "explicit_allowed_location"
    raw["international_remote_eligibility"] = "explicit_restricted"
    vacancy = _filtered(raw)
    assert vacancy.international_remote_eligibility == "explicit_allowed_location"
    assert not vacancy.blocker


@pytest.mark.parametrize("separate_clause", ["Must be based in Poland.", "Georgia is not supported."])
def test_country_alternative_does_not_mask_a_separate_restriction(separate_clause):
    assert (
        classify_remote_eligibility(
            "Remote only from Germany or Georgia; " + separate_clause,
            "remote",
            "Germany or Georgia",
        )
        == "explicit_restricted"
    )


@pytest.mark.parametrize(("phrase", "blocked"), [("Remote worldwide.", False), ("Remote only from Germany.", True)])
def test_headhunter_area_is_not_remote_residence(phrase, blocked):
    vacancy = _filtered(
        {
            **REMOTE_BA,
            "__source": "headhunter",
            "area": {"id": "1", "name": "Russia"},
            "description": f"<p>We gather requirements and analyze business processes. {phrase}</p>",
        }
    )
    assert ("international remote eligibility restricted" in vacancy.blocker_reasons) is blocked
    assert vacancy.source_metadata["area"] == "Russia"


@pytest.mark.parametrize(("work_location", "allowed"), [("Onsite, Berlin", False), ("Hybrid, Tbilisi", True)])
def test_onsite_city_requires_work_location_not_customer_mention(work_location, allowed):
    text = ORDINARY_VACANCY_TEXT.replace("Remote worldwide", work_location).replace(
        "Responsibilities:",
        "We support customers in Tbilisi.\nResponsibilities:",
    )
    vacancy = _filtered(_telegram(text))
    assert bool(vacancy.detected_city) is allowed
    assert ("onsite or hybrid outside Tbilisi" in vacancy.blocker_reasons) is (not allowed)


@pytest.mark.parametrize(
    ("text", "required"),
    [
        ("Fluent German is a plus.", False),
        ("Fluent English or German is required.", False),
        ("Fluent German or English is required.", False),
        ("Must speak and write German.", True),
        ("German and English are required.", True),
        ("Fluent English or German is acceptable, German C1 is required for interviews.", True),
        ("Fluent German, both written and spoken, is desirable.", False),
        ("Fluent German and English is optional for client calls. German C1 is mandatory.", True),
    ],
)
def test_german_optionality_is_local(text, required):
    assert has_explicit_german_requirement(text) is required


@pytest.mark.parametrize(
    ("text", "required"),
    [
        ("Spanish C2 preferred, English B2 required.", False),
        ("English B2 or fluent Spanish is required.", False),
        ("Fluent Spanish or English is acceptable, Spanish C1 is required for interviews.", True),
        ("Spanish C1 is required, English is optional.", True),
        ("Fluent Spanish and English are required.", True),
        ("Fluent Spanish, both written and spoken, is a plus.", False),
    ],
)
def test_advanced_spanish_optionality_is_local(text, required):
    assert has_advanced_spanish_requirement(text) is required


@pytest.mark.parametrize(
    ("salary", "bounds", "period", "gross", "reason"),
    [
        ("up to 199 999 RUB net", (None, 199999), None, False, LOW_MAX_SALARY_REASON),
        ("up to 200000 RUB net", (None, 200000), None, False, None),
        ("from 149999 RUB/month net", (149999, None), "month", False, LOW_MIN_SALARY_REASON),
        ("from 150000 RUB/month net", (150000, None), "month", False, None),
        ("до 200 тыс. ₽ на руки", (None, 200000), None, False, None),
        ("from 150k to 200k RUB", (150000, 200000), None, None, None),
        ("150–200 тыс. ₽ на руки", (150000, 200000), None, False, None),
        ("149–250k RUB", (149000, 250000), None, None, LOW_MIN_SALARY_REASON),
        ("up to 225000 RUB gross", (None, 225000), None, True, LOW_MAX_SALARY_REASON),
        ("up to 2400000 RUB per year net", (None, 2400000), "year", False, None),
        ("up to 1000 RUB/hour gross", (None, 1000), "hour", True, None),
        ("up to 1000 RUB per project", (None, 1000), "project", None, None),
        ("up to 1000 RUB per sprint", (None, 1000), "unknown", None, None),
        ("3500-4500 USD", (3500, 4500), None, None, None),
    ],
)
def test_telegram_salary_bounds_and_qualifiers_survive_normalization(salary, bounds, period, gross, reason):
    text = ORDINARY_VACANCY_TEXT.replace("3500-4500 USD", salary).replace(
        "Responsibilities:",
        "We use a 100 USD training credit.\nResponsibilities:",
    )
    raw = _telegram(text)
    assert (raw["salary_min"], raw["salary_max"]) == bounds
    vacancy = _filtered(raw)
    assert (vacancy.salary_min, vacancy.salary_max) == bounds
    assert vacancy.salary_period == period
    assert vacancy.salary_gross is gross
    salary_reasons = set(vacancy.blocker_reasons) & {LOW_MIN_SALARY_REASON, LOW_MAX_SALARY_REASON}
    assert salary_reasons == ({reason} if reason else set())


@pytest.mark.parametrize(
    ("salary", "bounds", "reason"),
    [
        ("от 149 999", (149999, None), LOW_MIN_SALARY_REASON),
        ("от 150 000", (150000, None), None),
        ("до 199 999", (None, 199999), LOW_MAX_SALARY_REASON),
        ("до 200 000", (None, 200000), None),
    ],
)
def test_telegram_unlabelled_salary_per_month_in_russian(salary, bounds, reason):
    text = ORDINARY_VACANCY_TEXT.replace("#vacancy", "#vacancy #100k").replace(
        "Salary: 3500-4500 USD", f"{salary} ₽ за месяц, на руки"
    )
    vacancy = _filtered(_telegram(text))
    assert (vacancy.salary_min, vacancy.salary_max) == bounds
    assert (vacancy.salary_currency, vacancy.salary_period, vacancy.salary_gross) == ("RUB", "month", False)
    salary_reasons = set(vacancy.blocker_reasons) & {LOW_MIN_SALARY_REASON, LOW_MAX_SALARY_REASON}
    assert salary_reasons == ({reason} if reason else set())


@pytest.mark.parametrize(("mode", "reason"), [("MONTH", LOW_MAX_SALARY_REASON), ("HOUR", None), ("SHIFT", None)])
def test_hh_range_period_and_fallback_do_not_turn_every_rate_into_a_monthly_salary(mode, reason):
    vacancy = _filtered(
        {
            **REMOTE_BA,
            "__source": "headhunter",
            "salary": {"from": None, "to": None},
            "salary_range": {
                "to": 140000,
                "currency": "RUR",
                "gross": False,
                "mode": {"id": mode},
                "frequency": {"id": "TWICE_PER_MONTH"},
            },
        }
    )
    assert (vacancy.salary_max, vacancy.salary_period) == (140000, mode.lower())
    assert (LOW_MAX_SALARY_REASON in vacancy.blocker_reasons) is (reason is not None)


@pytest.mark.parametrize("value", ["NaN", "Infinity", True])
def test_malformed_salary_is_unknown_not_numeric_or_private(value):
    vacancy = _filtered({**REMOTE_BA, "__source": "headhunter", "salary": {"from": value, "currency": "RUR"}})
    assert vacancy.salary_min is None and "invalid numeric value for salary.from" in vacancy.warnings


def test_telegram_multi_post_keeps_apply_links_local_to_their_own_opening():
    from tests.fixtures.telegram_messages import MULTIPLE_VACANCIES_TEXT

    text = MULTIPLE_VACANCIES_TEXT.replace("#vacancies", "#vacancies\nApply: https://jobs.example.test/common").replace(
        "Apply: https://jobs.example.test/multi-ba", "Apply using the button"
    )
    msg = telegram_message(text, entity_urls=("https://jobs.example.test/hidden-link",))
    first, second = parse_telegram_message(msg, load_preferences()).target_records
    assert first["apply_url"] is None and second["apply_url"] == "https://jobs.example.test/multi-sa"
    assert first["company"] == second["company"] == "Multi Example"


@pytest.mark.parametrize("info", ["No remote work", "We support remote systems"])
def test_technical_or_negated_remote_is_not_a_telegram_work_mode(info):
    raw = _telegram(ORDINARY_VACANCY_TEXT.replace("Remote worldwide", info))
    assert raw["work_mode"] is None
    assert _filtered(raw).work_mode != "remote"
