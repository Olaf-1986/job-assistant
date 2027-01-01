from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urlsplit

from .config import Preferences
from .location import classify_remote_eligibility, work_mode_evidence
from .role_relevance import title_prefilter_matches
from .telegram_client import TelegramMessage
from .utils import canonical_url, normalize_space

TITLE_LABEL_RE = re.compile(
    r"^\s*(?:[#*\-–—•\s]*)?(?:vacancy|job\s*title|position|role|вакансия|позиция|роль)\s*[:—-]\s*(.+?)\s*$",
    re.IGNORECASE,
)
NUMBERED_TITLE_RE = re.compile(r"^\s*\d{1,2}[.)]\s+(.{3,160}?)\s*$")
COMPANY_RE = re.compile(r"^\s*(?:company|employer|компания|работодатель)\s*[:—-]\s*(.+?)\s*$", re.IGNORECASE)
LOCATION_RE = re.compile(
    r"^\s*(?:location|work\s*format|format|office|локация|местоположение|формат(?:\s+работы)?|офис)\s*[:—-]\s*(.+?)\s*$",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://[^\s<>\]\[\"']+", re.IGNORECASE)
HANDLE_RE = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_]{4,31})\b")
VACANCY_MARKER_RE = re.compile(
    r"(?:#vacanc|#вакан|\bvacanc(?:y|ies)\b|\bjob opening\b|\bhiring\b|\bваканси[яи]\b)",
    re.IGNORECASE,
)
RESPONSIBILITY_RE = re.compile(
    r"\b(?:"
    r"responsibilit\w*|duties|tasks|"
    r"обязанност\w*|задач[аи]|"
    r"чем предстоит заниматься|"
    r"чем будете заниматься|"
    r"что предстоит делать|"
    r"что нужно делать|"
    r"в ваши задачи входит|"
    r"вам предстоит|"
    r"вы будете"
    r")\b",
    re.IGNORECASE,
)
REQUIREMENTS_RE = re.compile(
    r"\b(?:"
    r"requirements?|qualifications?|experience|"
    r"требовани[еяй]|опыт(?:а|ом)?|"
    r"мы ожидаем|"
    r"что мы ожидаем|"
    r"что важно для нас|"
    r"наши пожелания|"
    r"необходимые навыки|"
    r"от кандидата|"
    r"\d+\+?\s*(?:лет|год|года)\s+опыта"
    r")\b",
    re.IGNORECASE,
)
SALARY_RE = re.compile(r"(?:\b(?:salary|compensation|зарплат[аы]|зп)\b|[$€₽₾]|\b(?:USD|EUR|RUB|GEL)\b)", re.IGNORECASE)
APPLICATION_RE = re.compile(
    r"\b(?:"
    r"apply|application|send\s+(?:your\s+)?cv|contact|"
    r"отклик(?:нуться|айтесь|и|а)?|"
    r"отправ(?:ить|ляйте)|"
    r"присылайте резюме|"
    r"направить резюме|"
    r"резюме\s+(?:на|в)|"
    r"связаться с рекрутером|"
    r"писать в личные сообщения"
    r")\b",
    re.IGNORECASE,
)
MULTIPLE_RE = re.compile(
    r"\b(?:multiple vacancies|several vacancies|vacancies|open roles|positions|несколько вакансий|вакансии|"
    r"открытые позиции)\s*[:—-]",
    re.IGNORECASE,
)
RELATED_JOBS_RE = re.compile(
    r"^[^\w\n]*(?:"
    r"другие вакансии|"
    r"смотрите также|"
    r"ещ[её] вакансии|"
    r"other vacancies|"
    r"related jobs"
    r")\s*[:—-]?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
JOB_TITLE_WORD_RE = re.compile(
    r"\b(?:analyst|administrator|consultant|developer|engineer|manager|designer|recruiter|specialist|"
    r"аналитик|администратор|консультант|разработчик|инженер|менеджер|дизайнер|рекрутер|специалист)\b",
    re.IGNORECASE,
)

CANDIDATE_PATTERNS = (
    r"#(?:резюме|resume)\b",
    r"#(?:cv|candidate|кандидат)\b",
    r"\bищу\s+(?:работу|проект|вакансию)\b",
    r"\bищет\s+(?:работу|проект)\b",
    r"\bopen\s+to\s+work\b",
    r"\bcandidate\s+profile\b",
    r"\bрезюме\s+кандидата\b",
    r"\bпрофиль\s+кандидата\b",
    r"(?:^|\n)\s*(?:candidate|кандидат)\s*[:—-]",
    r"(?:^|\n)\s*(?:desired position|желаемая должность|salary expectations?|зарплатные ожидания)\s*[:—-]",
)
NON_JOB_PATTERNS = (
    r"\b(?:webinar|вебинар|course|курс|workshop|воркшоп|conference|конференци|митап|meetup)\b",
    r"\b(?:career advice|карьерн(?:ый|ые) совет|новости рынка|дайджест новостей)\b",
    r"\b(?:register now|регистрация на мероприятие)\b",
)
MIXED_DIGEST_RE = re.compile(
    r"\b(?:"
    r"резюме\s+и\s+вакансии|"
    r"вакансии\s+и\s+резюме|"
    r"подборка\s+резюме|"
    r"опубликованы\s+резюме|"
    r"резюме\s+специалистов"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedTelegramVacancy:
    record: dict[str, object]
    target_role_match: bool


@dataclass
class TelegramParseResult:
    message: TelegramMessage
    vacancy_like: bool
    candidates: list[ParsedTelegramVacancy] = field(default_factory=list)
    rejection_reason: str | None = None
    failure_reason: str | None = None

    @property
    def target_records(self) -> list[dict[str, object]]:
        return [candidate.record for candidate in self.candidates if candidate.target_role_match]


def _without_related_jobs(raw_text: str) -> str:
    offset = 0
    for line in raw_text.splitlines(keepends=True):
        if RELATED_JOBS_RE.fullmatch(line.strip()):
            main = _clean_text(raw_text[:offset])
            signals = _message_signals(main)
            if (
                _extract_title(main, None)
                and len(re.sub(r"\s+", "", main)) >= 80
                and not MULTIPLE_RE.search(main)
                and not MIXED_DIGEST_RE.search("\n".join(main.splitlines()[:5]))
                and (
                    signals["requirements"]
                    or signals["responsibilities"]
                    or (
                        signals["application"]
                        and (signals["company"] or signals["location"] or signals["salary"])
                    )
                )
            ):
                return raw_text[:offset]
            break
        offset += len(line)
    return raw_text


def parse_telegram_message(message: TelegramMessage, preferences: Preferences) -> TelegramParseResult:
    text = _clean_text(message.text)
    if not text:
        return TelegramParseResult(message=message, vacancy_like=False, rejection_reason="empty_message")
    lowered = text.casefold()
    if _matches_any(lowered, CANDIDATE_PATTERNS):
        return TelegramParseResult(message=message, vacancy_like=False, rejection_reason="candidate_or_resume")
    raw_text = _without_related_jobs(message.text)
    if raw_text != message.text:
        text = _clean_text(raw_text)
        lowered = text.casefold()
    opening = "\n".join(text.splitlines()[:5]).casefold()
    mixed_digest = bool(MIXED_DIGEST_RE.search(opening))
    if _matches_any(opening, NON_JOB_PATTERNS) or (
        _matches_any(lowered, NON_JOB_PATTERNS) and not VACANCY_MARKER_RE.search(text)
    ):
        return TelegramParseResult(message=message, vacancy_like=False, rejection_reason="news_advertising_or_event")

    signals = _message_signals(text)
    vacancy_like = bool(signals["vacancy_marker"] or (signals["title"] and sum(signals.values()) >= 3))
    if not vacancy_like:
        return TelegramParseResult(message=message, vacancy_like=False, rejection_reason="not_vacancy_like")

    sections, preamble = _split_sections(text)
    # Mixed bulletins need independent vacancy labels, not just numbered names.
    # Do not borrow resume data from the introduction (test_mixed_digest).
    if mixed_digest:
        if len(sections) < 2 or not all(TITLE_LABEL_RE.match(body.splitlines()[0]) for _, body in sections):
            return TelegramParseResult(message=message, vacancy_like=True, failure_reason="mixed_digest_not_split")
        preamble = ""
    if not sections:
        return TelegramParseResult(
            message=message,
            vacancy_like=True,
            failure_reason="multiple vacancies could not be split reliably",
        )

    parsed: list[ParsedTelegramVacancy] = []
    failures: list[str] = []
    for vacancy_index, (title_hint, section_text) in enumerate(sections):
        candidate, failure = _parse_section(
            message,
            preferences,
            section_text,
            vacancy_index=vacancy_index,
            title_hint=title_hint,
            preamble=preamble,
            entity_urls=message.entity_urls if len(sections) == 1 and raw_text == message.text else (),
        )
        if candidate is not None:
            parsed.append(candidate)
        elif failure:
            failures.append(f"vacancy_index={vacancy_index}: {failure}")
    return TelegramParseResult(
        message=message,
        vacancy_like=True,
        candidates=parsed,
        failure_reason="; ".join(failures) or None,
    )


def _parse_section(
    message: TelegramMessage,
    preferences: Preferences,
    section_text: str,
    vacancy_index: int,
    title_hint: str | None,
    preamble: str,
    entity_urls: Iterable[str],
) -> tuple[ParsedTelegramVacancy | None, str | None]:
    # Message-wide entity URLs have no section offsets. Do not attach one
    # opening's application to all the others. Keep the post as provenance.
    apply_url = _choose_apply_url(section_text, entity_urls, message.message_url)
    # Prefer each opening's own fields before shared company/location defaults.
    section_text = "\n".join(part for part in (section_text, preamble) if part)
    title = _extract_title(section_text, title_hint)
    if not title:
        return None, "missing identifiable vacancy title"
    signals = _message_signals(section_text)
    substantive = len(re.sub(r"\s+", "", section_text)) >= 80 and (
        signals["responsibilities"]
        or signals["requirements"]
        or sum(signals[key] for key in ("company", "location", "salary", "application")) >= 2
    )
    if not substantive:
        return None, "message lacks a substantive vacancy description"

    company = _extract_labeled(section_text, COMPANY_RE)
    location = _extract_location(section_text)
    requirements = _extract_requirements(section_text)
    salary_min, salary_max, salary_currency, salary_period, salary_basis = _extract_salary(section_text)
    work_mode = _extract_work_mode(section_text)
    remote_eligibility = classify_remote_eligibility(section_text, work_mode, location)
    role_keywords = [*preferences.role_relevance.relevant_title_keywords, *preferences.queries.low_priority]
    target_match = title_prefilter_matches(title, role_keywords)
    record: dict[str, object] = {
        "__source": "telegram",
        "source": "telegram",
        "channel_username": message.channel_username,
        "channel_id": message.channel_id,
        "message_id": message.message_id,
        "message_url": message.message_url,
        "vacancy_index": vacancy_index,
        "published_at": message.published_at.isoformat(),
        "edited_at": message.edited_at.isoformat() if message.edited_at else None,
        "forwarded_from": message.forwarded_from,
        "raw_text": section_text,
        "apply_url": apply_url,
        "title": title,
        "company": company,
        "location": location,
        "requirements_text": requirements,
        "salary_min": salary_min,
        "salary_max": salary_max,
        "salary_currency": salary_currency,
        "salary_period": salary_period,
        "salary_basis": salary_basis,
        "work_mode": work_mode,
        "international_remote_eligibility": remote_eligibility,
        "requires_manual_location_review": work_mode is None,
    }
    return ParsedTelegramVacancy(record=record, target_role_match=target_match), None


def _split_sections(text: str) -> tuple[list[tuple[str | None, str]], str]:
    lines = text.splitlines()
    headings: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        heading = unicodedata.normalize("NFKC", line)
        title_match = TITLE_LABEL_RE.match(heading)
        if title_match:
            headings.append((index, _clean_title(title_match.group(1))))
            continue
        numbered = NUMBERED_TITLE_RE.match(heading)
        if numbered and JOB_TITLE_WORD_RE.search(numbered.group(1)):
            headings.append((index, _clean_title(numbered.group(1))))
    if len(headings) >= 2:
        preamble = "\n".join(lines[: headings[0][0]]).strip()
        sections: list[tuple[str | None, str]] = []
        for position, (start, title) in enumerate(headings):
            end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
            body = "\n".join(lines[start:end]).strip()
            sections.append((title, body))
        return sections, preamble
    if MULTIPLE_RE.search(text):
        return [], ""
    title_hint = headings[0][1] if headings else None
    return [(title_hint, text)], ""


def _extract_title(text: str, hint: str | None) -> str | None:
    if hint:
        return _clean_title(hint)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        match = TITLE_LABEL_RE.match(line)
        if match:
            return _clean_title(match.group(1))
    for line in lines[:8]:
        cleaned = _clean_title(line)
        if JOB_TITLE_WORD_RE.search(cleaned) and not COMPANY_RE.match(line) and not LOCATION_RE.match(line):
            return cleaned
    return None


def _clean_title(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"^(?:#(?:vacancy|вакансия)\s*)+", "", value.strip(), flags=re.IGNORECASE)
    value = value.strip(" \t#*•📌💼🔥🚀–—-")
    value = re.split(r"\s+\|\s+", value, maxsplit=1)[0]
    parts = re.split(r"\s+/\s+", value)

    if len(parts) > 1:
        title_parts = [parts[0]]
        for part in parts[1:]:
            if JOB_TITLE_WORD_RE.search(part):
                title_parts.append(part)
            else:
                break
        value = " / ".join(title_parts)
    return normalize_space(value)[:200]


def _extract_labeled(text: str, pattern: re.Pattern[str]) -> str | None:
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            value = normalize_space(match.group(1)).strip(" #*•")
            return value[:200] if value else None
    return None


def _extract_location(text: str) -> str | None:
    labeled = _extract_labeled(text, LOCATION_RE)
    if labeled:
        return labeled
    for line in text.splitlines():
        if re.search(r"\b(?:remote|hybrid|onsite|on-site|Tbilisi|Тбилиси|удал[её]нно|гибрид)\b", line, re.IGNORECASE):
            return normalize_space(line)[:240]
    return None


def _extract_requirements(text: str) -> str | None:
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if REQUIREMENTS_RE.search(line)), None)
    if start is None:
        return None
    selected: list[str] = []
    for line in lines[start:]:
        if selected and re.match(
            r"^\s*(?:responsibilities|duties|about|location|salary|apply|обязанности|о компании|локация|"
            r"зарплата|отклик)\s*[:—-]?\s*$",
            line,
            re.IGNORECASE,
        ):
            break
        selected.append(line)
    result = "\n".join(selected).strip()
    return result or None


def _is_service_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return True  # Невалидную ссылку безопаснее не принимать.

    telegram_host = (parsed.hostname or "").lower() in {
        "t.me",
        "telegram.me",
        "www.t.me",
        "www.telegram.me",
    }
    path = parsed.path.lower().lstrip("/")
    return telegram_host and (
        path.startswith("+")
        or path.split("/", 1)[0] in {"addlist", "joinchat", "share", "addstickers", "proxy", "socks", "boost"}
    )


def _is_job_page(host: str, path: str) -> bool:
    if host in {"hh.ru", "headhunter.ge"} or host.endswith((".hh.ru", ".headhunter.ge")):
        return bool(re.fullmatch(r"/vacancy/[0-9]+/?", path))
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        return bool(re.fullmatch(r"/jobs/view/(?:[\w-]+-)?[0-9]+/?", path))
    if host in {"careerspace.app", "www.careerspace.app"}:
        return bool(re.fullmatch(r"/job/[0-9]+/?", path))
    return host in {"remocate.app", "www.remocate.app"} and bool(re.fullmatch(r"/jobs/[\w-]+/?", path))


def _choose_apply_url(text: str, entity_urls: Iterable[str], message_url: str | None) -> str | None:
    # This URL may be fetched for filtering. A link alone is not an application
    # instruction (tests/test_telegram_parser_fixes.py::test_apply_destination).
    explicit: list[str] = []
    visible: list[str] = []
    for line in text.splitlines():
        visible.extend(match.group().rstrip(".,);:!?}") for match in URL_RE.finditer(line))
        label = APPLICATION_RE.search(URL_RE.sub(lambda m: " " * len(m.group()), line))
        if not label:
            continue
        rest = line[label.end() :]
        url = URL_RE.search(rest)
        handle = HANDLE_RE.search(rest)
        if handle and (not url or handle.start() < url.start()):
            explicit.append(f"https://t.me/{handle.group(1)}")
        elif url:
            explicit.append(url.group().rstrip(".,);:!?}"))

    canonical_message = canonical_url(message_url)
    direct: set[str] = set()
    for url in dict.fromkeys([*explicit, *visible, *entity_urls]):
        if _is_service_url(url):
            continue
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            continue
        canonical = canonical_url(url)
        if not canonical or canonical == canonical_message:
            continue
        if url in explicit:
            return canonical
        if _is_job_page(parsed.hostname, parsed.path):
            direct.add(canonical)
    return next(iter(direct)) if len(direct) == 1 else None


_SALARY_LABEL = re.compile(r"^[^\w]*(?:salary|compensation|зарплат[аы]|оклад|зп|з/п)\b[ \t:–—=-]*", re.IGNORECASE)
_SALARY_CURRENCY_MAP = {"$": "USD", "€": "EUR", "₽": "RUB", "₾": "GEL"}
_SALARY_CURRENCY = r"(?:\b(?:USD|EUR|RUB|RUR|GEL|лари|руб(?:лей|ля)?)\b|[$€₽₾])"
_SALARY_AMOUNT = (
    r"(?:[0-9]{1,3}(?:[, \u00a0\u202f][0-9]{3})+|[0-9]+)(?:[.,][0-9]{1,2})?"
    r"(?:[ \t]*[kк](?!\w)|[ \t]*тыс\b\.?)?"
)
_SALARY_BOUNDS = re.compile(
    rf"^[ \t]*(?:(?P<bound>up[ \t]+to|from|от|до)[ \t]+)?"
    rf"(?P<currency1>{_SALARY_CURRENCY})?[ \t]*(?P<first>{_SALARY_AMOUNT})"
    rf"[ \t]*(?P<currency2>{_SALARY_CURRENCY})?"
    rf"(?:[ \t]*(?:[-–—]|\bto\b|\bдо\b)[ \t]*(?P<currency3>{_SALARY_CURRENCY})?"
    rf"[ \t]*(?P<last>{_SALARY_AMOUNT})[ \t]*(?P<currency4>{_SALARY_CURRENCY})?)?(?![\d])",
    re.IGNORECASE,
)
_SALARY_TERMS = {
    "month": r"\bmonthly\b|(?:/|\bper\s+|\ba\s+)\s*month\b|\b(?:(?:в|за)\s+месяц|ежемесячно)\b|/\s*мес\b\.?",
    "year": r"\b(?:annual(?:ly)?|yearly)\b|(?:/|\bper\s+|\ba\s+)\s*(?:year|yr)\b|\b(?:в год|ежегодно)\b|/\s*год\b",
    "hour": r"\bhourly\b|(?:/|\bper\s+|\ban\s+)\s*(?:hour|hr)\b|\b(?:в час|почасово)\b|/\s*час\b",
    "day": r"\bdaily\b|(?:/|\bper\s+|\ba\s+)\s*day\b|\bв день\b|/\s*день\b",
    "week": r"\bweekly\b|(?:/|\bper\s+|\ba\s+)\s*week\b|\bв неделю\b|/\s*нед\b\.?",
    "project": r"(?:/|\bper\s+)\s*project\b|\bза проект\b",
    "gross": r"\b(?:gross|before\s+tax(?:es)?|до\s+вычета\s+налог[а-яё]*|до\s+налог[а-яё]*)\b",
    "net": r"\b(?:net|after\s+tax(?:es)?|take[- ]home|на\s+руки|после\s+вычета\s+налог[а-яё]*)\b",
}


def _salary_number(raw: str) -> float:
    suffix = re.search(r"(?:[kк]|тыс\.?)$", raw, re.IGNORECASE)
    numeric = re.sub(r"\s+", "", raw[: suffix.start()] if suffix else raw)
    if re.search(r",[0-9]{1,2}$", numeric):
        head, tail = numeric.rsplit(",", 1)
        numeric = head.replace(",", "") + "." + tail
    else:
        numeric = numeric.replace(",", "")
    return float(numeric) * (1000 if suffix else 1)


def _extract_salary(text: str) -> tuple[float | None, float | None, str | None, str | None, str | None]:
    lines = text.splitlines()
    labeled = [line[match.end() :] for line in lines if (match := _SALARY_LABEL.match(line))]
    bare = (line.lstrip(" \t•*–—-") for line in lines)
    for line in labeled or bare:
        match = _SALARY_BOUNDS.match(line)
        if match is None:
            continue
        codes = set()
        for index in range(1, 5):
            code = match[f"currency{index}"]
            if code:
                canonical = _SALARY_CURRENCY_MAP.get(code, code.upper())
                if canonical.startswith("РУБ") or canonical == "RUR":
                    canonical = "RUB"
                codes.add("GEL" if canonical == "ЛАРИ" else canonical)
        if not labeled and not codes:
            continue
        suffix = line[match.end() :]
        if len(codes) > 1 or re.search(r"\d", suffix):
            continue
        first = _salary_number(match["first"])
        last = _salary_number(match["last"]) if match["last"] else None
        if (
            last is not None
            and not match["currency2"]
            and re.fullmatch(r"\d{1,3}(?:[.,]\d{1,2})?", match["first"])
            and re.search(r"(?:[kк]|тыс\.?)$", match["last"], re.IGNORECASE)
            and first * 1000 <= last
        ):
            first *= 1000  # e.g. «150–200 тыс. ₽» shares the multiplier.
        upper_only = bool(match["bound"] and match["bound"].casefold() not in {"from", "от"})
        if last is not None and (upper_only or first > last):
            continue
        min_amount, max_amount = (None, first) if upper_only else (first, last)
        terms = set()
        for name, pattern in _SALARY_TERMS.items():
            suffix, count = re.subn(pattern, " ", suffix, flags=re.IGNORECASE)
            if count:
                terms.add(name)
        bases = terms & {"gross", "net"}
        periods = terms - bases
        # Unsupported qualifiers and conflicting units/bases are not monthly evidence.
        if suffix.strip(" \t,.;()") or len(periods) > 1 or len(bases) > 1:
            return min_amount, max_amount, next(iter(codes), None), "unknown", None
        return min_amount, max_amount, next(iter(codes), None), next(iter(periods), None), next(iter(bases), None)
    return None, None, None, None, None


def _extract_work_mode(text: str) -> str | None:
    labeled_context = "\n".join(match.group(0) for line in text.splitlines() if (match := LOCATION_RE.match(line)))
    return _work_mode_from_text(labeled_context) or _work_mode_from_text(text)


def _work_mode_from_text(text: str) -> str | None:
    text = work_mode_evidence(text)
    remote = re.search(
        r"\b(?:remote|remotely|work from home|удал[её]нн(?:о|ый|ая|ое|ые|ую)|удал[её]нка)\b",
        text,
        re.IGNORECASE,
    )
    remote_option = re.search(
        r"\b(?:remote|удал[её]нно)\s*(?:or|или|/)\s*(?:hybrid|onsite|on-site|гибрид|офис)\b|"
        r"\b(?:hybrid|onsite|on-site|гибрид|офис)\s*(?:or|или|/)\s*(?:remote|удал[её]нно)\b",
        text,
        re.IGNORECASE,
    )
    if remote and remote_option:
        return "remote"
    if re.search(r"\b(?:hybrid|гибрид)\b", text, re.IGNORECASE):
        return "hybrid"
    if re.search(r"\b(?:onsite|on-site|in[ -]office|office-based|офис)\b", text, re.IGNORECASE):
        return "onsite"
    if remote:
        return "remote"
    return None


def _message_signals(text: str) -> dict[str, bool]:
    first_lines = [unicodedata.normalize("NFKC", line.strip()) for line in text.splitlines() if line.strip()][:8]
    location_signal = (
        any(LOCATION_RE.match(line) for line in text.splitlines())
        or _extract_work_mode(text) is not None
        or re.search(r"\b(?:Tbilisi|Тбилиси)\b", text, re.IGNORECASE)
    )
    return {
        "vacancy_marker": bool(VACANCY_MARKER_RE.search(text)),
        "title": any(TITLE_LABEL_RE.match(line) or JOB_TITLE_WORD_RE.search(line) for line in first_lines),
        "company": bool(any(COMPANY_RE.match(line) for line in text.splitlines())),
        "responsibilities": bool(RESPONSIBILITY_RE.search(text)),
        "requirements": bool(REQUIREMENTS_RE.search(text)),
        "location": bool(location_signal),
        "salary": bool(SALARY_RE.search(text)),
        "application": bool(APPLICATION_RE.search(text) or URL_RE.search(text)),
    }


def _matches_any(text: str, patterns: Iterable[str]) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def _clean_text(value: str) -> str:
    lines = [line.rstrip() for line in value.replace("\r\n", "\n").replace("\r", "\n").splitlines()]
    return "\n".join(lines).strip()
