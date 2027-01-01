from __future__ import annotations

import re

from .config import Preferences
from .models import NormalizedVacancy


def work_mode_evidence(text: str) -> str:
    # Work format must not be inferred from remote technology/customers or negation.
    return re.sub(
        r"\b(?:no|not|without)\s+remote(?:\s+(?:work|working|option))?\b|"
        r"\bremote\s+(?:work\s+)?(?:is\s+)?(?:not\s+(?:available|offered|allowed)|unavailable)\b|"
        r"\bremote\s+(?:access|desktop|control|clients?|customers?|servers?|devices?|systems?)\b|"
        r"\bdistributed\s+(?:systems?|databases?|computing|transactions?)\b|"
        r"\bне\s+удал[её]нн\w*\b|\bудал[её]н\w*\s+(?:доступ|клиент\w*|нет|не\s+предусмотрена)\b",
        " ",
        text.casefold(),
    )


def detect_work_mode(text: str, preferences: Preferences) -> str:
    lowered = work_mode_evidence(text)
    if any(_contains_work_mode_keyword(lowered, keyword) for keyword in preferences.location.hybrid_keywords):
        return "hybrid"
    if any(_contains_work_mode_keyword(lowered, keyword) for keyword in preferences.location.onsite_keywords):
        return "onsite"
    if any(_contains_work_mode_keyword(lowered, keyword) for keyword in preferences.location.remote_keywords):
        return "remote"
    return "unknown"


def _contains_work_mode_keyword(text: str, keyword: str) -> bool:
    keyword = keyword.strip().lower()
    if not keyword:
        return False
    return keyword in text


_CITY_WORK_MODE = r"(?:on[- ]?site|hybrid|office[- ]based|in[ -]office|гибрид(?:ный|но)?|в офисе)"
_CITY_SEPARATOR = r"[ \t]*(?:(?:in|в)\b[ \t]+|[,:(–—-][ \t]*)?"
_CITY_FIELD = r"(?:location|work location|office|work format|format|локация|местоположение|офис|формат(?: работы)?)"


def detect_allowed_city(text: str, preferences: Preferences, *, location: str | None = None) -> str | None:
    """Require a work-location field or a local work-mode cue, not a city mention."""
    for city in preferences.location.onsite_hybrid_allowed_cities:
        name = rf"(?<![\w-]){re.escape(city)}(?![\w-])"
        mode = rf"(?:{_CITY_WORK_MODE}\b{_CITY_SEPARATOR})?"
        value = rf"{mode}{name}(?=[ \t]*(?:[,()/·|.;]|$))"
        if re.match(rf"[ \t]*{value}", location or "", re.IGNORECASE):
            return city
        if re.search(rf"^[ \t]*{_CITY_FIELD}[ \t]*[:–—-][ \t]*{value}", text, re.IGNORECASE | re.MULTILINE):
            return city
        if re.search(rf"\b{_CITY_WORK_MODE}\b{_CITY_SEPARATOR}{name}", text, re.IGNORECASE):
            return city
    return None


_REMOTE_RESTRICTED_PLACE = (
    r"(?:EU|EEA|UK|USA?|United States|United Kingdom|Canada|Australia|Cyprus|Spain|Germany|"
    r"France|Poland|Portugal|Italy|Netherlands|Serbia|Armenia|Belarus|Russia|"
    r"Кипр[ае]?|Испани[ия]|Германи[ия]|Серби[ия]|Армени[ия]|Беларус[ьи]|Росси[ия]|РФ|РБ)"
)
_GEORGIA_COUNTRY = r"(?:Georgia|Грузи[ияю])"
_ALTERNATIVE_COUNTRY = rf"(?:{_REMOTE_RESTRICTED_PLACE}|{_GEORGIA_COUNTRY})"
_COUNTRY_ALTERNATIVES = re.compile(
    rf"\b{_ALTERNATIVE_COUNTRY}\b(?:[ \t]*,[ \t]*{_ALTERNATIVE_COUNTRY}\b)*"
    rf"(?:(?:[ \t]*,?[ \t]+(?:or|или|либо)[ \t]+|[ \t]*/[ \t]*)"
    rf"(?:(?:from|in|из|в)[ \t]+)?{_ALTERNATIVE_COUNTRY}\b)+",
    re.IGNORECASE,
)
_ALTERNATIVE_WORK_CUE = re.compile(
    r"\b(?:only[ \t]+(?:from|in|for)|только[ \t]+(?:из|в|для|на территории)|"
    r"(?:based|located|resident|reside|live)[ \t]+in|(?:находиться|проживать|быть)[ \t]+в|"
    r"remote(?:ly)?(?:[ \t]+(?:within|from|in))?|"
    r"удал[её]нн(?:о|ая работа|ый формат)(?:[ \t]+(?:по|из|в|для))?)"
    r"[ \t,:()–—-]*$",
    re.IGNORECASE,
)


def mask_georgia_location_alternatives(text: str, *, structured: bool = False) -> tuple[str, bool]:
    """Mask an individual country disjunction, never a separate location constraint."""
    eligible = False

    def replace(match: re.Match[str]) -> str:
        nonlocal eligible
        if not re.search(rf"\b{_GEORGIA_COUNTRY}\b", match[0], re.IGNORECASE):
            return match[0]
        # Do not make a US-state qualifier into eligibility from Georgia the country.
        if re.search(
            r"\bGeorgia[ \t]+(?:State|USA?)\b|\bGeorgia[ \t]*,[ \t]*USA?\b", text[match.start() :], re.IGNORECASE
        ):
            return match[0]
        line_start = text.rfind("\n", 0, match.start()) + 1
        prefix = text[line_start : match.start()]
        eligible = eligible or bool(
            (structured and not prefix.strip())
            or _ALTERNATIVE_WORK_CUE.search(prefix)
            or re.match(r"[ \t]+only\b", text[match.end() :], re.IGNORECASE)
        )
        return "[country alternative]"

    return _COUNTRY_ALTERNATIVES.sub(replace, text), eligible


def classify_remote_eligibility(text: str, work_mode: str | None, location: str | None) -> str | None:
    if work_mode != "remote":
        return None
    # Working hours do not establish a country-of-residence restriction.
    timezone_pattern = (
        r"\b(?:EU|EEA|EMEA|Europe|UK|USA?|CIS)\s+(?:(?:working|business)\s+)?"
        r"(?:hours|time\s*zones?)\b"
    )
    text = re.sub(timezone_pattern, "[timezone]", text, flags=re.IGNORECASE)
    location_text = re.sub(timezone_pattern, "[timezone]", location or "", flags=re.IGNORECASE)
    restricted_place = _REMOTE_RESTRICTED_PLACE
    if re.search(
        r"\b(?:Georgia\s+(?:is\s+)?not\s+(?:supported|eligible|permitted|allowed)|"
        r"(?:work|working)\s+from\s+Georgia\s+(?:is\s+)?not\s+(?:permitted|allowed))\b",
        text,
        re.IGNORECASE,
    ):
        return "explicit_restricted"
    original_location_text = location_text
    text, body_alternative = mask_georgia_location_alternatives(text)
    location_text, field_alternative = mask_georgia_location_alternatives(location_text, structured=True)
    if re.search(rf"\b{restricted_place}\b", location_text, re.IGNORECASE):
        return "explicit_restricted"
    restricted_patterns = (
        # A remote-work location clause, not a mention of clients or a time zone alone.
        r"\bудал[её]н(?:н(?:о|ая\s+работа|ый\s+формат)|ка)\b[^\S\n]*(?:[(:–—-][^\S\n]*)?"
        r"(?:только\s+)?с\s+территории\s+(?:РФ|России|Российской\s+Федерации)\b"
        r"(?=[ \t]*(?:[).;!\n]|$|,[ \t]*(?:(?:UTC|GMT)[ \t]*[+-]|МСК\b)))",
        # "only from Germany" / "только из России"
        rf"\b(?:only|только)\s+(?:from|in|for|для|из|в)\s+(?:the\s+)?{restricted_place}\b",
        # Common compact Telegram wording: "EU only".
        r"\b(?:EU|EEA|UK|USA?|РФ|Россия)\s+only\b",
        r"\b(?:только)\s+(?:EU|EEA|UK|USA?|РФ|Россия)\b",
        r"\bremote(?:ly)?\s*(?:[-—,:()]|\s)*(?:within|in|from)\s+(?:the\s+)?"
        r"(?:EU|EEA|UK|USA?)\b",
        r"\bremote(?:ly)?\s*[-—,:()]\s*(?:the\s+)?(?:EU|EEA|UK|USA?)\b",
        r"\b(?:EU|EEA|UK|USA?)\s*[-—,:()]?\s+remote\b",
        r"\b(?:удал[её]нн(?:о|ый|ая|ое|ые|ую)|удал[её]нка)\s*(?:по|из|в|для)?\s*"
        r"(?:РФ|РБ|Росси[ия]|Беларус[ьи])\b",
        r"\b(?:РФ|РБ|Росси[ия]|Беларус[ьи])(?:\s*[-/]\s*(?:РФ|РБ|Росси[ия]|Беларус[ьи]))?"
        r"\s*\(?\s*(?:удал[её]нн(?:о|ый|ая|ое|ые|ую)|удал[её]нка)\b",
        # Residency/location requirements without the word "only".
        r"\b(?:must|required\s+to|should)\s+be\s+(?:based|located|resident)\s+in\s+"
        rf"(?:the\s+)?{restricted_place}\b",
        r"\b(?:must|required\s+to)\s+(?:reside|live)\s+in\s+(?:(?:the|an?)\s+)?"
        rf"{restricted_place}\b",
        r"\b(?:нужно|необходимо|долж(?:ен|на|ны))\s+(?:находиться|проживать|быть)\s+в\s+"
        rf"{restricted_place}\b",
    )
    is_restricted = any(re.search(pattern, text, re.IGNORECASE) for pattern in restricted_patterns)
    if is_restricted:
        return "explicit_restricted"
    if (
        body_alternative
        or field_alternative
        or re.search(
            r"\b(?:Tbilisi|Georgia|Тбилиси|Грузи[ия])\b",
            original_location_text if field_alternative else location_text,
            re.IGNORECASE,
        )
        or re.search(
            r"\b(?:only\s+(?:from|in)\s+Georgia|Georgia\s+only|только\s+(?:из|в)\s+Грузи[ия]|"
            r"remote(?:ly)?[ \t]+from[ \t]+Georgia\b(?![ \t]*(?:State|USA?\b|,[ \t]*USA?\b))|"
            r"удал[её]нно[ \t]*[(:–—-]?[ \t]*(?:из Грузии|с территории Грузии)|"
            r"(?:based|located|resident)\s+in\s+Georgia|(?:находиться|проживать|быть)\s+в\s+Грузии)\b",
            text,
            re.IGNORECASE,
        )
    ):
        return "explicit_allowed_location"
    if re.search(
        r"\b(?:worldwide|anywhere|any country|all countries|по всему миру|из любой страны)\b|"
        r"\b(?:remote(?:ly)?|work|hire|hiring)\s+globally\b|\bglobal\s+remote\b",
        text,
        re.IGNORECASE,
    ):
        return "explicit_global"
    return None


def vacancy_remote_eligibility(vacancy: NormalizedVacancy) -> str | None:
    """Interpret one version; HH's area is not a remote-residency requirement."""
    text = "\n".join([vacancy.description_text or "", vacancy.requirements_text or ""])
    location = None if vacancy.source == "headhunter" else ", ".join(vacancy.location_restrictions)
    detected = classify_remote_eligibility(text, vacancy.work_mode, location)
    stored = vacancy.international_remote_eligibility
    return detected if detected == "explicit_restricted" or stored in {None, "unknown"} else stored
