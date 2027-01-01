import pytest
from job_assistant.config import load_preferences
from job_assistant.telegram_parser import parse_telegram_message

from tests.fixtures.telegram_messages import ORDINARY_VACANCY_TEXT, telegram_message

BODY = ORDINARY_VACANCY_TEXT.split("Company:", 1)[1].split("Apply:", 1)[0]
POST = "Business Analyst\nCompany:" + BODY
STYLED = "𝗕𝘂𝘀𝗶𝗻𝗲𝘀𝘀 𝗔𝗻𝗮𝗹𝘆𝘀𝘁"


def parse(text, *hidden):
    return parse_telegram_message(telegram_message(text, entity_urls=hidden), load_preferences())


def test_styled_roles_are_recognized_before_the_title_gate_and_section_split():
    text = POST.replace("Business Analyst", STYLED)
    record = parse(text).target_records[0]
    assert record["title"] == "Business Analyst" and STYLED in record["raw_text"]
    multi = parse(f"1. {text}\n2. Systems Analyst\n{BODY}")
    assert [r["title"] for r in multi.target_records] == ["Business Analyst", "Systems Analyst"]


@pytest.mark.parametrize("heading", ["Резюме и вакансии", "Вакансии и резюме"])
def test_mixed_digest(heading):
    mixed = parse(f"{heading}\n{POST}")
    assert not mixed.candidates and mixed.failure_reason == "mixed_digest_not_split"
    assert parse(POST + "Присылайте резюме на почту").target_records
    split = parse(f"{heading}\nВакансия: {POST}\nВакансия: Systems Analyst\n{BODY}")
    assert len(split.target_records) == 2
    assert all(heading not in r["raw_text"] for r in split.target_records)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Website: https://example.test/apply", None),
        ("Apply: https://t.me/addlist/folder", None),
        ("Отклик: https://telegram.me/+invite", None),
        ("Apply: https://t.me/joinchat/example", None),
        ("Apply: https://t.me/analytics_jobs/10", None),
        ("https://hh.ru.example.test/vacancy/123", None),
        ("https://hh.ru/vacancy/123\nApply: @example_hr", "https://t.me/example_hr"),
        ("Откликнуться: https://jobs.example.test/42", "https://jobs.example.test/42"),
        ("https://hh.ru/vacancy/123?utm_source=tg", "https://hh.ru/vacancy/123"),
        ("https://linkedin.com/jobs/view/456", "https://www.linkedin.com/jobs/view/456"),
        ("https://hh.ru/vacancy/123 https://hh.ru/vacancy/456", None),
    ],
)
def test_apply_destination(line, expected):
    record = parse(POST + line, "https://example.test/about").target_records[0]
    assert record["apply_url"] == expected
    assert record["message_url"] == "https://t.me/analytics_jobs/10"


@pytest.mark.parametrize("url", ["https://careerspace.app/job/123", "https://www.remocate.app/jobs/ba-role"])
def test_related_jobs_drop_unlocated_entities_only_after_cut(url):
    assert parse(POST, url).target_records[0]["apply_url"] == url
    tail = "\nДругие вакансии:\nBackend Developer\nApply: https://hh.ru/vacancy/456"
    primary = parse(POST + tail, url).target_records[0]
    assert primary["apply_url"] is None and "Backend Developer" not in primary["raw_text"]
    explicit = parse(POST + "Apply: @example_hr" + tail, url).target_records[0]
    assert explicit["apply_url"] == "https://t.me/example_hr"
