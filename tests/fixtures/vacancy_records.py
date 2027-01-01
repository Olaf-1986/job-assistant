from __future__ import annotations


def record(title: str, description: str, **overrides):
    slug = title.lower().replace(" ", "-")
    area = overrides.pop("area", "Remote")
    skills = overrides.pop("key_skills", ["Operations"])
    salary_from = overrides.pop("salary_from", 70000)
    salary_to = overrides.pop("salary_to", 90000)
    employer = overrides.pop("employer", "Acme")
    description = " ".join([description] * 8)
    schedule = {"id": "remote", "name": "Remote"} if area == "Remote" else {"id": "flexible", "name": "Flexible"}
    data = {
        "__source": "headhunter",
        "id": slug,
        "name": title,
        "employer": {"name": employer},
        "schedule": schedule,
        "employment": {"id": "full", "name": "Full-time"},
        "experience": {"id": "between1And3", "name": "Mid-level"},
        "snippet": {"requirement": description, "responsibility": ""},
        "area": {"name": area},
        "key_skills": skills,
        "salary": {"from": salary_from, "to": salary_to, "currency": "USD"},
        "published_at": "2026-01-15T00:00:00Z",
        "alternate_url": f"https://hh.ru/vacancy/{slug}",
    }
    data.update(overrides)
    return data


STRONG_JIRA_ADMIN = record(
    "Jira Confluence Administrator",
    "<p>Own Jira administration, workflows, schemes, permissions, custom fields and Confluence spaces.</p>",
)
BUSINESS_ANALYST = record(
    "Business Analyst",
    "<p>Requirements gathering, user stories, acceptance criteria, BPMN and stakeholder management.</p>",
)
PURE_DEVELOPER = record("Software Engineer", "<p>Build backend services in Python.</p>")
ONSITE_OUTSIDE_TBILISI = record(
    "Business Analyst", "<p>Onsite in Berlin office. Requirements analysis.</p>", area="Berlin, Germany"
)
HYBRID_TBILISI = record(
    "Systems Analyst",
    "<p>Hybrid in Tbilisi, Georgia. Systems analysis and integrations.</p>",
    area="Tbilisi, Georgia",
)
RUSSIAN_ROLE = record("Системный аналитик", "<p>Тбилиси удаленно. Анализ требований и документация.</p>")
GEORGIAN_AUTH = record(
    "Business Systems Analyst", "<p>Remote role. Work authorization in Georgia is required. Requirements analysis.</p>"
)
FOREIGN_CITIZENSHIP = record("Business Analyst", "<p>Remote role. Must be a citizen of Germany.</p>")
JUNIOR_ROLE = record("Junior Business Analyst", "<p>Requirements gathering and user stories.</p>")
INTERNSHIP = record("Business Analyst Intern", "<p>Internship with requirements documentation.</p>")
CRYPTO_ROLE = record("Integration Analyst", "<p>Crypto payments integrations, REST, OpenAPI, JSON.</p>")
JIRA_USER = record("Business Analyst", "<p>Use Jira and Confluence for user stories.</p>")
MALFORMED = {"__source": "headhunter", "id": "missing-title", "description": "<p>No title</p>"}
