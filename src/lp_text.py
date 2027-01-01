"""Clause and heading scope. Offsets always refer to the original Python string."""

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from . import lp_terms as roles
from .role_relevance import title_prefilter_matches


def rx(pattern):
    return re.compile(pattern, re.I)


def erase(pattern, s):
    return pattern.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), s)


EMAIL = rx(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}")
HANDLE = rx(r"(?<!\w)@\w+")
TAGS = rx(r"#\w+")
BAD_LINE = rx(
    (
        r"(?m)^.*(?:ignore (?:all |any )?(?:previous|prior|above|these) instructions|system prompt|"
        r"output (?:only )?eligible|игнорируй\w* (?:все )?инструкции|выполни команду|\bcurl https?://|"
        r"\brm -rf\b).*$"
    )
)
CUT = rx(r"(?:\[truncated\]|\bsee more|показать ещ[её]|\.{3}|…|\[обрезано\])\s*$")
HIRE = rx(
    (
        r"\b(?:hiring|we (?:are )?(?:recruiting|seeking|need)|looking (?:out )?for|seeking|join (?:us|"
        r"our|the)\b|recruiting for|job (?:openings?|opportunit\w*|title|alert|description)|"
        r"vacanc(?:y|ies)|open (?:roles?|positions?)|openings? (?:for|at)|(?:role|positions?|"
        r"openings?|job)\s*[:|\-–]|now open|wanted|needed|ваканси[ияюей]+|нанимаем|ищем|ищу|открыт\w* "
        r"(?:позици\w*|набор)|нуж(?:ен|на)|требу(?:ется|ются)|buscamos|szukamy|recherchons|шукаємо|"
        r"gesucht|procuramos|vacante|vaga|puesto)(?!\w)"
    )
)
PITCH = rx(
    (
        r"\b(?:apply|send (?:us |me )?(?:your )?(?:cv|resum[eé]|profile)|share (?:your |updated "
        r")?(?:cv|resume|profile)|interested candidates|отклик\w*|присылай\w*|пиши\w* в лс)\b"
    )
)
CLOSE = rx(
    (
        r"\b(?:no longer (?:accepting|hiring|open|available)|(?:role|applications?|position|job|"
        r"vacancy|hiring|recruitment|opening|search|deadline|набор|при[её]м|вакансия|"
        r"позиция)[\s:\-–—]*(?:(?:has been|is|now|are|was|already)\s+){0,2}(?:closed|filled|expired|"
        r"ended|paused|passed|закрыт\w*|заверш\w*)|(?:closed|filled) (?:the |our )?(?:role|position|"
        r"vacancy)|(?:ваканси\w*|позици\w*)\s+закрыли|больше не (?:ищем|принимаем)|закрыт[аы]?|"
        r"закрыли вакансию)\b"
    )
)
SEEK = rx(
    (
        r"\b(?:open\s*to\s*work|open to (?:new |work |relevant )?(?:opportunities|roles|positions|"
        r"work)|(?:looking for|seeking|exploring|searching for|interested in) (?:my |a |an |the |new |"
        r"next )*.{0,42}?\b(?:jobs?|roles?|positions?|opportunit\w*|work|referrals?)\b(?! (?:for|to "
        r"join|in our))|my (?:resume|cv)|i(?: am|'m|’m) (?:an? |currently |a seasoned |a senior |"
        r"actively looking|available)|help me find|my job search|ищу (?:работу|вакансию|позицию)|"
        r"рассмотрю предложения|открыт[а]? к (?:работе|предложениям)|мо[её] резюме)\b"
    )
)
STORY = rx(
    (
        r"\b(?:we (?:were hiring|hired|used to hire)|(?:last (?:year|month|week)|years? ago).{0,"
        r"26}hiring|when (?:i|we) (?:was|were)|i (?:was|got) (?:hired|rejected|offered)|hiring "
        r"(?:story|mistakes?|trends?|process|managers?)|i (?:read|saw|keep seeing)|job market|"
        r"layoffs?|hiring freeze|fake job|scam|my journey|мы (?:искали|наняли)|год назад|история "
        r"найма)\b"
    )
)
NEG = rx(
    (
        r"\b(?:not|aren['’]t|isn['’]t|never|no|не)\s+(?:currently |actually |now |сейчас )?(?:hiring|"
        r"seeking|looking for|recruiting|a vacancy|a job opening|вакансия|ищем|набираем|нанимаем)\b"
    )
)
PROMO = rx(
    (
        r"\b(?:enro[l]+|webinar|bootcamp|our courses?|join (?:my|our) (?:class|workshop|training)|"
        r"training (?:course|program)|online course|sign up|register now|placement assistance|career "
        r"coaching|resume services|free (?:course|training)|вебинар\w*|курс(?:ы|а|ов|е)?|запишись|"
        r"реклама)\b"
    )
)
ADVICE = rx(
    (
        r"\b(?:how to (?:become|land|ace|prepare|get|hire|find)|interview (?:tips|questions)|career "
        r"advice|tips for|advice (?:for|on)|resume tips|как стать|как пройти|совет[ыов]*)\b"
    )
)
OPEN_DIRECT = rx(
    (
        r"(?:\b(?:we(?:['’]re| are)?|i(?:['’]m| am)?) (?:currently |actively |urgently )?(?:hiring|"
        r"looking for|seeking)|\b(?:ищем|нанимаем|требуется)|to join (?:our|the) team|\bвакансия\b|"
        r"\bjob (?:opening|title))"
    )
)
REPOST = rx(r"\b(?:repost(?:ing|ed)?|reshar\w+|sharing (?:a|this|for)|репост|делюсь вакансией)\b")
QUOTE = rx(r'(?:^|\s)[«“">]\s*(?:we\b|hiring\b|looking for|ищем|вакансия)')
COLLEAGUE = rx(
    (
        r"(?:\b(?:with|alongside|report(?:s|ing)? to|experience (?:as|in)|supported by|as|work with|"
        r"background in|partner with|collaborate with|я|вместе с|опыт работы|с командой|"
        r"взаимодействие с)\s+(?:(?:our|a|an|the|other|their|experienced|senior|your|a former)\s+){0,"
        r"3}|\b(?:degree|bachelor|diploma)\W{0,5})$"
    )
)
COMMON = rx(
    (
        r"\b(?:(?:for )?(?:all|both) (?:of (?:the |these )?)?(?:roles|positions|openings|vacancies|"
        r"jobs)|for (?:both|all)\b|для (?:всех|обеих|обоих)|все вакансии|обе позиции)\b"
    )
)
LIST_HEADER = rx(r"\b(?:roles|positions|vacancies|openings|вакансии|позиции)\b")
INLINE_END = rx(r"(?:\b(?:interested|apply|send|присылайте|отклик)|\bdm (?:me|us)\b)")
FIELD = rx(r"(?m)^[^\w\n]*(?:job (?:role|title)|role|position|должность|позиция)\s*[:–-]")
JOB_DIGEST = rx(r"\b(?:job openings?|job alerts?|sharing|apply directly|репост|подборка вакансий)\b")
FRESH = rx(
    r"\b(?:now|today|currently|сейчас|сегодня|теперь)\b[^.!?\n]{0,30}\b(?:hiring|looking for|seeking|ищем|нанимаем)\b"
)
LEVEL = roles.LEVEL.replace("senior|", "intern(?:ship)?|senior|")
EXTRA = {
    "Product Analyst": r"product (?:data )?analysts?",
    "Technical Business Analyst": r"business[ /-]+technical analyst",
    "Business Systems Analyst": r"business\s*(?:[/&]|and)\s*systems? analyst|бизнес[- ]системного аналитика",
    "Business Analyst": r"business[ -]?analysts?|бизнес[- ]?аналитик[ау]?",
    "Systems Analyst": r"systems? analysts?|системн(?:ый|ого|ому) аналитик[ау]?",
    "Requirements Analyst": r"аналитик[ау]? (?:по )?требовани[йям]+",
    "Integration Analyst": r"аналитик[ау]? интеграций|интеграционн\w+ аналитик[ау]?",
    "Product Manager": r"product managers?|продуктов\w+ менеджер[ау]?|менеджер[ау]? продукта",
    "Jira/Confluence Administrator": r"jira\s*[/&]\s*confluence admin(?:istrator)?",
    "Atlassian Administrator": r"atlassian admin(?:istrator)?",
    "Jira Administrator": r"jira admin(?:istrator)?",
    "Confluence Administrator": r"confluence admin(?:istrator)?",
    "Atlassian Consultant": r"(?:консультант[ау]? atlassian|atlassian consultant)",
    "BA": r"(?-i:BA|БА)",
    "BSA": r"(?-i:BSA|БСА)",
    "SA": r"(?-i:SA|СА)",
    "PM": r"(?-i:PM)",
}
OTHER = set(
    roles.OTHER
    + [
        "Product Data Analyst",
        "Business Data Analyst",
        "Business Intelligence Analyst",
        "Financial Analyst",
        "Marketing Analyst",
        "Solution Architect",
        "Product Owner",
        "Program Manager",
        "Scrum Master",
        "Developer",
        "Security Analyst",
        "QA Analyst",
        "Risk Analyst",
        "Operations Analyst",
        "Data Analytics",
        "Project Coordinator",
        "Business Development Manager",
    ]
)


@lru_cache(maxsize=8)
def matcher(keywords, queries):
    terms = {s.title() for s in keywords if " " in s}
    terms.update(queries)
    terms.update(OTHER)
    terms.add("IT Business Analyst")
    patterns = [(s, re.escape(s).replace(r"\ ", r"[ -]")) for s in sorted(terms, key=lambda x: (-len(x), x))]
    patterns = (
        list(EXTRA.items())
        + patterns
        + [("Analyst", r"analysts?|аналитик[ау]?"), ("Consultant", r"consultant|specialist")]
    )
    TITLE = rx(
        r"(?<!\w)(?P<level>"
        + LEVEL
        + r")(?:"
        + "|".join(f"(?P<t{i}>{p})" for i, (_, p) in enumerate(patterns))
        + r")(?!\w)"
    )
    return TITLE, patterns


ALIASES = {
    "System Analyst": "Systems Analyst",
    "Business System Analyst": "Business Systems Analyst",
    "IT Business Analyst": "Business Analyst",
    "Бизнес-аналитик": "Business Analyst",
    "Системный аналитик": "Systems Analyst",
    **roles.SHORT,
}


def family(s):
    s = re.sub(
        r"^(?:senior|lead|sr\.?|junior|jr\.?|middle|intern(?:ship)?|principal|старш\w*|ведущ\w*|младш\w*)\s+",
        "",
        s,
        flags=re.I,
    )
    return ALIASES.get(s, s)


@dataclass
class Block:
    title: str
    name: str
    hit: tuple
    start: int
    end: int
    shared: list = field(default_factory=list)


class Document:
    def __init__(self, raw, preferences):
        self.title, self.patterns = matcher(
            tuple(preferences.role_relevance.relevant_title_keywords), tuple(preferences.all_queries)
        )
        TITLE = self.title
        chars = []
        self.index = []
        for i, c in enumerate(raw):
            v = unicodedata.normalize("NFKC", c).replace("\u200b", "").replace("\r", "\n")
            chars.extend(v)
            self.index.extend([i] * len(v))
        self.raw = raw
        full = "".join(chars)
        end = next(
            (m for m in roles.END.finditer(full) if not re.search(r"reposted from|оригинал поста", m[0], re.I)), None
        )
        self.text = erase(BAD_LINE, full[: end.start()] if end else full)
        self.s = erase(TAGS, erase(HANDLE, erase(EMAIL, erase(roles.URL, self.text))))
        # A digest's disclaimer describes the author, not the status of the listed jobs.
        if JOB_DIGEST.search(self.s) and len(roles.URL.findall(self.text)) >= 2 and len(PITCH.findall(self.s)) >= 2:
            disclaimer = rx(
                (
                    r"\b(?:(?:i am|i['’]m|we are|we['’]re) )?not hiring\b(?=[^\n]{0,65}\b(?:only|shar\w*|"
                    r"information|directly|i|we)\b)"
                )
            )
            note = disclaimer.search(self.s)
            if note and len(roles.URL.findall(self.text[: note.start()])) >= 2:
                # A trailing note about who shares the jobs is not another listing.
                self.s = self.s[: note.start()]
                self.text = self.text[: note.start()]
            else:
                self.s = erase(disclaimer, self.s)
            first = roles.URL.search(self.text)
            if first:
                start = self.s.rfind("\n", 0, first.start()) + 1
                if PITCH.search(self.s[start : first.start()]):
                    start = self.s.rfind("\n", 0, max(0, start - 1)) + 1
                if len(list(TITLE.finditer(self.s[:start]))) > 1 and TITLE.search(self.s[start : first.start()]):
                    self.s = erase(TITLE, self.s[:start]) + self.s[start:]
        current = FRESH.search(self.s)
        if current and re.search(
            r"\b(?:was hiring|were hiring|used to hire|год назад|искали)\b", self.s[: current.start()], re.I
        ):
            self.s = " " * current.start() + self.s[current.start() :]
            self.text = " " * current.start() + self.text[current.start() :]
        # Use the itemized openings when a digest repeats them in its introductory index.
        fields = list(FIELD.finditer(self.s))
        if len(fields) >= 2 and len(roles.URL.findall(self.text)) >= 2:
            self.s = erase(TITLE, self.s[: fields[0].start()]) + self.s[fields[0].start() :]
        self.truncated = CUT.search(self.text)
        self.repost = REPOST.search(self.s) or re.search(r"оригинал поста", self.s, re.I)

    def span(self, pair):
        a, b = pair
        return [self.index[a], self.index[b - 1] + 1]

    def scope(self, b, raw=False):
        s = self.text if raw else self.s
        spans = [(b.start, b.end), *b.shared]
        return "".join(s[i] if any(a <= i < e for a, e in spans) or s[i] == "\n" else "\x00" for i in range(len(s)))

    def mentions(self):
        hits = []
        for m in self.title.finditer(self.s):
            name = self.patterns[int(m.lastgroup[1:])][0]
            left = self.s[self.s.rfind("\n", 0, m.start()) + 1 : m.start()]
            right = self.s[m.end() :].split("\n", 1)[0]
            if re.search(
                (
                    r"\b(?:lead and|train|coach|guide|mentor|manage|assist|supervise|support|mentoring|coaching|"
                    r"guiding|наставничество|обучать)\s+(?:(?:our|the|other|a|an|a team of) )?$"
                ),
                left,
                re.I,
            ):
                continue
            if COLLEAGUE.search(left) and not re.search(r"join (?:us|the team) as (?:an? )?$", left, re.I):
                continue
            if re.search(
                r"\b(?:experience|background|worked|опыт)\b.{0,110}\b(?:as|with|как|в роли)\b[^.;]{0,100}$", left, re.I
            ):
                continue
            if name == "PM" and re.search(r"\d\s*$", left):
                continue
            if name in ("BA", "BSA", "SA") and re.match(
                r"\s*(?:degree|/\s*(?:bs|ma)|in [a-z]+ studies|skills|experience|certification)\b", right, re.I
            ):
                continue
            if re.match(
                r"\s*(?:skills|certification|course|background|experience|colleagues|interview questions)\b",
                right,
                re.I,
            ):
                continue
            if re.search(
                (
                    r"\b(?:years? (?:as|of)|experience (?:with|as)|skills? (?:of|in)|working with|supported by|"
                    r"interact with|partnering with)\b.{0,35}$"
                ),
                left,
                re.I,
            ):
                continue
            if hits:
                prev, prevname, _ = hits[-1]
                between = self.s[prev.end() : m.start()]
                if (
                    name in ("Consultant", "Developer", "Data Analytics")
                    and len(left.split()) > 3
                    and not FIELD.search(left)
                    and not re.search(r"(?:hiring|looking for|seek|need|ищем)\W+(?:an? )?$", left, re.I)
                ):
                    continue
                if (
                    name in ("BA", "BSA", "SA")
                    and family(name) == family(prevname)
                    and len(left.split()) > 3
                    and not FIELD.search(left)
                    and not HIRE.search(left)
                ):
                    continue
                if family(name) == family(prevname) and (
                    re.fullmatch(r"[\s(/|&–—,\-]*", between)
                    or not re.search(
                        r"\b(?:remote|onsite|hybrid|office|гибрид|офис|удал\w*|location|tbilisi|closed|warsaw|\d+\.)\b",
                        between,
                        re.I,
                    )
                    and not HIRE.search(left)
                    and not m["level"]
                    and not roles.URL.search(self.text[prev.end() : m.start()])
                ):
                    continue
                if re.search(
                    r"\b(?:work(?:ing)?|collaborat\w*|partner\w*|coordinate|liaise) with\b.{0,80}$", left, re.I
                ):
                    continue
                if (
                    name in ("Analyst", "Consultant", "Developer")
                    and re.search(r"\w", left)
                    and not HIRE.search(left)
                    and not re.match(r"\s*[,|\-:–—]", right)
                ):
                    continue
            if name in ("Analyst", "Consultant") and not (
                HIRE.search(left)
                or re.match(r"^[\W\d]*(?:(?:senior|lead|sr\.?|junior|staff|it|business|[\w-]+)\s+){0,3}$", left, re.I)
                and (not hits or re.match(r"\s*[:|—–-]", right))
            ):
                continue
            title = (m["level"].strip().title() + " " + ALIASES.get(name, name)).strip()
            if (
                hits
                and {hits[-1][1], name} == {"Product Manager", "Business Analyst"}
                and re.fullmatch(r"[ \t]*/[ \t]*", self.s[hits[-1][0].end() : m.start()])
            ):
                prev = hits[-1]
                hits[-1] = (prev[0], "Business Analyst", prev[2] + " / " + title)
                continue
            hits.append((m, name, title))
        # A summary, role field and candidate description can all name the same vacancy.
        # Split repeated headings when both have independent local conditions or links.
        kept = []
        for i, (m, n, t) in enumerate(hits):
            previous = next((h for h in reversed(kept) if family(h[1]) == family(n)), None)
            if previous:
                a = previous[0]
                before = self.text[a.end() : m.start()]
                if (
                    FIELD.search(self.s[self.s.rfind("\n", 0, m.start()) + 1 : m.start()])
                    and not roles.URL.search(before)
                    and not re.search(r"closed|filled|закрыт\w*", before, re.I)
                ):
                    continue
                after = self.text[m.end() : hits[i + 1][0].start() if i + 1 < len(hits) else len(self.s)]
                anchor = rx(
                    (
                        r"\b(?:remote|onsite|on-site|office|hybrid|closed|filled|tbilisi|location|job id|офис|гибрид|"
                        r"удал\w*|закрыт\w*)\b|/jobs/view/"
                    )
                )
                next_line = after.split("\n", 1)[0]
                is_heading = not re.search(
                    r"\w", self.s[self.s.rfind("\n", 0, m.start()) + 1 : m.start()]
                ) or HIRE.search(self.s[self.s.rfind("\n", 0, m.start()) + 1 : m.start()])
                if not (
                    (
                        anchor.search(before)
                        and (
                            anchor.search(next_line)
                            or (is_heading and anchor.search(after) and not OPEN_DIRECT.search(before))
                        )
                    )
                    or (roles.URL.search(before) and roles.URL.search(after))
                    or (
                        a["level"]
                        and m["level"]
                        and a["level"].lower().replace("sr.", "senior") != m["level"].lower().replace("sr.", "senior")
                    )
                ):
                    continue
            kept.append((m, n, t))
        return kept

    def split(self):
        hits = self.mentions()
        if not hits:
            return []
        s = self.s
        if len(hits) == 1:
            m, n, t = hits[0]
            return [Block(t, n, m.span(), 0, len(s))]
        limits = [s.rfind("\n", 0, hits[0][0].start()) + 1]
        for (left, _, _), (right, _, _) in zip(hits, hits[1:]):
            sep = list(re.finditer(r"[;\n]|[|,•]|\s+(?:and|и|&)\s+|[.!?]\s+", s[left.end() : right.start()], re.I))
            limits.append(left.end() + sep[-1].end() if sep else right.start())
        limits.append(len(s))
        blocks = [Block(t, n, m.span(), limits[i], limits[i + 1]) for i, (m, n, t) in enumerate(hits)]
        prefix = s[: limits[0]]
        listed = bool(HIRE.search(prefix) and LIST_HEADER.search(prefix))
        shared = []
        for line in re.finditer(r"[^\n]+", self.text):
            a, e = line.span()
            value = s[a:e]
            if any(a <= b.hit[0] < e for b in blocks):
                directive = COMMON.search(value)
                if directive and all(b.hit[1] <= a + directive.start() for b in blocks):
                    shared.append((a + directive.start(), e))
                continue
            if COMMON.search(value) or (
                listed
                and (
                    (
                        e <= limits[0]
                        and not re.search(r"globally|worldwide|remote|hybrid|onsite", value, re.I)
                        and not roles.URL.search(line[0])
                    )
                    or (
                        a >= blocks[-1].hit[1]
                        and INLINE_END.search(value)
                        and not re.search(r"remote|onsite|hybrid|office|location", value, re.I)
                    )
                )
            ):
                shared.append((a, e))
        for b in blocks:
            b.shared = shared.copy()
            # A structured jobs board contains many unrecognised titles. A row ends at its newline.
            if len(re.findall(r"(?im)^.*\b(?:remote|hybrid|onsite)\b.*$", s)) >= 4:
                end = s.find("\n", b.hit[1])
                if end > 0 and re.search(r"remote|hybrid|onsite", s[b.start : end], re.I):
                    b.end = min(b.end, end)
        return blocks


def target_context(b, s, preferences):
    if b.name in OTHER or title_prefilter_matches(
        s[b.hit[0] : b.hit[1]], preferences.role_relevance.irrelevant_title_keywords
    ):
        return "other"
    if b.name in ("Analyst", "Consultant"):
        return "adjacent"
    if b.name == "PM":
        if re.search(r"\b(?:product (?:strategy|management|roadmap|discovery)|продукт\w*|product manager)\b", s, re.I):
            return "product"
        if re.search(r"\b(?:project|program|проект\w*)\b", s, re.I):
            return "other"
        return "ambiguous"
    if b.name in ("SA", "BA", "BSA"):
        if re.search(r"solutions? architect|sales associate|south africa|bachelor of arts", s, re.I):
            return "ambiguous"
        if not re.search(
            (
                r"analys\w*|аналит\w*|bpmn|jira|requirements?|user stories|требовани\w*|system\w*|business|"
                r"integration\w*|api\b|\bIT\b"
            ),
            s,
            re.I,
        ):
            if b.name == "SA" or not (
                HIRE.search(s) or re.search(r"\b(?:remote|onsite|офис|гибрид|удал\w*)\b", s, re.I)
            ):
                return "ambiguous"
    return "target"
