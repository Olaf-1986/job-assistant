"""Persistent application evidence, reapplied after vacancy deduplication."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import Preferences
from .deduplicate import vacancies_match, vacancy_identity_keys
from .models import NormalizedVacancy
from .paths import output_paths
from .raw_store import StoreError
from .utils import read_json_strict, slugify_text

APPLIED_REASON = "already applied: confirmed application"


class ApplicationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    company: str | None = None
    received_at: datetime | None = None
    status: Literal["applied", "rejected", "interview"] = "applied"
    evidence_source: Literal["email", "user"] = "email"
    identity: NormalizedVacancy | None = None
    match_method: Literal["job_link", "title_company", "unresolved", "ambiguous_links"] = "unresolved"


class ApplicationHistory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    # Keys are account-scoped message hashes, never raw email bodies or credentials.
    evidence: dict[str, ApplicationEvidence] = Field(default_factory=dict)
    processed_uids: dict[str, list[str]] = Field(default_factory=dict)


def load_application_history(preferences: Preferences) -> ApplicationHistory:
    path = output_paths(preferences)["application_history"]
    try:
        data = read_json_strict(path)
    except FileNotFoundError:
        if not path.is_symlink():
            return ApplicationHistory()
        raise StoreError("Unreadable application history; restore it before rebuilding.") from None
    except (OSError, ValueError):
        raise StoreError("Unreadable application history; restore it before rebuilding.") from None
    if not isinstance(data, dict) or not {"schema_version", "evidence", "processed_uids"} <= data.keys():
        raise StoreError("Incomplete application history; restore it before rebuilding.")
    try:
        return ApplicationHistory.model_validate(data)
    except ValidationError:
        raise StoreError("Invalid application history; restore it before rebuilding.") from None


def resolve_application_history(history: ApplicationHistory, vacancies: list[NormalizedVacancy]) -> None:
    """Bind a linkless email only to one exact company/title identity; never rebind it."""
    for entry in history.evidence.values():
        if entry.identity is not None or entry.match_method != "unresolved":
            continue
        title, company = entry.title, entry.company
        if not company:
            # Some receipts use "Role — Company" instead of "Role at Company".
            # Only a complete, unique pair in the authoritative set may bind it.
            parts = re.split(r"\s+[-–—|]\s+", title)
            if len(parts) != 2:
                continue
            title, company = parts
        if not slugify_text(title) or not slugify_text(company):
            continue
        matches = [
            vacancy
            for vacancy in vacancies
            if slugify_text(vacancy.title) == slugify_text(title)
            and slugify_text(vacancy.company) == slugify_text(company)
        ]
        if len(matches) == 1:
            vacancy = matches[0]
            entry.title, entry.company = title, company
            fields = {
                "source",
                "source_id",
                "source_ids",
                "source_url",
                "source_urls",
                "apply_url",
                "application_url",
                "title",
                "normalized_title",
                "company",
                "description_text",
                "location_restrictions",
                "fetched_at",
            }
            entry.identity = NormalizedVacancy.model_validate(vacancy.model_dump(include=fields))
            entry.match_method = "title_company"


def apply_application_history(
    vacancies: list[NormalizedVacancy],
    preferences: Preferences,
    *,
    history: ApplicationHistory | None = None,
    resolve_unmatched: bool = False,
) -> None:
    history = load_application_history(preferences) if history is None else history
    if resolve_unmatched:
        resolve_application_history(history, vacancies)
    identities = [entry.identity for entry in history.evidence.values() if entry.identity is not None]
    keys = {key for identity in identities for key in vacancy_identity_keys(identity)}
    by_company_title: dict[tuple[str, str], list[NormalizedVacancy]] = {}
    for identity in identities:
        pair = (slugify_text(identity.company), slugify_text(identity.title))
        by_company_title.setdefault(pair, []).append(identity)
    for vacancy in vacancies:
        pair = (slugify_text(vacancy.company), slugify_text(vacancy.title))
        if keys.intersection(vacancy_identity_keys(vacancy)) or any(
            vacancies_match(vacancy, identity) for identity in by_company_title.get(pair, [])
        ):
            vacancy.blocker = True
            vacancy.blocker_reasons = sorted(set([*vacancy.blocker_reasons, APPLIED_REASON]))


def application_history_markdown(history: ApplicationHistory) -> str:
    lines = ["# Application history", "", "Confirmed applications stay excluded from fresh shortlists.", ""]
    for entry in sorted(history.evidence.values(), key=lambda item: str(item.received_at or ""), reverse=True):
        title = " ".join(entry.title.split())
        company = " ".join((entry.company or "Unknown company").split())
        lines.extend(
            [
                f"## {title} — {company}",
                f"- Status: {entry.status}",
                f"- Evidence: {entry.evidence_source}",
                f"- Date: {entry.received_at.isoformat() if entry.received_at else 'unknown'}",
                f"- Match: {entry.match_method if entry.identity else 'unresolved; not excluded yet'}",
            ]
        )
        if entry.identity:
            url = entry.identity.apply_url or entry.identity.source_url
            if url:
                lines.append(f"- Vacancy URL: {url}")
        lines.append("")
    return "\n".join(lines)
