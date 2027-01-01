from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class SalaryVariant(BaseModel):
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    salary_gross: bool | None = None
    hiring_country: str | None = None
    source: str
    source_id: str | None = None


class GeographyVersion(BaseModel):
    source: str
    source_id: str | None
    url: str | None
    posting_date: datetime | None
    description_completeness: str
    eligibility: Literal["explicit_allowed_location", "explicit_global", "explicit_restricted"]
    location_restrictions: list[str]
    description_text: str | None
    requirements_text: str | None


class NormalizedVacancy(BaseModel):
    source: str
    source_id: str | None = None
    source_url: str | None = None
    apply_url: str | None = None
    source_queries: list[str] = Field(default_factory=list)
    source_company_identifier: str | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    source_ids: dict[str, list[str]] = Field(default_factory=dict)
    title: str
    normalized_title: str
    company: str | None = None
    company_slug: str | None = None
    description_html: str | None = None
    description_text: str | None = None
    requirements_text: str | None = None
    excerpt: str | None = None
    employment_type: str | None = None
    seniority: str | None = None
    categories: list[str] = Field(default_factory=list)
    location_restrictions: list[str] = Field(default_factory=list)
    timezone_restrictions: list[str] = Field(default_factory=list)
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    # None preserves legacy records and means net by the user's explicit policy.
    salary_gross: bool | None = None
    hiring_country: str | None = None
    salary_variants: list[SalaryVariant] = Field(default_factory=list)
    publication_date: datetime | None = None
    expiry_date: datetime | None = None
    application_url: str | None = None
    description_completeness: str = "complete"
    imported_manually: bool = False
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    fetched_at: datetime
    detected_language: str | None = None
    work_mode: str | None = None
    detected_city: str | None = None
    blocker: bool = False
    blocker_reasons: list[str] = Field(default_factory=list)
    previously_exported: bool = False
    role_relevance_breakdown: list[str] = Field(default_factory=list)
    requires_manual_role_review: bool = False
    score: int = 0
    score_breakdown: list[str] = Field(default_factory=list)
    matched_signals: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    raw_application_urls: list[str] = Field(default_factory=list)
    international_remote_eligibility: str | None = None
    international_remote_evidence: list[str] = Field(default_factory=list)
    requires_manual_location_review: bool = False
    geography_conflict_versions: list[GeographyVersion] = Field(default_factory=list)


class StageResult(BaseModel):
    stage: str
    metrics: dict[str, int | str] | None = None
    status: Literal["success", "skipped", "error"]
    reason: str | None = None


class BatchStats(BaseModel):
    complete: bool = True
    requests_made: int = 0
    raw_records_received: int = 0
    duplicates_merged: int = 0
    errors: list[str] = Field(default_factory=list)
    role_relevant_count: int = 0
    shortlist_count: int = 0
    card_prefilter_count: int = 0
    opened_vacancy_count: int = 0
    manual_review_count: int = 0
    stages: list[StageResult] = Field(default_factory=list)


class FetchOutcome(str, Enum):
    complete = "complete"
    incomplete = "incomplete"
    skipped = "skipped"


def fetch_outcome(stats: BatchStats, skipped: str | None) -> FetchOutcome:
    """Completion is independent of whether a successful result contains records."""
    if skipped is not None:
        return FetchOutcome.skipped
    return FetchOutcome.complete if stats.complete and not stats.errors else FetchOutcome.incomplete


class SourceStatus(BaseModel):
    source: str
    enabled: bool
    mode: str
    credential_status: str = "not_required"
    last_successful_run: str | None = None
    last_error: str | None = None
    status: str = "unknown"
    records: int = 0
    requests_made: int = 0
    priority: str = "secondary"
    raw_count: int = 0
    role_relevant_count: int = 0
    shortlist_count: int = 0
    relevant_ratio: float | None = None
    last_ten_run_ratios: list[float] = Field(default_factory=list)
    card_prefilter_count: int = 0
    opened_vacancy_count: int = 0
    manual_review_count: int = 0


RawRecord = dict[str, Any]


def with_raw_source(record: RawRecord, source: str, boundary: str) -> RawRecord:
    """Return a copied raw record with an explicit, non-conflicting source marker."""
    existing = record.get("__source")
    if existing not in {None, source}:
        raise ValueError(f"Conflicting source at {boundary}: expected __source={source!r}, got {existing!r}")
    return {**record, "__source": source}
