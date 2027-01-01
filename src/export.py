from __future__ import annotations

import csv
import html
import io
import json
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from . import application_history as applications_store
from .application_history import (
    APPLIED_REASON,
    ApplicationHistory,
    application_history_markdown,
    apply_application_history,
)
from .config import Preferences
from .errors import sanitize_error
from .filters import REMOTE_LOCATION_WARNING, manual_location_blocks_shortlist
from .lp_pipeline import PostBatch, prepare_posts
from .models import BatchStats, NormalizedVacancy
from .paths import output_paths
from .publication import json_bytes, publish_files, recover_publication
from .raw_store import read_raw_store, validate_raw_records
from .salary import gross_tax_ratio, net_amount
from .shortlist import combined_candidates, is_shortlist_eligible, sorted_shortlist, source_shortlist_candidates
from .shortlist_history import HISTORY_MARKER, ShortlistHistory, load_history_snapshot, shortlist_publication_deferred
from .utils import ensure_directory, write_bytes


def export_source_shortlist(
    vacancies: list[NormalizedVacancy],
    source: str,
    size: int,
    path: Path,
    *,
    published_since: datetime | None = None,
) -> int:
    """Write a source-attributed view while preserving the shared shortlist rules."""
    attributed = source_shortlist_candidates(vacancies, source, published_since=published_since)
    return export_shortlist(attributed, size, path)


def export_shortlist(vacancies: list[NormalizedVacancy], size: int, path: Path, *, include_seen: bool = False) -> int:
    """Write an eligible score/date-sorted Markdown shortlist."""
    shortlist = sorted_shortlist(vacancies, size, include_seen=include_seen)
    ensure_directory(path.parent)
    write_bytes(path, _shortlist_markdown(shortlist).encode("utf-8"))
    return len(shortlist)


def _final_shortlist_files(
    report_path: Path,
    history_path: Path,
    shortlist: list[NormalizedVacancy],
    history: ShortlistHistory,
    notes: list[str] | None = None,
) -> dict[Path, bytes]:
    for vacancy in shortlist:
        history.remember(vacancy)
    markdown = _shortlist_markdown(shortlist, notes=notes)
    return {report_path: f"{markdown}\n{HISTORY_MARKER}\n".encode("utf-8"), history_path: history.payload()}


def export_deduplicated_shortlist(
    vacancies: list[NormalizedVacancy],
    preferences: Preferences,
    *,
    include_seen: bool = False,
    history: ShortlistHistory | None = None,
    prepared_applications: ApplicationHistory | None = None,
) -> int:
    """Publish a separate final report against the shared delivery history."""
    paths = output_paths(preferences)
    history, applications = _publication_histories(vacancies, preferences, history, prepared_applications)
    _, notes, application_files = _application_outputs(paths, applications)
    history.mark(vacancies, collect_aliases=True)
    shortlist = sorted_shortlist(vacancies, preferences.run.shortlist_size, include_seen=include_seen)
    files = _final_shortlist_files(
        paths["deduplicated_shortlist"], paths["shortlist_history"], shortlist, history, notes
    )
    files[paths["geography_review"]] = _geography_review(vacancies)
    files.update(application_files)
    publish_files(
        paths["dir"],
        files,
        expected_digests={paths["shortlist_history"]: history.original_digest},
    )
    return len(shortlist)


def export_channel_shortlists(
    vacancies_by_channel: Mapping[str, list[NormalizedVacancy]],
    channel_errors: Mapping[str, str | None],
    directory: Path,
    *,
    include_seen: bool = False,
) -> list[tuple[str, int, Path]]:
    """Write one ranked Markdown file per allowlisted Telegram channel."""
    ensure_directory(directory)
    ranked = sorted(
        vacancies_by_channel,
        key=lambda channel: (-len(vacancies_by_channel[channel]), channel.casefold()),
    )
    exported: list[tuple[str, int, Path]] = []
    files: dict[Path, bytes] = {}
    width = max(3, len(str(len(ranked))))
    for rank, channel in enumerate(ranked, start=1):
        vacancies = vacancies_by_channel[channel]
        safe_channel = re.sub(r"[^a-zA-Z0-9_]+", "_", channel).strip("_") or "unknown"
        path = directory / f"{rank:0{width}d}_{len(vacancies):04d}_{safe_channel}.md"
        files[path] = _shortlist_markdown(
            sorted_shortlist(vacancies, len(vacancies), include_seen=include_seen)
        ).encode("utf-8")
        exported.append((channel, len(vacancies), path))

    index_lines = ["# Telegram channel check", "", "Sorted by passed-vacancy count (descending).", ""]
    for channel, count, path in exported:
        error = channel_errors.get(channel)
        status = f" — {error}" if error else ""
        index_lines.append(f"- {count}: [@{channel}]({path.name}){status}")
    files[directory / "index.md"] = ("\n".join(index_lines) + "\n").encode("utf-8")
    publish_files(directory, files)
    return exported


def export_all(
    raw_records: list[dict[str, Any]],
    vacancies: list[NormalizedVacancy],
    preferences: Preferences,
    stats: BatchStats,
    queries: list[str],
    *,
    shortlist_source: str | None = None,
    published_since: datetime | None = None,
    linkedin_email_since: datetime | None = None,
    include_seen: bool = False,
    history: ShortlistHistory | None = None,
    prepared_applications: ApplicationHistory | None = None,
    _authoritative_stores_validated: bool = False,
    posts: PostBatch | None = None,
) -> dict[str, Any]:
    paths = output_paths(preferences)
    recover_publication(paths["dir"])
    if posts is None:
        posts = prepare_posts(preferences)
    if not _authoritative_stores_validated:
        read_raw_store(paths["raw"], "headhunter")
        read_raw_store(paths["manual_imports"], "manual")
        read_raw_store(paths["telegram_raw"], "telegram")
    validate_raw_records(raw_records, "headhunter")
    history, applications = _publication_histories(vacancies, preferences, history, prepared_applications)
    unresolved_applications, application_notes, application_files = _application_outputs(paths, applications)
    history_available = paths["application_history"].exists()
    history.mark(vacancies, collect_aliases=not shortlist_publication_deferred())
    candidates = (
        source_shortlist_candidates(
            vacancies,
            shortlist_source,
            published_since=published_since,
            linkedin_email_since=linkedin_email_since,
        )
        if shortlist_source is not None
        else list(combined_candidates(vacancies, published_since, linkedin_email_since))
    )
    shortlist = sorted_shortlist(candidates, preferences.run.shortlist_size, include_seen=include_seen)
    blocked = sorted([v for v in vacancies if v.blocker], key=lambda item: item.score, reverse=True)
    role_review = sorted(
        [v for v in vacancies if not v.blocker and v.requires_manual_role_review],
        key=lambda item: item.score,
        reverse=True,
    )
    eligible_count = sum(is_shortlist_eligible(v, include_seen=include_seen) for v in vacancies)
    summary = {
        "run_timestamp": datetime.now().astimezone().isoformat(),
        "source": _source_name(vacancies, raw_records, preferences),
        "queries_executed": queries,
        "requests_made": stats.requests_made,
        "raw_records_received": stats.raw_records_received,
        "normalized_records": len(vacancies),
        "duplicates_merged": stats.duplicates_merged,
        "blocked_count": len(blocked),
        "already_applied_count": sum(APPLIED_REASON in vacancy.blocker_reasons for vacancy in vacancies),
        "application_history_status": "loaded" if history_available else "missing",
        "application_unresolved_count": unresolved_applications,
        "eligible_count": eligible_count,
        "previously_exported_count": sum(v.previously_exported for v in vacancies),
        "role_review_count": len(role_review),
        "geography_review_count": sum(bool(v.geography_conflict_versions) for v in vacancies),
        "shortlist_count": len(shortlist),
        "shortlist_source": shortlist_source or "all",
        "warning_count": sum(len(vacancy.warnings) for vacancy in vacancies),
        "errors": [sanitize_error(error) for error in stats.errors],
    }
    if stats.stages:
        summary["status"] = "partial" if any(stage.status == "error" for stage in stats.stages) else "success"
        summary["stages"] = [
            {
                **stage.model_dump(exclude={"metrics"} if stage.metrics is None else set()),
                "reason": sanitize_error(stage.reason) if stage.reason else None,
            }
            for stage in stats.stages
        ]
    files = {
        paths["raw"]: json_bytes(raw_records),
        paths["combined_json"]: json_bytes([vacancy.model_dump(mode="json") for vacancy in vacancies]),
        paths["combined_csv"]: _csv_bytes(vacancies),
        paths["blocked"]: _blocked_markdown(blocked).encode("utf-8"),
        paths["role_review"]: _role_review_markdown(role_review).encode("utf-8"),
        paths["geography_review"]: _geography_review(vacancies),
    }
    lp_files, lp_review_count = posts.outputs(paths, published_since)
    files.update(lp_files)
    summary["linkedin_posts_review_count"] = lp_review_count
    summary["linkedin_posts_observed"] = len(posts.decisions)
    summary["source_shortlist_counts"] = {}
    # Source views belong to the same publication, including empty views.
    for source, key in (
        ("headhunter", "headhunter_shortlist"),
        ("linkedin", "linkedin_shortlist"),
        ("linkedin_posts", "lp_shortlist"),
        ("telegram", "telegram_shortlist"),
    ):
        attributed = source_shortlist_candidates(
            vacancies, source, published_since=published_since, linkedin_email_since=linkedin_email_since
        )
        view = sorted_shortlist(attributed, preferences.run.shortlist_size, include_seen=include_seen)
        summary["source_shortlist_counts"][source] = len(view)
        files[paths[key]] = _shortlist_markdown(
            view,
            notes=application_notes,
        ).encode("utf-8")
    files.update(application_files)
    if not shortlist_publication_deferred():
        files.update(
            _final_shortlist_files(
                paths["combined_shortlist"], paths["shortlist_history"], shortlist, history, application_notes
            )
        )
        files[paths["summary"]] = json_bytes(summary)
    publish_files(
        paths["dir"],
        files,
        expected_digests={paths["shortlist_history"]: history.original_digest, paths["lp_store"]: posts.digest},
    )
    return summary


def _publication_histories(vacancies, preferences, history, prepared_applications):
    # Direct export callers supply already normalised records, not necessarily
    # the application snapshot used by the shared pipeline. Resolve once here
    # only on that path; never read a different snapshot between filter and write.
    if history is None:
        snapshot = load_history_snapshot(preferences)
        history = snapshot.shortlist
        applications = snapshot.applications
    elif prepared_applications is None:
        applications = applications_store.load_application_history(preferences)
    if prepared_applications is not None:
        return history, prepared_applications
    apply_application_history(vacancies, preferences, history=applications, resolve_unmatched=True)
    return history, applications


def _application_outputs(paths, applications):
    unresolved = sum(entry.identity is None for entry in applications.evidence.values())
    if not paths["application_history"].exists():
        return unresolved, ["Application history has not been synced; already-applied vacancies may remain."], {}
    notes = []
    if unresolved:
        notes.append(
            f"{unresolved} application emails could not be matched to a specific vacancy; "
            "those applications are not excluded yet."
        )
    files = {
        paths["application_history"]: json_bytes(applications.model_dump(mode="json")),
        paths["applications"]: application_history_markdown(applications).encode("utf-8"),
    }
    return unresolved, notes, files


def _csv_bytes(vacancies: list[NormalizedVacancy]) -> bytes:
    fields = [
        "score",
        "blocker",
        "previously_exported",
        "requires_manual_role_review",
        "role_relevance_breakdown",
        "title",
        "company",
        "employment_type",
        "detected_language",
        "work_mode",
        "international_remote_eligibility",
        "requires_manual_location_review",
        "geography_conflict_versions",
        "international_remote_evidence",
        "location_restrictions",
        "salary_min",
        "salary_max",
        "salary_currency",
        "salary_gross",
        "salary_variants",
        "publication_date",
        "description_completeness",
        "requirements_text",
        "matched_signals",
        "blocker_reasons",
        "warnings",
        "source_url",
        "apply_url",
        "application_url",
        "source",
        "sources",
    ]
    with io.StringIO(newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for vacancy in vacancies:
            row = vacancy.model_dump(mode="json")
            row["salary_variants"] = json.dumps(row["salary_variants"], ensure_ascii=False)
            row["geography_conflict_versions"] = json.dumps(row["geography_conflict_versions"], ensure_ascii=False)
            writer.writerow({field: _csv_value(row.get(field)) for field in fields})
        return handle.getvalue().encode("utf-8")


def _csv_value(value: Any) -> str:
    if isinstance(value, list):
        value = "; ".join(str(item) for item in value)
    else:
        value = "" if value is None else str(value)
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def _shortlist_markdown(vacancies: list[NormalizedVacancy], *, notes: list[str] | None = None) -> str:
    lines = ["# Job Shortlist", ""]
    for note in notes or []:
        lines.extend([f"> {note}", ""])
    warnings_by_vacancy = [_shortlist_warnings(vacancy) for vacancy in vacancies]
    shared_warnings = (
        warnings_by_vacancy[0]
        if len(vacancies) > 1 and all(set(warnings) == set(warnings_by_vacancy[0]) for warnings in warnings_by_vacancy)
        else []
    )
    for rank, (vacancy, warnings) in enumerate(zip(vacancies, warnings_by_vacancy, strict=True), start=1):
        published = vacancy.publication_date.date().isoformat() if vacancy.publication_date else "n/a"
        lines.extend(
            [
                f"## {rank}. {_markdown_title(vacancy.title)} - {vacancy.company or 'Unknown company'}",
                f"- Score: {vacancy.score} | Work format: {vacancy.work_mode or 'n/a'}"
                f" | Language: {vacancy.detected_language or 'n/a'} | Salary: {_salary(vacancy)}"
                f" | Published: {published}",
            ]
        )
        if vacancy.location_restrictions:
            lines.append(f"- Location restrictions: {', '.join(vacancy.location_restrictions)}")
        lines.append(
            f"- Match: {'; '.join(vacancy.score_breakdown) or 'n/a'}"
            f" | Signals: {', '.join(vacancy.matched_signals) or 'n/a'}"
        )
        if warnings and not shared_warnings:
            lines.append(f"- Warnings: {'; '.join(warnings)}")
        channels = vacancy.source_metadata.get("lp_channels", [])
        if channels:
            lines.append("- Sources: " + ", ".join(vacancy.sources))
        for channel in channels:
            methods = ", ".join(channel["methods"])
            lines.append(
                f"- [LinkedIn Post]({channel['url']}) · {channel['date'][:10]} · "
                f"{channel['mode']} · {', '.join(channel['locations'])} · Apply: {methods} · "
                f"visible at {channel['checked']}"
            )
        telegram_channels, telegram_posts = _telegram_sources(vacancy)
        telegram_references = []
        if telegram_channels:
            telegram_references.append(f"Telegram channel: {', '.join(f'@{item}' for item in telegram_channels)}")
        if telegram_posts:
            telegram_references.append(f"Telegram post: {', '.join(telegram_posts)}")
        if telegram_references:
            lines.append(f"- {' | '.join(telegram_references)}")
        lines.extend(
            [f"- Vacancy URL: {vacancy.apply_url or vacancy.source_url or vacancy.application_url or 'n/a'}", ""]
        )
    return "\n".join(lines)


def _telegram_sources(vacancy: NormalizedVacancy) -> tuple[list[str], list[str]]:
    metadata = vacancy.source_metadata if isinstance(vacancy.source_metadata, dict) else {}
    references = metadata.get("source_references", [])
    candidates = [item for item in references if isinstance(item, dict) and item.get("source") == "telegram"]
    if vacancy.source == "telegram":
        candidates.append(metadata)
    channels = [
        str(item["channel_username"]).removeprefix("@")
        for item in candidates
        if isinstance(item.get("channel_username"), str) and item["channel_username"].strip("@")
    ]
    posts = [
        str(item["message_url"])
        for item in candidates
        if isinstance(item.get("message_url"), str) and item["message_url"].startswith(("https://", "http://"))
    ]
    return list(dict.fromkeys(channels)), list(dict.fromkeys(posts))


def _shortlist_warnings(vacancy: NormalizedVacancy) -> list[str]:
    warnings = list(vacancy.warnings)
    if (
        vacancy.requires_manual_location_review
        and not manual_location_blocks_shortlist(vacancy)
        and vacancy.international_remote_eligibility != "explicit_restricted"
    ):
        warnings.append(REMOTE_LOCATION_WARNING)
    if vacancy.description_completeness != "complete":
        warnings.append("incomplete description requires manual review")
    return list(dict.fromkeys(warnings))


def _markdown_title(title: str) -> str:
    title = re.sub(r"[\r\n]+", " ", title)
    escaped = re.sub(r"([\\`*_{}\[\]()#+.!|>~\-:/@])", r"\\\1", title)
    return html.escape(escaped, quote=False)


def _blocked_markdown(vacancies: list[NormalizedVacancy]) -> str:
    lines = ["# Blocked Jobs", ""]
    for vacancy in vacancies:
        lines.extend(
            [
                f"## {vacancy.title} - {vacancy.company or 'Unknown company'}",
                f"- Score: {vacancy.score}",
                f"- Blocker reasons: {'; '.join(vacancy.blocker_reasons)}",
                f"- Application URL: {vacancy.application_url or 'n/a'}",
                "",
            ]
        )
    return "\n".join(lines)


def _role_review_markdown(vacancies: list[NormalizedVacancy]) -> str:
    lines = ["# Manual Role Review", ""]
    for vacancy in vacancies:
        lines.extend(
            [
                f"## {vacancy.title} - {vacancy.company or 'Unknown company'}",
                f"- Score: {vacancy.score}",
                f"- Role relevance: {'; '.join(vacancy.role_relevance_breakdown)}",
                f"- Location restrictions: {', '.join(vacancy.location_restrictions) or 'n/a'}",
                f"- Application URL: {vacancy.apply_url or vacancy.application_url or 'n/a'}",
                f"- Source: {_display_source_name([vacancy])}",
                "",
            ]
        )
    return "\n".join(lines)


def _geography_review(vacancies: list[NormalizedVacancy]) -> bytes:
    lines = ["# Manual Geography Review", ""]
    for vacancy in vacancies:
        if not vacancy.geography_conflict_versions:
            continue
        title = _markdown_title(vacancy.title)
        company = _markdown_title(vacancy.company or "Unknown company")
        lines.extend(
            [
                f"## {title} - {company}",
                "Excluded from the shortlist: saved copies disagree on remote eligibility from Georgia, "
                "and no reliably newer complete copy supersedes them.",
                "",
            ]
        )
        for number, version in enumerate(vacancy.geography_conflict_versions, 1):
            decision = "restricts Georgia" if version.eligibility == "explicit_restricted" else "allows Georgia"
            date = version.posting_date.isoformat() if version.posting_date else "not established"
            lines.extend(
                [
                    f"### Copy {number}: {decision}",
                    "",
                    f"    Source: {version.source} | ID: {version.source_id or 'n/a'}",
                    f"    URL: {version.url or 'n/a'}",
                    f"    Posting date: {date} | Description: {version.description_completeness}",
                    f"    Location field: {', '.join(version.location_restrictions) or 'n/a'}",
                    "",
                ]
            )
            for text in (version.description_text, version.requirements_text):
                if text:
                    lines.extend(f"    {line}" for line in text.splitlines())
                    lines.append("")
    if len(lines) == 2:
        lines.append("No conflicting vacancy copies to review.")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def _salary(vacancy: NormalizedVacancy) -> str:
    if vacancy.salary_variants:
        options = []
        for variant in vacancy.salary_variants:
            formatted = _salary_single(vacancy.model_copy(update=variant.model_dump()))
            country = f", hiring country: {variant.hiring_country}" if variant.hiring_country else ""
            options.append((variant.salary_gross is not True, f"{formatted} [{variant.source}{country}]"))
        return " / ".join(option for _, option in sorted(set(options)))
    return _salary_single(vacancy)


def _salary_single(vacancy: NormalizedVacancy) -> str:
    if vacancy.salary_min is None and vacancy.salary_max is None:
        return "n/a"
    amount = "-".join(str(value) for value in (vacancy.salary_min, vacancy.salary_max) if value is not None)
    basis = "gross" if vacancy.salary_gross is True else "net"
    result = " ".join(part for part in [amount, vacancy.salary_currency, vacancy.salary_period, basis] if part)
    if vacancy.salary_gross is True:
        estimated = "-".join(
            f"{net_amount(vacancy, value):.2f}".rstrip("0").rstrip(".")
            for value in (vacancy.salary_min, vacancy.salary_max)
            if value is not None
        )
        assumption = "gross / (1 + 13/87)" if gross_tax_ratio(vacancy) else "1% ignored"
        result += f" (~{estimated} net; {assumption})"
    return result


def _source_name(
    vacancies: list[NormalizedVacancy], raw_records: list[dict[str, Any]], preferences: Preferences
) -> str:
    if vacancies:
        return vacancies[0].source
    if raw_records:
        record = raw_records[0].get("record", raw_records[0])
        if isinstance(record, dict) and "alternate_url" in record:
            return "headhunter"
    for name in ("headhunter",):
        source_config = getattr(preferences.sources, name, None)
        if source_config is not None and source_config.enabled:
            return name
    return "unknown"


def _display_source_name(vacancies: list[NormalizedVacancy]) -> str:
    source = vacancies[0].source if vacancies else "unknown"
    return {"headhunter": "HeadHunter"}.get(source, source)
