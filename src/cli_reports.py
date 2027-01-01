"""Rich console reports shared by the command-line workflows."""

from __future__ import annotations

from rich.console import Console
from rich.table import Table

from .errors import sanitize_error
from .linkedin_queue import status_counts
from .models import NormalizedVacancy
from .telegram_audit import TelegramAuditResult
from .telegram_ingestion import TelegramFetchResult

console = Console()


def _print_summary(summary: dict) -> None:
    table = Table(title="Job Assistant Run Summary")
    table.add_column("Metric")
    table.add_column("Value")
    for key in [
        "requests_made",
        "raw_records_received",
        "normalized_records",
        "duplicates_merged",
        "blocked_count",
        "eligible_count",
        "role_review_count",
        "geography_review_count",
        "shortlist_count",
        "warning_count",
    ]:
        table.add_row(key, str(summary.get(key)))
    if "already_applied_count" in summary:
        table.add_row("already_applied_count", str(summary["already_applied_count"]))
    for key in ("application_history_status", "application_unresolved_count"):
        if key in summary:
            table.add_row(key, str(summary[key]))
    if summary.get("errors"):
        errors = [sanitize_error(error) for error in summary["errors"]]
        table.add_row("errors", str(len(errors)))
        table.add_row("error_details", "\n".join(errors[:5]))
    console.print(table)


def _print_linkedin_queue_status(candidates: list[dict]) -> None:
    table = Table(title="LinkedIn Queue")
    table.add_column("Status")
    table.add_column("Count", justify="right")
    counts = status_counts(candidates)
    for item_status, count in sorted(counts.items()):
        table.add_row(item_status, str(count))
    table.add_row("total", str(sum(counts.values())))
    console.print(table)


def _print_linkedin_candidate(index: int, item: dict) -> None:
    title = item.get("title") or "LinkedIn vacancy"
    company = item.get("company") or "Unknown company"
    status = item.get("status") or "unknown"
    url = item.get("canonical_url") or "n/a"
    console.print(f"{index}. [{status}] {title} - {company}", markup=False)
    console.print(f"   job_id={item.get('external_id') or 'n/a'} url={url}", markup=False)


def _print_telegram_fetch(result: TelegramFetchResult) -> None:
    table = Table(title=f"Telegram Fetch (dry-run={result.dry_run})")
    table.add_column("Source")
    table.add_column("Read", justify="right")
    table.add_column("Vacancy-like", justify="right")
    table.add_column("Parsed", justify="right")
    table.add_column("Target", justify="right")
    table.add_column("Rejected", justify="right")
    table.add_column("Failures", justify="right")
    table.add_column("Latest")
    table.add_column("Status")
    for report in result.source_reports.values():
        table.add_row(
            report.source,
            str(report.messages_read),
            str(report.vacancy_like_messages),
            str(report.parsed_vacancies),
            str(report.target_role_matches),
            str(report.rejected_non_vacancy_messages),
            str(report.parse_failures),
            report.most_recent_message_date or "n/a",
            report.error or "ok",
        )
    console.print(table)
    console.print(
        f"Messages selected: {result.messages_read}; messages inspected: {result.messages_inspected}; "
        f"target records parsed: {result.imported_records}; "
        f"eligible targets after shared filters/deduplication: {len(result.eligible_targets)}; "
        f"project state changed: {not result.dry_run}."
    )
    if result.summary is not None:
        _print_summary(result.summary)


def _print_telegram_targets(vacancies: list[NormalizedVacancy]) -> None:
    console.print(f"Eligible Telegram target vacancies ({len(vacancies)}), sorted by score then publication date:")
    if not vacancies:
        console.print("No eligible target vacancies were found.")
        return
    for index, vacancy in enumerate(vacancies, start=1):
        sources = ", ".join(vacancy.sources or [vacancy.source])
        location = ", ".join(vacancy.location_restrictions) or "n/a"
        published = vacancy.publication_date.isoformat() if vacancy.publication_date else "n/a"
        url = vacancy.apply_url or vacancy.source_url or vacancy.application_url or "n/a"
        console.print(
            f"{index}. score={vacancy.score} | {vacancy.title} — {vacancy.company or 'Unknown company'}",
            markup=False,
        )
        console.print(
            f"   published={published} | source={sources} | work_mode={vacancy.work_mode or 'n/a'} | "
            f"location={location}",
            markup=False,
        )
        console.print(f"   url={url}", markup=False)


def _print_telegram_audit(result: TelegramAuditResult) -> None:
    table = Table(title=f"Telegram Source Audit ({result.window_days}-day window)")
    table.add_column("Source")
    table.add_column("Read", justify="right")
    table.add_column("Vacancy-like", justify="right")
    table.add_column("Parsed", justify="right")
    table.add_column("Target", justify="right")
    table.add_column("Relevant", justify="right")
    table.add_column("Unique relevant", justify="right")
    table.add_column("Non-vacancy", justify="right")
    table.add_column("Failures", justify="right")
    table.add_column("Latest")
    for metrics in result.sources.values():
        table.add_row(
            metrics.source,
            str(metrics.messages_read),
            str(metrics.vacancy_like_messages),
            str(metrics.successfully_parsed_vacancies),
            str(metrics.target_role_matches),
            str(metrics.relevant_vacancies),
            str(metrics.unique_relevant_vacancies),
            str(metrics.rejected_non_vacancy_messages),
            str(metrics.parse_failures),
            metrics.most_recent_message_date or metrics.error or "n/a",
        )
    console.print(table)

    containment = Table(title="Pairwise Telegram Containment")
    containment.add_column("Source")
    containment.add_column("Contained by")
    containment.add_column("Duplicate / valid")
    containment.add_column("Containment")
    containment.add_column("Other no later")
    for item in result.pairwise_containment:
        containment.add_row(
            item.source,
            item.other_source,
            f"{item.duplicate_count}/{item.valid_vacancies}",
            f"{item.containment:.0%}" if item.containment is not None else "n/a",
            "yes"
            if item.other_publishes_no_later is True
            else "no"
            if item.other_publishes_no_later is False
            else "n/a",
        )
    console.print(containment)
    assessment = result.it_job_offers_assessment
    console.print(
        "it_job_offers: "
        f"active={assessment.get('active_in_window')} "
        f"unique_relevant={assessment.get('produces_unique_relevant_vacancies')} "
        f"recommendation={assessment.get('recommendation')}"
    )
    if result.removal_review_candidates:
        for item in result.removal_review_candidates:
            console.print(
                f"Review only: {item['source']} is contained by {item['contained_by']}; no source was changed."
            )
    else:
        console.print("No source meets the conservative two-window removal-review criteria.")
