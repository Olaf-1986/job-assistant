"""Role-local evidence. Never treat the customer's address as a work location."""

import re
from urllib.parse import urlsplit

from . import lp_terms as roles
from .deduplicate import url_identity_keys
from .filters import _active_company_exclusion, _low_salary_reason
from .language import LANGUAGE_NAME_PATTERNS, detect_language, explicit_unsupported_language_requirements
from .location import classify_remote_eligibility
from .lp_text import EMAIL, HANDLE, erase, rx

EXTRA_PLACES = (
    "Noida|Riga|Latvia|Sweden|Chandigarh|Abu Dhabi|Minnesota|Tennessee|Newport|Bulgaria|Chennai|"
    "Gurugram|Gurgaon|Ahmedabad|Kolkata|Karachi|Lahore|Jaipur|Kochi|Indore|Islamabad|Riyadh|"
    "Saudi Arabia|Jakarta|Indonesia|Malaysia|Kuala Lumpur|Philippines|Manila|Qatar|Doha|Egypt|"
    "Nigeria|Lagos|South Africa|Sydney|Melbourne|Dublin|Amsterdam|Atlanta|Chicago|California|"
    "Texas|Dallas|Columbus|Austin|Seattle|Michigan|Ohio|New Jersey|Florida|Boston|Charlotte|"
    "Phoenix|New Delhi|Brisbane|Madrid|Bangkok|Lisbon|Kyiv|Минск|Минске|Санкт-Петербург|Алматы|"
    "Ереван|Вильнюс|Киев|Krakow|Prague|Vilnius|Yerevan|Batumi|Батуми"
).split("|")
PLACES = {**roles.PLACES, **{x: rx(r"\b" + x + r"\b") for x in EXTRA_PLACES}}
PLACES.update(
    {
        "USA (state)": re.compile(
            (
                r"(?:,\s*|\b[A-Z][a-z]+[ \t]+)(?:TX|CA|MI|IL|NY|FL|NJ|AZ|VA|OH|GA|NC|MN|PA|MA|WI|MD|UT|TN|SC|"
                r"WA|CT|MO|CO|AL|DE|NH|KY|IA|LA|NV|DC|RI|KS|AR|OK|NE|HI|NM|VT|SD|ND|WV|AK|MT|WY|"
                r"MS)\b(?!\s+[A-Z]{2})"
            )
        ),
        "Georgia (US)": rx(r"\b(?:Georgia\s*,?\s*(?:USA?|state|United States)|state of Georgia|Atlanta,? Georgia)\b"),
        "EU": rx(r"\b(?:EU|EEA|евросоюз\w*|ЕС)\b"),
        "Worldwide": rx(
            (
                r"\b(?:worldwide|anywhere|any country|all countries|по всему миру|из любой страны|из любой "
                r"точки мира|globally)\b"
            )
        ),
    }
)
NEUTRAL = rx(
    (
        r"\b(?:(?:client|customer|headquarters|hq|vendor|employer|company|заказчик\w*|клиент\w*|"
        r"юрисдикци\w*)\s*(?:(?:is |based |located )*(?:in|from|из|в)\s+|[:–-]\s*)(?:the )?[\w-]+(?: "
        r"(?:States|Kingdom))?|(?:US|USA|EU|EEA|EMEA|UK|India|Germany|Poland|Canada|Georgia|Tbilisi|"
        r"Europe|United States|United Kingdom|США|Грузии|ЕС|РФ)(?:[- ]based)?\s+(?:(?:working|"
        r"business|office) )?(?:clients?|customers?|time ?zones?|hours|market|headquarters|"
        r"jurisdiction|team|company|firms?|businesses|компани\w*|клиент\w*|заказчик\w*)|(?:clients?|"
        r"customers?) (?:in|around|from) (?:the )?(?:world|[\w-]+)|Bank of Georgia)\b"
    )
)
EXCEPT = rx(
    (
        r"\b(?:(?:except|excluding|excludes?|not (?:from|in)|outside|кроме|исключая|за исключением|"
        r"нельзя из)\s+(?:georgia|tbilisi|грузии|тбилиси)|(?:georgia|tbilisi|грузия) (?:is "
        r")?(?:excluded|not (?:eligible|allowed|supported|permitted)|исключена))\b"
    )
)
RELOC = rx(
    (
        r"\b(?:(?:mandatory|required(?: to)?|must|need to|willing to|обязательн\w*)\s+(?:be willing "
        r"to )?(?:relocate|relocation|переезд|релокац\w*)|(?:relocation|переезд|релокация)(?: to "
        r"\w+)? (?:is )?(?:required|mandatory|обязател\w*))\b"
    )
)
AREA = (
    r"(?:EU|EEA|UK|(?-i:US)|USA|United States|India|Canada|Germany|France|Russia|Poland|Indonesia|"
    r"Australia|РФ|России|России?я|РБ|Беларуси|ЕС|Евросоюза|Индии|США)"
)
RESTRICT = rx(
    (
        r"\b(?:USC(?:\s*[/,&-]\s*(?:GC|EAD))*\s+only|(?:only|must be|visa\s*:)\s*(?:USC|GC|US "
        r"citizens?)|(?:W-?2|C2C) only|(?:local (?:residents?|citizens?|candidates?)|locals?|"
        r"citizens? local) only|(?:indonesian?|indian|american|canadian|european) (?:citizens?|"
        r"nationals?|residents?|locals?)|(?:only |must be |только )?(?:local )?"
    )
    + AREA
    + (
        r"[- ](?:based (?:candidates?|applicants?)|residents?|citizens?|nationals?|green card|work "
        r"(?:permits?|authori[sz]ation)|passport holders?|only)|(?:residents?|citizens?|residency|"
        r"right to work|work authori[sz]ation|authori[sz]ed to work|work permits?|eligible to work|"
        r"based|must (?:live|reside)|проживание|гражданство|граждане|резиденты) (?:of |in |for |в "
        r")?(?:the )?"
    )
    + AREA
    + r"|(?:only|только) (?:from |in |для |из |в )?(?:the )?"
    + AREA
    + r"|remote(?:ly)?\s*(?:[-(:,]|in|from|within)?\s*(?:the )?"
    + AREA
    + r")\b"
)
LOCAL = rx(
    (
        r"\b(?:locals? only|only locals?|citizens? local|local (?:citizens?|candidates?) only|local "
        r"to|must be local|local residents only|местн\w+ жител\w*)\b"
    )
)
AUTH = rx(
    (
        r"\b(?:residents?|usc|gc|w-?2|work permits?|right to work|work authori[sz]ation|eligible to "
        r"work|authori[sz]ed to work|sponsorship|citizens?(?:hip)?|гражданств\w*|разрешение на работу|"
        r"виз\w+|local candidates|visa (?:status|required)|резидент\w*)\b"
    )
)
CONFLICT = rx(r"\b(?:not remote|no remote|remote (?:is )?not (?:available|allowed)|не удал[её]н\w*|без удал[её]н\w*)\b")
REMOTE = rx(roles.MODE["remote"] + r"|\b(?:work from anywhere|work remotely|home[- ]based|удал[её]нка)\b")
OFFICE = rx(roles.MODE["onsite"] + r"|\b(?:office|wfo|work from office|on premises)\b")
HYBRID = rx(roles.MODE["hybrid"])
ANCHOR = rx(
    (
        r"\b(?:work ?location|locations?|job site|office|onsite|on-site|hybrid|must (?:be|reside|"
        r"live)|based in|remote|from|only|residents?|локация|город|офис\w*|гибрид\w*|из|в|in)\b|📍"
    )
)
SKIP_GEO = rx(
    (
        r"\b(?:not (?:limited|restricted) to [\w]+|not [\w]+ only|no (?:need for |mandatory "
        r")?relocation(?: required)?|relocation (?:not required|optional)|без релокации|no (?:work "
        r"permit|visa) required|no residency restrictions|no office|not onsite|no onsite|office "
        r"(?:suite|365|tools)|ms office|microsoft office|back office|front office|home office|remote "
        r"sensing)\b"
    )
)
WAIVED = rx(
    (
        r"\b(?:no (?:US|EU|UK|foreign) (?:work authori[sz]ation|work permit|visa)(?: (?:is "
        r")?required)?|(?:US|EU|UK) (?:work authori[sz]ation|work permit|visa) (?:is )?not required|"
        r"no need to relocate|relocation is not required|not required to relocate|переезд не "
        r"требуется|релокация не нужна|(?:US|EU|UK) only for (?:billing|tax purposes)|(?:client|"
        r"customer)(?:['’]s)? jurisdiction\s*[:–-]?\s*(?:is |in )?(?:the )?(?:USA?|UK|EU|United "
        r"States))\b"
    )
)
WORKPLACE = rx(
    r"\b(?:work[ -]?location|job location|location|место работы|локация)\s*[:–|-]\s*(?:the )?"
    + AREA
    + r"\b(?:\s*[(–|-]?\s*(?:remote|удал\w*))?(?=\s*(?:[).!\n|]|$))"
)
RESIDE = rx(
    (
        r"\b(?:must (?:be (?:based|located)|live|reside) in|must work from|обязательно проживание в|"
        r"должны проживать в)\s+(?:the )?$"
    )
)


def geography(s, mark):
    g = erase(WAIVED, erase(SKIP_GEO, erase(NEUTRAL, s)))
    neg = CONFLICT.search(g)
    g = erase(CONFLICT, g)
    modes = {k: m for k, p in [("remote", REMOTE), ("onsite", OFFICE), ("hybrid", HYBRID)] if (m := p.search(g))}
    for k, m in modes.items():
        mark(k, m)
    if "hybrid" in modes:
        modes.pop("onsite", None)
    mode = next(iter(modes)) if len(modes) == 1 else "unknown"
    places = {}
    for name, pattern in PLACES.items():
        for m in pattern.finditer(g):
            before = g[max(0, m.start() - 85) : m.start()]
            after = g[m.end() : m.end() + 48]
            if re.search(
                (
                    r"\b(?:clients?|customers?|headquartered|offices|teams?|firms?|markets?|operations?|projects?|"
                    r"заказчик\w*|клиент\w*)\s+(?:in |across |из |в )?$"
                ),
                before,
                re.I,
            ) or re.match(r"\s+(?:time|zone|business hours|clients?|customers?|jurisdiction|hours)\b", after, re.I):
                continue
            if (
                name == "Worldwide"
                and m[0].lower() == "globally"
                and not re.search(r"(?:remote|work|apply)\s+$", before, re.I)
            ):
                continue
            if name == "Worldwide" and not (
                re.search(
                    (
                        r"\b(?:remote\w*|work|location|hire|hiring|open to|apply from|based|candidates?|удал\w*|"
                        r"работ\w*)\b[^.!?;]{0,42}$"
                    ),
                    before,
                    re.I,
                )
                or re.match(r"\W{0,12}(?:remote|удал\w*)\b", after, re.I)
            ):
                continue
            if name == "USA (state)" and not (
                ANCHOR.search(before) or re.match(r"\s*\(?\s*(?:hybrid|onsite|remote)", after, re.I)
            ):
                continue
            if name in ("Georgia", "Tbilisi") and not (
                ANCHOR.search(before)
                or re.match(
                    r"\W{0,15}(?:remote|hybrid|onsite|office|only|allowed|eligible|гибрид|офис|удал\w*|разреш\w*)",
                    after,
                    re.I,
                )
                or re.search(r"\b(?:work|работ\w*|доступ\w*)\b", before, re.I)
            ):
                continue
            if name not in ("EMEA", "Europe", "CIS", "Worldwide", "Georgia (US)") and not (
                ANCHOR.search(before)
                or mode in ("onsite", "hybrid")
                or LOCAL.search(g)
                or re.match(r"\W{0,8}(?:only|remote|based|residents?|citizens?|hybrid|onsite)", after, re.I)
            ):
                continue
            places[name] = m
            break
    if "Georgia (US)" in places:
        places.pop("Georgia", None)
    if "Tbilisi" in places:
        places.pop("Georgia", None)
    for m in places.values():
        mark("location", m)
    allowed = {"Georgia", "Tbilisi", "Worldwide"} & places.keys()
    foreign = places.keys() - allowed - {"EMEA", "Europe", "CIS", "APAC", "LATAM"}
    loc = ", ".join(sorted(places)) or None

    def result(reason=None, m=None, block=False):
        if m:
            mark(reason, m)
        return mode, loc, ([reason] if block else []), ([reason] if reason and not block else [])

    for pattern, reason in [(RELOC, "relocation"), (EXCEPT, "georgia_excluded")]:
        if m := pattern.search(g):
            return result(reason, m, True)
    # Country clauses are evaluated after stripping client, timezone and optional exceptions.
    classified = classify_remote_eligibility(g, mode, None)
    restricted = RESTRICT.search(g)
    if "Georgia (US)" in places:
        return result("outside_georgia", places["Georgia (US)"], True)
    if only := re.search(
        r"\b(?:saudi nationals only|visa\s*:\s*(?:stem )?opt\b|USC only|EU residents only)\b", g, re.I
    ):
        return result("restricted_location", only, True)
    if remote_area := re.search(
        r"\b(?:remote|work) (?:from )?anywhere (?:within|in) (?:the )?" + AREA + r"\b", g, re.I
    ):
        return result("restricted_location", remote_area, True)
    if (local := LOCAL.search(g)) and foreign:
        return result("local_only", local, True)
    if (
        mode == "remote"
        and (workplace := WORKPLACE.search(g) or re.search(r"\blocation\W{0,8}" + AREA + r"\W{0,7}remote\b", g, re.I))
        and not allowed
    ):
        return result("restricted_location", workplace, True)
    for name in sorted(foreign):
        m = places[name]
        if RESIDE.search(g[: m.start()]) and not re.match(r"\s*(?:/|or|или)\s*", g[m.end() :], re.I):
            return result("restricted_location", m, True)
    if (restricted and not LOCAL.fullmatch(restricted[0])) or classified == "explicit_restricted":
        if not re.search(r"(?:\bor\b|или|/)\s*(?:georgia|tbilisi|грузи\w*|тбилиси)\b", g, re.I):
            return result("restricted_location", restricted or AUTH.search(g) or ANCHOR.search(g), True)
    alternative = re.search(r"\b" + AREA + r"\s*(?:/|or|или)\s*(?:Georgia|Грузия|Грузии)\b", g, re.I)
    if (
        len(modes) > 1
        or (neg and "remote" in modes)
        or (foreign and allowed and not (mode == "remote" and alternative))
    ):
        return result("conditions_conflict", neg)
    if mode in ("hybrid", "onsite") and foreign:
        return result("office_outside_tbilisi", places[sorted(foreign)[0]], True)
    if mode == "remote" and (
        travel := re.search(r"\b(?:occasional travel|travel (?:is )?required|must travel|командировк\w+)\b", g, re.I)
    ):
        return result("travel", travel)
    if (a := AUTH.search(g)) or (a := LOCAL.search(g)):
        return result("work_rights", a)
    if mode in ("onsite", "hybrid") and "Tbilisi" not in allowed:
        return result("office_city_unclear")
    if mode == "remote" and (
        not allowed
        or (
            "Worldwide" in allowed
            and {"Europe", "EMEA", "CIS", "APAC", "LATAM"} & places.keys()
            and "Georgia" not in allowed
        )
    ):
        return result("remote_scope_unclear")
    if mode == "unknown" and foreign and not modes and not neg:
        # A named workplace is stronger than the location of a customer or timezone.
        for name in sorted(foreign):
            m = places[name]
            if re.search(
                r"(?:\b(?:work location|location|job site|место работы|локация|город)\s*[:–|-]|📍)[^\n.!?]{0,42}$",
                g[: m.start()],
                re.I,
            ):
                return result("foreign_workplace", m, True)
    if mode == "unknown":
        return result("format_unclear")
    return result()


STACK = rx(
    (
        r"(?m)^\s*(?:(?:tech )?stack|skills|стек|технологии)\s*[:|].*$|\b(?:jira|sql|uml|bpmn|api|"
        r"python|excel|tableau|power bi|confluence|java|agile|scrum|sap)\b"
    )
)
UNKNOWN = rx(
    (
        r"\b(?:we are hiring|we.re hiring|we seek|join our team|looking for|please (?:apply|send)|"
        r"send (?:your|us)|apply here|dm (?:me|us)|hiring for|you will|work with|we need)\b"
    )
)
RU = rx(r"\b(?:ищем|требуется|нанимаем|пишите|отклик\w*|в личку|в лс|у нас|будете|нужен|вакансия)\b")
DETAILS = rx(
    (
        r"\b(?:requirements|analy[sz]e|design|build|manage|work with|responsibilities|you will|"
        r"stakeholders|collaborate|gather|develop|experience|processes|team|join|вы будете|работать|"
        r"требовани\w*|обязанности|задачи|опыт|команд\w*|процесс\w*)\b"
    )
)


def language(s, mark, title):
    clean = erase(STACK, erase(title, s))
    code = detect_language(clean)
    units = [m for m in re.finditer(r"[^\n\x00.!?]+", clean) if m[0].strip()]
    detected = []
    for m in units:
        k = detect_language(m[0])
        if (
            len(
                set(
                    re.findall(
                        (
                            r"\b(?:nosso|nossos|estamos|procurando|profissionais|para|trabalhar|conosco|você|experiência|"
                            r"equipe)\b"
                        ),
                        m[0].lower(),
                    )
                )
            )
            >= 3
        ):
            k = "pt"
        if (
            len(
                set(re.findall(r"\b(?:шукаємо|досвід\w*|роботи|вимоги|команди|працювати|нашої|знання)\b", m[0].lower()))
            )
            >= 2
        ):
            k = "uk"
        if (
            k == "unknown"
            and len(re.findall(r"[^\W\d_]", m[0])) > 10
            and re.search(r"[ієїґ\u0600-\u06ff\u0900-\u097f\u4e00-\u9fff\u10a0-\u10ff]", m[0], re.I)
        ):
            k = "other"
        detected.append((k, m))
    foreign = next(((k, m) for k, m in detected if k not in ("en", "ru", "unknown") and len(m[0].split()) >= 4), None)
    if code not in ("en", "ru", "unknown") or foreign:
        # A translated opening must stand on its own, not just a technical heading or CTA.
        for k, m in detected:
            if (
                k in ("en", "ru")
                and DETAILS.search(m[0])
                and len(m[0].split()) >= 7
                and (UNKNOWN.search(m[0]) or RU.search(m[0]) or len(m[0].split()) >= 10)
            ):
                mark("translation", m)
                return k
        if foreign:
            mark("foreign_description", foreign[1])
        return foreign[0] if foreign else code
    cue = UNKNOWN.search(clean) or RU.search(clean)
    # A short English CTA cannot establish the language of a longer unknown body.
    if any(k == "unknown" and len(re.findall(r"\b[^\W\d_]+\b", m[0])) >= 8 for k, m in detected) and not any(
        k in ("ru", "en") and DETAILS.search(m[0]) for k, m in detected
    ):
        code = "unknown"
        cue = None
    if code == "unknown" and cue:
        code = "ru" if RU.fullmatch(cue[0]) else "en"
    if not cue and not DETAILS.search(clean) and len(re.findall(r"\b[^\W\d_]+\b", clean)) < 5:
        code = "unknown"
    if cue or units:
        mark("language", cue or units[0])
    return code


THIRD = rx(
    r"\b(?:" + "|".join(v for k, v in LANGUAGE_NAME_PATTERNS.items() if k not in ("Russian", "English")) + r")\b"
)
OPTIONAL = rx(
    (
        r"\b(?:not (?:mandatory|required|necessary)|optional|(?:a )?plus|nice to have|preferred|bonus|"
        r"would be (?:an )?(?:advantage|asset)|желательн\w*|не обязател\w*|не треб\w*|плюс\w*|"
        r"преимуществ\w*)\b"
    )
)
ALT = rx(
    (
        r"\b(?:or|или|либо)\s+(?:english|russian|английск\w*|русск\w*)\b|\b(?:english|russian|"
        r"английск\w*|русск\w*)\s+(?:or|или|либо)\b"
    )
)
MANDATORY = rx(
    (
        r"\b(?:must|mandatory|compulsory|necessary|required|require|fluent|fluency|native|"
        r"proficien\w*|[abc][12]|speaking|speak|обязател\w*|требуется|знание|владение|свободн\w*)\b"
    )
)


def third_language(s):
    if jlpt := re.search(r"\bJLPT\s*N[1-5]\b", s, re.I):
        if not OPTIONAL.search(s[max(0, jlpt.start() - 24) : jlpt.end() + 24]):
            return jlpt
    for m in THIRD.finditer(s):
        before = re.split(r"[.!?;\n,]|\b(?:but|но)\b", s[: m.start()], flags=re.I)[-1][-65:]
        after = re.split(r"[.!?;\n,]|\b(?:but|но)\b", s[m.end() :], flags=re.I)[0][:65]
        clause = before + m[0] + after
        if (
            OPTIONAL.search(clause)
            or ALT.search(clause)
            or re.search(r"\b(?:no|without|не требуется)\s+$", before, re.I)
            or re.match(
                r"(?:[- ]speaking)?\s+(?:clients?|customers?|team|market|company|customers?|клиент\w*|заказчик\w*)\b",
                after,
                re.I,
            )
        ):
            continue
        if (
            re.search(r"\bJLPT\s*N[1-5]\b|\b(?:read(?:ing)?|writ(?:e|ing))\b", clause, re.I)
            or MANDATORY.search(clause)
            or explicit_unsupported_language_requirements(clause)
        ):
            return m
    return None


DM = rx(
    (
        r"\b(?:dm(?:s)?(?: (?:us|me))?|inbox me|private message|message (?:us|me)|reach out to me|"
        r"direct message|send me a message|drop me a message|пишите (?:нам|мне)|в (?:личк\w*|лс|"
        r"личные сообщения)|(?-i:ЛС))\b"
    )
)
APPLY = rx(
    (
        r"\b(?:apply|application|submit|send|forward|email|resume|cv|отклик\w*|резюме|пишите|подать|"
        r"связаться|contact|share|message)\b"
    )
)


def channels(doc, b, mark):
    raw = doc.scope(b, True)
    methods = set()
    ids = set()
    for k, pat in [
        ("dm", DM),
        ("comment", rx(r"\b(?:comment (?:below|interested)|leave a comment|напиши\w* в комментар\w*)\b")),
        ("email", EMAIL),
        ("telegram", HANDLE),
    ]:
        for m in pat.finditer(raw):
            before = raw[max(0, m.start() - 85) : m.start()]
            if re.search(r"(?:do not|don't|no|not|не|без)\s+$", before, re.I):
                continue
            if k in ("email", "telegram") and not APPLY.search(before):
                continue
            if k == "telegram" and not re.search(r"telegram|телеграм|\btg\b", before, re.I):
                continue
            mark("apply", m)
            methods.add(k)
    for m in roles.URL.finditer(raw):
        url = m[0].rstrip(".,;:!?)…]")
        keys = job_urls(url)
        before = raw[max(0, m.start() - 85) : m.start()]
        if re.search(r"(?:do not|never|don.t|не) (?:apply|откликаться)\b[^.!?]*$", before, re.I):
            continue
        if keys:
            if not any(a <= m.start() < e for a, e in b.shared):
                ids.update(keys)
            methods.add("job_link")
            mark("apply", m)
        elif APPLY.search(before) and not re.search(
            r"join (?:our|the) channel|subscribe|follow us|do not apply", before, re.I
        ):
            if re.match(r"https?://(?:www\.)?t\.me/\w+", url, re.I):
                methods.add("telegram")
            elif not re.search(r"linkedin\.com/(?:in|feed|posts|company)/", url, re.I):
                methods.add("apply_link")
            else:
                continue
            mark("apply", m)
    return sorted(methods), sorted(ids)


def employer(s, mark, preferences, now):
    names = [
        *preferences.blockers.permanent_company_exclusions,
        *(x.company for x in preferences.blockers.temporary_company_exclusions),
    ]
    for name in names:
        m = re.search(r"\b" + re.escape(name) + r"\b", s, re.I)
        if m and not re.search(r"(?:client|customer|заказчик)\W{0,8}$", s[: m.start()], re.I):
            mark("employer", m)
            return name, bool(_active_company_exclusion(name, preferences, today=now.date()))
    # Names only from an explicit company field or a legal entity. No recruiter names.
    for m in roles.COMPANY.finditer(s):
        name = m[1].strip(".")
        if not re.search(r"(?:company|employer|компания|работодатель)\s*[:=]", m[0], re.I) and not re.search(
            r"\b(?:LLC|Ltd|Inc|GmbH|ООО|Corp)\b", name
        ):
            continue
        if (
            re.fullmatch(r"[A-ZА-ЯЁ][\w& -]{1,54}", name)
            and not re.search(r"\d|Hiring|Apply|Recruiter|Remote|Analyst|Email|Contact", name, re.I)
            and name not in PLACES
        ):
            mark("employer", m)
            return name, False
    return None, False


MONEY = rx(
    (
        r"(?=[^\s])(?:(?P<kind>up to|from|от|до)[ \t]*+)?(?P<pre>USD|RUB|GEL|[$₽₾])?[ "
        r"\t]*+(?P<low>\d++(?:[, ]\d{3})*+)[ \t]*+(?:[-–—]|to|до)?[ \t]*+(?P<high>\d++(?:[, ]\d{3})*+)?[ "
        r"\t]*+(?P<post>USD|RUB|руб\.?|GEL|[$₽₾])?[ \t]*+(?P<gross>gross|net|на руки)?[ "
        r"\t]*+(?:(?:per|в|/)[ \t]*+)?(?P<period>month(?:ly)?|year(?:ly)?|annual(?:ly)?|месяц|мес|год)\b"
    )
)


def salary(s, v, mark):
    for m in MONEY.finditer(s):
        unit = m["pre"] or m["post"]
        if not unit:
            continue
        base = (m["kind"] or "").lower() in ("от", "from") and not m["high"]
        low, high = (re.sub(r"\D", "", m[k] or "") for k in ("low", "high"))
        if max(len(low), len(high)) > 18:
            continue  # malformed numeric token, not reliable salary evidence
        value = int(high or low)
        v.salary_currency = "RUB" if unit.lower().startswith("руб") else unit.upper()
        v.salary_period = "year" if m["period"].lower().startswith(("year", "annual", "год")) else "month"
        v.salary_gross = (m["gross"] or "").lower() == "gross"
        if base:
            v.salary_min = value
        else:
            v.salary_max = value
            if m["high"]:
                v.salary_min = int(low)
        mark("salary", m)
        return bool(_low_salary_reason(v))
    return False


def job_urls(url):
    """Only individual vacancies qualify. No post, profile, recruiter or short URLs."""
    if not isinstance(url, str):
        return set()
    if url.startswith("/jobs/view/"):
        url = "https://www.linkedin.com" + url
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return set()
    if parsed.scheme not in ("https", "http") or parsed.username or parsed.password:
        return set()
    if (host == "linkedin.com" or host.endswith(".linkedin.com")) and (
        match := re.fullmatch(r"/jobs/view/(?:[\w-]+-)?(\d+)/?", parsed.path)
    ):
        return {"id:linkedin:" + match[1]}
    if host in ("hh.ru", "headhunter.ge") or host.endswith((".hh.ru", ".headhunter.ge")):
        return {k for k in url_identity_keys(url) if k.startswith("id:headhunter:")}
    if host in {"jobs.lever.co", "jobs.ashbyhq.com"} and re.fullmatch(
        r"/[\w.-]+/[a-fA-F0-9-]{32,36}(?:/apply)?/?", parsed.path
    ):
        return {"url:https://" + host + parsed.path.removesuffix("/").removesuffix("/apply")}
    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"} and re.fullmatch(
        r"/[\w.-]+/jobs/\d+/?", parsed.path
    ):
        return {"url:https://" + host + parsed.path.rstrip("/")}
    return set()
