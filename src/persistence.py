from __future__ import annotations

from datetime import datetime
from typing import Any

from .config import Preferences
from .deduplicate import deduplicate_vacancies
from .export import export_all
from .filters import apply_filters
from .headhunter_state import successful_observation
from .linkedin_queue import linkedin_job_id, load_queue
from .lp_pipeline import PostBatch, prepare_posts
from .models import BatchStats, NormalizedVacancy, RawRecord, with_raw_source
from .normalize import normalize_records
from .paths import output_paths
from .publication import recover_publication
from .raw_store import is_linkedin_manual_record, read_raw_store, validate_raw_records
from .recovered_state import apply_recovered_snapshot
from .scoring import score_vacancies
from .shortlist_history import HistorySnapshot, load_history_snapshot


def read_headhunter_raw(preferences: Preferences) -> list[RawRecord]:
    recover_publication(output_paths(preferences)["dir"])
    path = output_paths(preferences)["raw"]
    return _with_source(read_raw_store(path, "headhunter"), "headhunter", "HeadHunter raw store")


def read_linkedin_manual_raw(preferences: Preferences) -> list[RawRecord]:
    recover_publication(output_paths(preferences)["dir"])
    path = output_paths(preferences)["manual_imports"]
    data = read_raw_store(path, "manual")
    linkedin = [item for item in data if is_linkedin_manual_record(item.get("record", item))]
    tagged = _with_source(linkedin, "linkedin", "LinkedIn manual store")
    received_at_by_job_id = _linkedin_received_at_by_job_id(preferences)
    return [_with_linkedin_received_at(item, received_at_by_job_id) for item in tagged]


def read_telegram_raw(preferences: Preferences) -> list[RawRecord]:
    recover_publication(output_paths(preferences)["dir"])
    path = output_paths(preferences)["telegram_raw"]
    return _with_source(read_raw_store(path, "telegram"), "telegram", "Telegram raw store")


def rebuild_from_authoritative_sources(
    preferences: Preferences,
    stats: BatchStats | None = None,
    headhunter_raw: list[RawRecord] | None = None,
    *,
    shortlist_source: str | None = None,
    published_since: datetime | None = None,
    linkedin_email_since: datetime | None = None,
    include_seen: bool = False,
) -> dict[str, Any]:
    summary, _ = rebuild_with_authoritative_vacancies(
        preferences,
        stats,
        headhunter_raw,
        shortlist_source=shortlist_source,
        published_since=published_since,
        linkedin_email_since=linkedin_email_since,
        include_seen=include_seen,
    )
    return summary


def rebuild_with_authoritative_vacancies(
    preferences: Preferences,
    stats: BatchStats | None = None,
    headhunter_raw: list[RawRecord] | None = None,
    *,
    shortlist_source: str | None = None,
    published_since: datetime | None = None,
    linkedin_email_since: datetime | None = None,
    include_seen: bool = False,
) -> tuple[dict[str, Any], list[NormalizedVacancy]]:
    """Publish one rebuild and return its already-computed normalized vacancies."""
    paths = output_paths(preferences)
    recover_publication(paths["dir"], preserve_delivery=paths["shortlist_history"])
    snapshot = load_history_snapshot(preferences)
    posts = prepare_posts(preferences)
    hh_raw, vacancies, duplicates = prepare_authoritative_vacancies(
        preferences, headhunter_raw, compare_history=False, snapshot=snapshot, posts=posts
    )
    run_stats = stats or BatchStats()
    run_stats.duplicates_merged = duplicates
    summary = export_all(
        hh_raw,
        vacancies,
        preferences,
        run_stats,
        preferences.all_queries,
        shortlist_source=shortlist_source,
        published_since=published_since,
        linkedin_email_since=linkedin_email_since,
        include_seen=include_seen,
        _authoritative_stores_validated=True,
        history=snapshot.shortlist,
        prepared_applications=snapshot.applications,
        posts=posts,
    )
    return summary, vacancies


def prepare_authoritative_vacancies(
    preferences: Preferences,
    headhunter_raw: list[RawRecord] | None = None,
    *,
    compare_history: bool = True,
    snapshot: HistorySnapshot | None = None,
    posts: PostBatch | None = None,
) -> tuple[list[RawRecord], list[NormalizedVacancy], int]:
    """Run the shared pipeline without exporting its derived outputs."""
    # Even a successful replacement must not hide a damaged existing store.
    stored_raw = read_headhunter_raw(preferences)
    if headhunter_raw is not None:
        validate_raw_records(headhunter_raw, "headhunter")
        stored_raw = _with_source(headhunter_raw, "headhunter", "HeadHunter input")
    hh_raw = _dedupe_headhunter_raw(stored_raw)
    linkedin_raw = read_linkedin_manual_raw(preferences)
    telegram_raw = read_telegram_raw(preferences)
    if posts is None:
        posts = prepare_posts(preferences)
    all_raw = [*hh_raw, *linkedin_raw, *telegram_raw, *posts.raw]
    if snapshot is None:
        snapshot = load_history_snapshot(preferences)
    vacancies, duplicates = evaluate_raw_batch(
        all_raw, preferences, snapshot, compare_history=compare_history, resolve_unmatched=True
    )
    return hh_raw, vacancies, duplicates


def evaluate_raw_batch(
    raw: list[RawRecord],
    preferences: Preferences,
    snapshot: HistorySnapshot,
    *,
    compare_history: bool = True,
    resolve_unmatched: bool = False,
) -> tuple[list[NormalizedVacancy], int]:
    """Shared selection for a rebuild and a preview. Only a full set may bind a linkless application."""
    vacancies, duplicates = deduplicate_vacancies(normalize_records(raw, preferences))
    apply_recovered_snapshot(vacancies, snapshot.recovered)
    if compare_history:
        snapshot.shortlist.mark(vacancies)
    filtered = apply_filters(
        vacancies, preferences, applications=snapshot.applications, resolve_unmatched=resolve_unmatched
    )
    return score_vacancies(filtered, preferences), duplicates


def _dedupe_headhunter_raw(raw_records: list[RawRecord]) -> list[RawRecord]:
    deduped: list[RawRecord] = []
    positions: dict[str, int] = {}
    for item in raw_records:
        record = item.get("record", item) if isinstance(item, dict) else {}
        vacancy_id = record.get("id") if isinstance(record, dict) else None
        key = f"headhunter:{vacancy_id}" if vacancy_id is not None else str(item)
        if key in positions:
            index = positions[key]
            old_time = successful_observation(deduped[index])
            new_time = successful_observation(item)
            # Unknown legacy ordering is preserved, never interpreted as freshness.
            if new_time is not None and (old_time is None or new_time > old_time):
                deduped[index] = item
            continue
        positions[key] = len(deduped)
        deduped.append(item)
    return deduped


def merge_headhunter_raw(stored: list[RawRecord], incoming: list[RawRecord]) -> list[RawRecord]:
    """Upsert only proven newer complete observations; keep legacy records readable."""
    combined = [*stored, *incoming]
    validate_raw_records(combined, "headhunter")
    return _dedupe_headhunter_raw(combined)


def _linkedin_received_at_by_job_id(preferences: Preferences) -> dict[str, list[str]]:
    candidates = load_queue(preferences)
    result: dict[str, list[str]] = {}
    for item in candidates:
        if not isinstance(item, dict) or item.get("source") != "linkedin" or item.get("external_id") is None:
            continue
        dates = item.get("email_received_at")
        if not isinstance(dates, list):
            dates = [item.get("received_at")]
        valid = [value for value in dates if isinstance(value, str) and value.strip()]
        if valid:
            result[str(item["external_id"])] = list(dict.fromkeys(valid))
    return result


def _with_linkedin_received_at(item: RawRecord, received_at_by_job_id: dict[str, list[str]]) -> RawRecord:
    is_wrapper = isinstance(item.get("record"), dict)
    record = item["record"] if is_wrapper else item
    url = next(
        (record.get(field) for field in ("page_url", "url", "canonical_url") if isinstance(record.get(field), str)),
        None,
    )
    received_at = received_at_by_job_id.get(linkedin_job_id(url) or "")
    if not received_at:
        return item
    enriched = {**record, "email_received_at": received_at}
    if not enriched.get("received_at") and not enriched.get("published_at"):
        enriched["received_at"] = max(received_at)
    return {**item, "record": enriched} if is_wrapper else enriched


def _with_source(raw_records: list[RawRecord], source: str, boundary: str) -> list[RawRecord]:
    tagged: list[RawRecord] = []
    for item in raw_records:
        if not isinstance(item, dict):
            tagged.append(item)
            continue
        is_wrapper = isinstance(item.get("record"), dict)
        record = item["record"] if is_wrapper else item
        existing = record.get("__source")
        if existing not in {None, source}:
            if source == "linkedin" and is_linkedin_manual_record(record):
                record = {key: value for key, value in record.items() if key != "__source"}
            else:
                raise ValueError(f"Conflicting source at {boundary}: expected __source={source!r}, got {existing!r}")
        updated_record = with_raw_source(record, source, boundary)
        tagged.append({**item, "record": updated_record} if is_wrapper else updated_record)
    return tagged
