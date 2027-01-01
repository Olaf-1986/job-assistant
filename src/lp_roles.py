"""Pure Python decisions, separated from archive replay and adjudication."""

import re
from collections import Counter
from datetime import date

from .filters import _has_explicit_analyst_duties
from .lp_conditions import channels, employer, geography, language, salary, third_language
from .lp_text import (
    ADVICE,
    CLOSE,
    COLLEAGUE,
    HIRE,
    LIST_HEADER,
    NEG,
    OPEN_DIRECT,
    PITCH,
    PROMO,
    QUOTE,
    SEEK,
    STORY,
    Document,
    rx,
    target_context,
)
from .models import NormalizedVacancy
from .utils import utc_now

ORDER = ("eligible", "requires_review", "expired", "rejected")
QUESTIONS = {
    "travel": ("Предусмотрены поездки", "Куда и как часто нужно приезжать из Грузии?"),
    "post_unknown": ("Доступность не подтверждена", "Открывается ли именно эта публикация?"),
    "unknown_date": ("Дата неизвестна", "Когда опубликован пост?"),
    "role_scope": (
        "По обязанностям преобладают инвестиционные сделки и оценка бизнеса",
        "Есть ли в роли задачи по сбору требований или анализу систем?",
    ),
    "adjacent_role": (
        "Указаны профильные задачи, должность смежная",
        "Сбор требований или системный анализ — основная работа?",
    ),
    "short_title": ("Сокращение неоднозначно", "Как полностью называется должность?"),
    "status_unclear": ("Непонятно, продолжается ли набор", "На эту позицию ещё принимают отклики?"),
    "language_unclear": ("Недостаточно связного текста", "Есть полное описание на русском или английском?"),
    "format_unclear": ("Формат работы не указан однозначно", "Можно работать из Тбилиси без переезда?"),
    "remote_scope_unclear": ("Неясно, разрешена ли работа из Грузии", "Можно постоянно работать из Тбилиси?"),
    "office_city_unclear": ("Не указан город офиса", "Офис находится в Тбилиси?"),
    "work_rights": ("Неясны условия оформления", "Какое разрешение на работу требуется при оформлении из Грузии?"),
    "conditions_conflict": (
        "Условия о месте или формате противоречат друг другу",
        "Какой формат и место работы обязательны?",
    ),
    "missing_apply": ("Не найден способ подачи", "Каким способом отправить отклик именно на эту позицию?"),
    "several_links": ("Несколько ссылок на разные вакансии", "Какая ссылка относится к этой роли?"),
    "truncated": ("Текст обрывается", "Можно получить полное объявление с условиями?"),
    "unclear_title": ("Видны задачи аналитика, заголовок потерян", "На какую должность открыт набор?"),
}
FINANCE = rx(r"\b(?:m\s*&\s*a|mergers and acquisitions|investment banking|private equity|слияни\w* и поглощени\w*)\b")
VALUATION = rx(r"\b(?:valuation|financial model\w*|financial due diligence|оценк\w* бизнеса)\b")
EXPIRY = rx(r"\b(?:deadline|apply by|applications? close|до|дедлайн)\W{1,8}(\d{4}-\d\d-\d\d|\d\d\.\d\d\.\d{4})")
ROLE_CLOSED = rx(r"\b(?:closed|filled|expired|paused|on hold|закрыт\w*)\b")
DEFUNCT = rx(r"\b(?:was|were|had been|used to be|раньше|год назад) (?:looking for|hiring|искали)\b")
DETAIL = rx(
    (
        r"\b(?:description|responsibilities|location|salary|contract|duration|work mode|experience|"
        r"requirements|условия|обязанности|задачи|локация)\b"
    )
)
ONE_C = rx(r"\b1[сc]\b")
NEGATED_CLOSURE = rx(r"\b(?:not (?:yet )?(?:closed|filled)|не закрыт\w*)\b")
SEEKER_JOB = rx(r"\b(?:jobs?|positions?|opportunities|roles?)$")
RU_SEEK = rx(
    (
        r"\b(?:ищу\s+(?:(?:нов\w*|удал\w*|постоянн\w*)\s+)?(?:роль|место работы|позицию|работу|"
        r"возможности|ваканси\w+)|в поиске работы|рассматриваю (?:новые )?предложения|ищу .{0,35}(?:в "
        r"роли|на должность|на позицию)|мо[иего]{1,3} отклик\w*)\b"
    )
)
RESPONSES = rx(r"\b(?:отклик\w* (?:на|за)|отправил\w* (?:резюме|отклик\w*)|отказ\w*|ответ\w* на резюме)\b")
SELL = rx(
    r"\b(?:register (?:now|here)|enroll (?:today|now)|join (?:our|my) (?:course|bootcamp|webinar)|запишитесь на курс)\b"
)


def closure(s, now, block=None):
    clean = NEGATED_CLOSURE.sub(lambda m: " " * len(m[0]), s)
    for m in EXPIRY.finditer(clean):
        try:
            when = date.fromisoformat("-".join(reversed(m[1].split("."))) if "." in m[1] else m[1])
        except ValueError:
            continue
        if when < now.date():
            return m
    if m := CLOSE.search(clean):
        return m
    if block:
        for m in ROLE_CLOSED.finditer(clean):
            a, b = block.hit
            if re.fullmatch(
                r"[\s\W]*(?:(?:is|now|has been|role|position)\W*)*",
                clean[b : m.start()] if b <= m.start() else clean[m.end() : a],
                re.I,
            ):
                return m
    return None


def excluded_intent(doc):
    s = doc.s
    direct = OPEN_DIRECT.search(s)
    hiring = HIRE.search(s)
    vacancy = direct and (
        PITCH.search(s) or DETAIL.search(s) or re.search(r"\b(?:dm|в лс|в личку|to join our team)\b", s, re.I)
    )
    # A denial belongs to its clause. A different open position can follow or precede it.
    if (n := NEG.search(s)) and not (
        OPEN_DIRECT.search(s, n.end()) or HIRE.search(s, n.end()) or OPEN_DIRECT.search(s, 0, n.start())
    ):
        return "negated_hiring", n
    if not direct and (
        m := RU_SEEK.search(s)
        or (
            RESPONSES.search(s) and re.search(r"\bищу\b", s, re.I) and re.search(r"\bбуду (?:рад|благодар)\w*", s, re.I)
        )
    ):
        return "job_seeker", m
    if (m := QUOTE.search(s)) and not doc.repost and not (PITCH.search(s) and DETAIL.search(s)):
        return "quoted_opening", m
    if (m := SELL.search(s)) and not re.search(
        r"\b(?:our (?:staff|employees)|employee benefits|после трудоустройства)\b", s, re.I
    ):
        return "promotion", m
    if (
        (m := SEEK.search(s))
        and SEEKER_JOB.search(m[0])
        and not re.search(
            r"\b(?:we|are you|if you are|anyone|candidates?)\b", s[max(0, m.start() - 45) : m.start()], re.I
        )
    ):
        if not (
            PITCH.search(s)
            and re.search(r"\b(?:job title|role|position)\s*:", s, re.I)
            and not re.search(r"\b(?:my|i am|i['’]m)\b", s[: m.end()], re.I)
        ):
            return "job_seeker", m
    if (
        (m := SEEK.search(s))
        and not (vacancy and (direct.start() < m.start() or doc.repost))
        and not (
            PITCH.search(s)
            and re.search(r"\b(?:job title|role|position)\s*:", s, re.I)
            and not re.search(r"\b(?:my|i am|i['’]m)\b", s[: m.end()], re.I)
        )
    ):
        if not (
            hiring
            and re.search(
                r"(?:we(?:'re| are)?|currently) (?:hiring|seeking|looking for)|to join (?:our|the) team", s, re.I
            )
            and "resume" not in m[0].lower()
        ) and not (PITCH.search(s) and re.search(r"\b(?:are you|if you|job title|position\s*:|role\s*:)\b", s, re.I)):
            return "job_seeker", m
    for p, code in [(DEFUNCT, "past_hiring"), (STORY, "story_news"), (ADVICE, "advice"), (PROMO, "promotion")]:
        if (m := p.search(s)) and not (
            vacancy and (direct.start() < m.start() or doc.repost) and not DEFUNCT.search(s)
        ):
            return code, m
    return None, None


def evaluate(doc, b, blocks, preferences, now):
    s = doc.scope(b)
    evidence = {"title": [doc.span(b.hit)]}

    def mark(code, m):
        if m and m.end() > m.start():
            evidence.setdefault(code, []).append(doc.span(m.span()))

    methods, ids = channels(doc, b, mark)
    local = s[b.start : b.end]
    intro = doc.s[: blocks[0].hit[0]]
    opened = HIRE.search(s)
    if opened and opened[0].casefold() in ("нужен", "нужна", "требуется", "needed", "wanted", "ищу"):
        if min(abs(opened.start() - b.hit[1]), abs(opened.end() - b.hit[0])) > 75 and not OPEN_DIRECT.search(
            s[: b.hit[1]]
        ):
            opened = None
    inherited = (
        HIRE.search(intro)
        if len(blocks) > 1
        and (LIST_HEADER.search(intro) or not intro.strip() or not re.search(r"[.!?]\s+\w", intro.strip()))
        else None
    )
    if (
        not inherited
        and len(blocks) > 1
        and re.search(r"\b(?:remote|hybrid|onsite|офис\w*|гибрид\w*|удал\w*)\b", local, re.I)
    ):
        # Parallel title/location clauses can share evidence of an announcement.
        # Channel and geography remain local unless explicitly shared.
        inherited = re.search(r"\b(?:dm me|dm us|в лс|в личку|отклик\w*|apply here)\b", doc.s, re.I)
    expired = closure(s, now, b)
    invite = PITCH.search(s)
    strong = opened or inherited or invite or methods
    if not (expired or strong):
        return None
    if neg := NEG.search(s):
        if not OPEN_DIRECT.search(s, neg.end()) and not HIRE.search(s, neg.end()):
            return None
    lead = doc.s[max(b.start, doc.s.rfind("\n", 0, b.hit[0]) + 1) : b.hit[0]]
    if COLLEAGUE.search(lead) and "join" not in lead.lower():
        return None
    if not (expired or opened or inherited or invite) and not (
        re.search(r"\b(?:remote|hybrid|onsite|office|офис|тбилиси|удал\w*)\b", local, re.I)
        or DETAIL.search(local)
        or ids
        or "dm" in methods
    ):
        return None
    if (
        not expired
        and not (opened or invite or methods)
        and inherited
        and len(lead.split()) > 6
        and not HIRE.search(lead)
    ):
        return None
    mark("hiring", opened or inherited or invite)
    mark("closed", expired)
    for a, e in b.shared:
        evidence.setdefault("shared", []).append(doc.span((a, e)))
    lang = language(s, mark, doc.title)
    third = third_language(s)
    mark("required_language", third)
    mode, place, hard, review = geography(s, mark)
    company, excluded = employer(s, mark, preferences, now)
    kind = target_context(b, s, preferences)
    title = "Product Manager" if kind == "product" else b.title
    v = NormalizedVacancy(
        source="linkedin_posts",
        title=title,
        normalized_title=title.casefold(),
        description_text=s.strip(),
        detected_language=lang,
        fetched_at=now,
    )
    low = salary(s, v, mark)
    one_c = ONE_C.search(s, max(0, b.hit[0] - 6), b.hit[1] + 6)
    if one_c:
        mark("1c", one_c)
    core = (kind == "adjacent" or FINANCE.search(s)) and _has_explicit_analyst_duties(s.strip(), preferences)
    if kind == "other" or one_c or (kind == "adjacent" and not core):
        hard.insert(0, "non_target_role")
    if excluded:
        hard.append("excluded_company")
    if low:
        hard.append("salary_below_profile")
    if third:
        hard.append("third_language")
    if lang not in ("en", "ru", "unknown"):
        hard.append("foreign_description")
    if re.search(
        r"\b(?:train(?:ing)? (?:generative )?(?:AI|language models)|AI training|обучени\w+ (?:ИИ|модел\w+))\b", s, re.I
    ) and re.search(r"\b(?:evaluat\w+|annotat\w+|training (?:tasks|work|examples)|creat\w+ .{0,28}tasks)\b", s, re.I):
        hard.append("model_training")
    if not expired:
        if kind == "adjacent" and core:
            review.insert(0, "adjacent_role")
        if kind == "ambiguous":
            review.insert(0, "short_title")
        if (
            FINANCE.search(s)
            and VALUATION.search(s)
            and not core
            and not re.search(r"\b(?:gather|elicit|document|manage|analy[sz]e) (?:business )?requirements\b", s, re.I)
        ):
            mark("finance", FINANCE.search(s))
            mark("valuation", VALUATION.search(s))
            hard.append("investment_deals")
        if doc.truncated:
            mark("truncated", doc.truncated)
            review.insert(0, "truncated")
        if lang == "unknown":
            review.append("language_unclear")
        if not methods:
            review.append("missing_apply")
        if len(ids) > 1:
            review.append("several_links")
    reasons = (["closed_hiring"] if expired else []) + hard + review or ["target_open_accessible"]
    decision = "expired" if expired else "rejected" if hard else "requires_review" if review else "eligible"
    return dict(
        title=title,
        line=doc.raw.count("\n", 0, evidence["title"][0][0]) + 1,
        decision=decision,
        reason=reasons[0],
        additional=reasons[1:],
        evidence=evidence,
        language=lang,
        location=place,
        mode=mode,
        company=company,
        apply=methods,
        body="\n".join(" ".join(line.split()) for line in s.replace("\x00", " ").splitlines() if line.strip()),
        salary=v.model_dump(include={"salary_currency", "salary_period", "salary_min", "salary_max", "salary_gross"}),
        status="closed" if expired else "open",
        strong_keys=ids if len(ids) == 1 else [],
        target=kind,
    )


def summarize(row):
    if row["roles"]:
        best = min(row["roles"], key=lambda r: ORDER.index(r["decision"]))
        row.update(
            decision=best["decision"],
            reason=best["reason"],
            additional=sorted(set(x for r in row["roles"] for x in (r["reason"], *r["additional"])) - {best["reason"]}),
            evidence=best["evidence"],
        )
    return row


def decide(text, preferences, now=None):
    now = now or utc_now()
    doc = Document(text, preferences)
    blocks = doc.split()
    reason, m = excluded_intent(doc)
    rows = []
    if not reason:
        rows = [r for b in blocks if (r := evaluate(doc, b, blocks, preferences, now))]
    if rows:
        # An identical job link attached to different headings is not role evidence.
        counts = Counter(k for role in rows for k in role["strong_keys"])
        for role in rows:
            role["strong_keys"] = [k for k in role["strong_keys"] if counts[k] == 1]
        return summarize(dict(roles=rows))
    status = "rejected"
    if not reason:
        if closed := closure(doc.s, now):
            reason, m, status = "closed_hiring", closed, "expired"
        elif doc.truncated and (blocks or HIRE.search(doc.s) and DETAIL.search(doc.s)):
            reason, m, status = "truncated", doc.truncated, "requires_review"
        elif (
            not blocks
            and OPEN_DIRECT.search(doc.s)
            and PITCH.search(doc.s)
            and _has_explicit_analyst_duties(doc.s, preferences)
        ):
            reason, m, status = "unclear_title", OPEN_DIRECT.search(doc.s), "requires_review"
        elif h := HIRE.search(doc.s):
            reason, m = "no_target_opening", h
        else:
            reason, m = "no_opening", None
    evidence = {reason: [doc.span(m.span())]} if m else {"examined": [[0, len(text)]]}
    if blocks:
        evidence["mentions"] = [doc.span(b.hit) for b in blocks]
    return dict(roles=[], decision=status, reason=reason, additional=[], evidence=evidence)
