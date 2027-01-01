"""Bounded role, location and attribution vocabulary for Posts."""

import re

FLAGS = re.I
URL = re.compile(r'https?://[^\s<>"“”]+|(?<!\w)/jobs/view/\d+\b', FLAGS)
END = re.compile(
    (
        r"(?im)^[ \t]*(?:comments?|комментарии|signature|подпись|best regards|kind regards|с "
        r"уважением|reposted from|оригинал поста|--\s*$)(?:\s*[:,—-]|\s*$)"
    )
)
MODE = {
    "remote": r"\b(?:remote(?:ly)?|work from home|wfh|удал[её]н\w*|дистанционн\w*)\b",
    "hybrid": r"\b(?:hybrid|гибрид\w*)\b",
    "onsite": r"\b(?:on[- ]?site|office.based|in (?:the )?office|в офисе|офис\w*)\b",
}
# Controlled vocabulary prevents unbounded snippets, contact details or signatures as places.
PLACES = {
    "Tbilisi": r"tbilisi|тбилиси",
    "Georgia": r"georgia|грузи[ияю]",
    "Warsaw": r"warsaw|warszawa|варшав[аеуы]",
    "EMEA": r"emea",
    "Worldwide": r"worldwide|anywhere|any country|globally|по всему миру|из любой страны",
    "EU": r"eu|eea|евросоюз\w*",
    "Europe": r"europe|европ[аеы]",
    "CIS": r"cis|снг",
    "United States": r"usa|united states|сша|(?-i:US)",
    "United Kingdom": r"uk|united kingdom|великобритани[ия]",
    "India": r"india|инди[яи]",
    "Canada": r"canada|канад[аеы]",
    "Poland": r"poland|польш[аеы]",
    "Germany": r"germany|германи[яи]",
    "Russia": r"russia|росси[яи]|рф",
    "Belarus": r"belarus|беларусь|рб",
    "Moscow": r"moscow|москв[аеы]",
    "London": r"london|лондон\w*",
    "Berlin": r"berlin|берлин\w*",
    "Dubai": r"dubai|дуба[йе]",
    "Bengaluru": r"bengaluru|bangalore",
    "Hyderabad": r"hyderabad",
    "Mumbai": r"mumbai",
    "Pune": r"pune",
    "Delhi": r"delhi",
    "Toronto": r"toronto",
    "New York": r"new york",
    "Singapore": r"singapore",
    "Australia": r"australia",
    "Ukraine": r"ukraine|украин[аеы]",
    "Spain": r"spain|испани[ия]",
    "Portugal": r"portugal|португали[ия]",
    "France": r"france|франци[ия]",
    "Netherlands": r"netherlands",
    "UAE": r"uae|оаэ",
    "Pakistan": r"pakistan",
    "LATAM": r"latam",
    "APAC": r"apac",
}
PLACES = {
    k: re.compile(r"\b(?:" + v + r")\b(?!\s+(?:business )?(?:hours|time ?zones?|clients?))", FLAGS)
    for k, v in PLACES.items()
}
COMPANY = re.compile(
    r"(?i:\b(?:company|employer|компания|работодатель)\s*[:=]\s*|\bat\s+)"
    r"([A-ZА-ЯЁ][\w&.-]*(?:[ \t]+(?:[A-ZА-ЯЁ][\w&.-]*|[&])){0,4})"
    r"(?=$|[\n\s|,;:()–—])"
)
LEVEL = r"(?:(?:senior|sr\.?|junior|jr\.?|middle|lead|principal|ведущ\w+|старш\w+|младш\w+)\s+)?"
SHORT = {"BA": "Business Analyst", "SA": "Systems Analyst", "BSA": "Business Systems Analyst"}
OTHER = [
    "Software Engineer",
    "Software Developer",
    "Data Analyst",
    "Data Scientist",
    "Project Manager",
    "Data Engineer",
    "QA Engineer",
    "Backend Developer",
    "Frontend Developer",
    "Sales Manager",
    "Marketing Manager",
    "Account Executive",
    "Разработчик",
    "Инженер",
    "Менеджер по продажам",
]
