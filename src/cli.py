from __future__ import annotations

# ruff: noqa: E402
import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Annotated

from .env import load_project_env

load_project_env()

import typer
from pydantic import ValidationError
from rich.table import Table
from typer.core import TyperGroup

from .application_email import sync_application_emails
from .application_history import ApplicationEvidence, application_history_markdown, load_application_history
from .capture import run_capture_server
from .cli_reports import (
    _print_linkedin_candidate,
    _print_linkedin_queue_status,
    _print_summary,
    _print_telegram_audit,
    _print_telegram_fetch,
    _print_telegram_targets,
    console,
)
from .config import ConfigLoadError, load_preferences
from .connectors.headhunter import HeadHunterBatchStats, HeadHunterConnector
from .deduplicate import vacancies_match
from .email_ingestion import sync_email_alerts, vacancy_url
from .errors import sanitize_error
from .export import (
    export_channel_shortlists,
    export_deduplicated_shortlist,
    export_shortlist,
)
from .linkedin_fetch import LinkedInFetchError, LinkedInStopRun, fetch_pending_linkedin, run_login
from .linkedin_policy import STOP_REASONS
from .linkedin_queue import (
    LinkedInQueueError,
    load_queue,
    open_next_pending,
    pending_linkedin_candidates,
    select_candidate,
    validate_linkedin_queue,
)
from .lp_fetch import fetch_posts
from .lp_pipeline import INSTRUCTION, SCHEMA, import_answers, import_observations, prepare_posts
from .models import BatchStats, FetchOutcome, NormalizedVacancy, StageResult, fetch_outcome
from .paths import output_paths
from .persistence import (
    prepare_authoritative_vacancies,
    rebuild_from_authoritative_sources,
)
from .publication import PublicationError, json_bytes, publish_files, recover_publication
from .raw_store import StoreError, read_raw_store, validate_raw_records
from .shortlist_history import defer_shortlist_publication, load_history_snapshot
from .sources import LINKEDIN_EXECUTION_MODE, already_succeeded_today, load_statuses, mark_status, write_statuses
from .telegram_audit import audit_telegram
from .telegram_client import TelegramConnectionError, TelegramError, telegram_login
from .telegram_ingestion import fetch_telegram
from .utils import canonical_url, write_json

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")


class SourceStageExit(typer.Exit):
    """A reported source failure; qf may continue independent stages."""

    def __init__(self, stage: str, reason: str) -> None:
        super().__init__(1)
        self.result = StageResult(stage=stage, status="error", reason=sanitize_error(reason))


def _fetch_stage_result(source: str, stats: BatchStats, skipped: str | None) -> StageResult:
    outcome = fetch_outcome(stats, skipped)
    reason = "; ".join(sanitize_error(error) for error in stats.errors) or skipped
    if outcome is FetchOutcome.incomplete or stats.errors:
        return StageResult(stage=source, status="error", reason=reason or "incomplete response; stored data retained")
    return StageResult(stage=source, status="skipped" if skipped is not None else "success", reason=reason)


class StorageErrorGroup(TyperGroup):
    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except (StoreError, PublicationError) as exc:
            console.print(f"[red]Storage error:[/red] {exc}")
            raise typer.Exit(1) from None


app = typer.Typer(cls=StorageErrorGroup, help="Local job-search assistant vertical slice.")


IncludeSeen = Annotated[bool, typer.Option("--include-seen", help="Allow previously published vacancies for this run.")]


class FetchWindow(str, Enum):
    day = "day"
    two_days = "2-days"
    three_days = "3-days"
    week = "week"
    ten_days = "10-days"
    two_weeks = "2-weeks"
    three_weeks = "3-weeks"
    month = "month"

    @property
    def days(self) -> int:
        return {
            FetchWindow.day: 1,
            FetchWindow.two_days: 2,
            FetchWindow.three_days: 3,
            FetchWindow.week: 7,
            FetchWindow.ten_days: 10,
            FetchWindow.two_weeks: 14,
            FetchWindow.three_weeks: 21,
            FetchWindow.month: 30,
        }[self]


class QuickWindow(str, Enum):
    one_day = "1d"
    two_days = "2d"
    three_days = "3d"
    one_week = "1w"
    ten_days = "10d"
    two_weeks = "2w"
    three_weeks = "3w"
    one_month = "1m"

    @property
    def fetch_window(self) -> FetchWindow:
        return {
            QuickWindow.one_day: FetchWindow.day,
            QuickWindow.two_days: FetchWindow.two_days,
            QuickWindow.three_days: FetchWindow.three_days,
            QuickWindow.one_week: FetchWindow.week,
            QuickWindow.ten_days: FetchWindow.ten_days,
            QuickWindow.two_weeks: FetchWindow.two_weeks,
            QuickWindow.three_weeks: FetchWindow.three_weeks,
            QuickWindow.one_month: FetchWindow.month,
        }[self]

    @property
    def days(self) -> int:
        return self.fetch_window.days


class QuickSource(str, Enum):
    all = "all"
    headhunter = "hh"
    linkedin = "lj"
    linkedin_posts = "lp"
    legacy_linkedin = "li"
    telegram = "tg"


@app.command()
def validate_config() -> None:
    """Validate config/preferences.yaml."""
    try:
        preferences = load_preferences()
    except ConfigLoadError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"[green]Configuration is valid.[/green] {len(preferences.all_queries)} queries configured.")


@app.command()
def fetch(
    source: str = typer.Option("headhunter", help="Vacancy source to fetch."),
    force: bool = typer.Option(False, "--force", help="Allow a second successful automatic fetch today."),
    shortlist_size: int | None = typer.Option(None, "--shortlist-size", "-n", min=1, max=500),
    last: FetchWindow | None = typer.Option(
        None,
        "--last",
        help="Publication window: day, 2-days, 3-days, week, 10-days, 2-weeks, 3-weeks, or month.",
    ),
    include_seen: IncludeSeen = False,
) -> StageResult:
    """Fetch vacancies, normalize, deduplicate, score, and export outputs."""
    preferences = _load_or_exit(shortlist_size, publishing=True)
    raw_records, stats, skipped = _fetch_source(
        preferences, source, force, since_days=last.days if last is not None else None
    )
    outcome = fetch_outcome(stats, skipped)
    if outcome is FetchOutcome.skipped:
        if _source_key(source) in load_statuses(preferences):
            mark_status(
                preferences,
                _source_key(source),
                skipped,
                0,
                stats.requests_made,
                stats.errors[-1] if stats.errors else skipped,
            )
        detail = f": {stats.errors[-1]}" if stats.errors else ""
        console.print(f"[yellow]{source} skipped: {skipped}{detail}[/yellow]")
        return _fetch_stage_result(_source_key(source), stats, skipped)
    status = "success" if outcome is FetchOutcome.complete else "incomplete"
    summary = rebuild_from_authoritative_sources(
        preferences,
        stats,
        headhunter_raw=raw_records if outcome is FetchOutcome.complete else None,
        include_seen=include_seen,
    )
    mark_status(
        preferences,
        _source_key(source),
        status,
        len(raw_records),
        stats.requests_made,
        stats.errors[-1] if stats.errors else None,
        stats.role_relevant_count,
        stats.shortlist_count,
    )
    _print_summary(summary)
    return _fetch_stage_result(_source_key(source), stats, skipped)


@app.command("fetch-all")
def fetch_all(
    force: bool = typer.Option(False, "--force", help="Allow a second successful automatic fetch today."),
    shortlist_size: int | None = typer.Option(None, "--shortlist-size", "-n", min=1, max=500),
    last: FetchWindow | None = typer.Option(
        None,
        "--last",
        help="Publication window: day, 2-days, 3-days, week, 10-days, 2-weeks, 3-weeks, or month.",
    ),
    include_seen: IncludeSeen = False,
) -> list[StageResult]:
    """Run all enabled automatic sources with error isolation."""
    preferences = _load_or_exit(shortlist_size, publishing=True)
    all_raw: list[dict] | None = None
    combined_stats = BatchStats()
    stages: list[StageResult] = []
    source_results = []
    for source in _fetch_all_sources():
        try:
            raw_records, stats, skipped = _fetch_source(
                preferences, source, force, since_days=last.days if last is not None else None
            )
        except (
            StoreError,
            PublicationError,
            OSError,
            ValidationError,
            json.JSONDecodeError,
            typer.Abort,
            typer.Exit,
        ):
            raise
        except Exception as exc:
            raw_records, stats, skipped = [], BatchStats(complete=False, errors=[sanitize_error(exc)]), None
        combined_stats.requests_made += stats.requests_made
        combined_stats.raw_records_received += stats.raw_records_received
        combined_stats.errors.extend(stats.errors)
        outcome = fetch_outcome(stats, skipped)
        stages.append(_fetch_stage_result(_source_key(source), stats, skipped))
        source_results.append((source, raw_records, stats, skipped, outcome))
        if outcome is FetchOutcome.skipped:
            continue
        if outcome is FetchOutcome.complete:
            all_raw = raw_records
    raw_for_rebuild = all_raw
    if preferences.sources.email.enabled:
        email_count = email_requests = 0
        try:
            email_result = sync_email_alerts(
                preferences,
                since_days=last.days if last is not None else 30,
                include_applications=True,
                headhunter_snapshot=all_raw,
                hh_access_blocked=any(
                    isinstance(stats, HeadHunterBatchStats) and stats.access_blocked
                    for _, _, stats, _, _ in source_results
                ),
            )
            email_count, email_requests = len(email_result.candidates), email_result.stats.requests_made
            # A successful mail transaction already committed the snapshot and
            # its email additions together with the queue and checkpoint.
            raw_for_rebuild = None
            combined_stats.requests_made += email_result.stats.requests_made
            combined_stats.raw_records_received += email_result.stats.raw_records_received
            email_errors = _tag_email_errors(email_result.stats.errors)
            combined_stats.errors.extend(email_errors)
            stages.append(_fetch_stage_result("email", email_result.stats, None))
        except (StoreError, PublicationError, ValidationError, json.JSONDecodeError, typer.Abort, typer.Exit):
            raise
        except Exception as exc:
            error = _tag_email_errors([exc])[0]
            combined_stats.errors.append(error)
            stages.append(StageResult(stage="email", status="error", reason=error))
        mark_status(preferences, "email", stages[-1].status, email_count, email_requests, stages[-1].reason)
    else:
        stages.append(StageResult(stage="email", status="skipped", reason="disabled in configuration"))
    summary = rebuild_from_authoritative_sources(
        preferences, combined_stats, headhunter_raw=raw_for_rebuild, include_seen=include_seen
    )
    # A failed publication must not trip the one-successful-run-per-day guard.
    for source, raw_records, stats, skipped, outcome in source_results:
        mark_status(
            preferences,
            _source_key(source),
            skipped
            if outcome is FetchOutcome.skipped
            else ("success" if outcome is FetchOutcome.complete else "incomplete"),
            len(raw_records),
            stats.requests_made,
            stats.errors[-1] if stats.errors else skipped,
        )
    _print_summary(summary)
    return stages


@app.command("email-sync")
def email_sync(
    since_days: int = typer.Option(
        30, "--since-days", min=1, max=3650, help="How far back to search the configured mailbox."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Parse messages without writing state or outputs."),
    full_refresh: bool = typer.Option(
        False, "--full-refresh", help="Ignore local email UID/Message-ID state and rebuild email artifacts."
    ),
    include_seen: IncludeSeen = False,
) -> None:
    """Read Gmail job alerts from the configured IMAP mailbox."""
    preferences = _load_or_exit(publishing=not dry_run)
    try:
        result = sync_email_alerts(
            preferences, since_days=since_days, dry_run=dry_run, full_refresh=full_refresh, include_applications=True
        )
    except Exception as exc:
        console.print(f"[red]Email sync failed:[/red] {sanitize_error(exc)}")
        raise typer.Exit(1) from None
    summary = {
        "requests_made": result.stats.requests_made,
        "raw_records_received": result.stats.raw_records_received,
        "normalized_records": 0,
        "duplicates_merged": 0,
        "blocked_count": 0,
        "eligible_count": 0,
        "shortlist_count": 0,
        "warning_count": 0,
        "errors": result.stats.errors,
    }
    if not dry_run:
        summary = rebuild_from_authoritative_sources(preferences, result.stats, include_seen=include_seen)
    _print_summary(summary)
    console.print(
        f"Email candidates: {len(result.candidates)}; LinkedIn manual queue: {result.linkedin_queue_count}; "
        f"processed messages: {result.processed_message_count}; dry-run: {dry_run}"
    )


@app.command("email-applications-sync")
def email_applications_sync(
    dry_run: bool = typer.Option(False, "--dry-run", help="Read matching messages without saving or rebuilding."),
    rescan: bool = typer.Option(
        False, "--rescan", help="Revisit matching messages while preserving application history."
    ),
    include_seen: IncludeSeen = False,
) -> None:
    """Read only target-role subjects from Gmail All Mail and exclude confirmed applications."""
    preferences = _load_or_exit(publishing=not dry_run)
    try:
        result = sync_application_emails(preferences, dry_run=dry_run, rescan=rescan)
    except (StoreError, PublicationError):
        raise
    except Exception as exc:
        # IMAP/parser exceptions may contain mailbox data; report no email text.
        code = str(exc).split(":", 1)[0]
        reason = code if code.startswith("application_") and code.isidentifier() else type(exc).__name__
        console.print(f"[red]Application email sync failed ({reason}); saved history was retained.[/red]")
        raise typer.Exit(1) from None
    if not dry_run:
        summary = rebuild_from_authoritative_sources(
            preferences, BatchStats(errors=result.errors), include_seen=include_seen
        )
        result.unresolved_messages = sum(
            entry.identity is None for entry in load_application_history(preferences).evidence.values()
        )
        _print_summary(summary)
    console.print(
        f"Application emails: matching={result.searched_messages}; read={result.read_messages}; "
        f"new evidence={result.recorded_messages}; unresolved={result.unresolved_messages}; dry-run={dry_run}"
    )
    if result.errors:
        console.print("[red]Application email sync incomplete; failed messages will be retried.[/red]")
        raise typer.Exit(1)


@app.command("application-record")
def application_record(
    urls: list[str] = typer.Argument(help="HH or LinkedIn vacancy URLs you confirm you already applied to."),
    include_seen: IncludeSeen = False,
) -> None:
    """Record user-confirmed applications and rebuild locally, without contacting any source."""
    parsed = [vacancy_url(canonical_url(url) or "") for url in urls]
    if not all(parsed):
        console.print("[red]Each application must have a valid HeadHunter or LinkedIn vacancy URL.[/red]")
        raise typer.Exit(1)
    preferences = _load_or_exit(publishing=True)
    snapshot = load_history_snapshot(preferences)
    _, vacancies, _ = prepare_authoritative_vacancies(preferences, snapshot=snapshot)
    history = snapshot.applications
    for source, job_id, url in parsed:
        identity = NormalizedVacancy(
            source=source,
            source_id=job_id,
            source_ids={source: [job_id]},
            source_url=url,
            source_urls=[url],
            apply_url=url,
            title="User-confirmed application",
            normalized_title="user confirmed application",
            fetched_at=datetime.now(UTC),
        )
        identity = next((v for v in vacancies if vacancies_match(v, identity)), identity)
        key = f"user:{source}:{job_id}"
        if key not in history.evidence:
            history.evidence[key] = ApplicationEvidence(
                title=identity.title,
                company=identity.company,
                identity=identity,
                evidence_source="user",
                match_method="job_link",
            )
    paths = output_paths(preferences)
    publish_files(
        paths["dir"],
        {
            paths["application_history"]: json_bytes(history.model_dump(mode="json")),
            paths["applications"]: application_history_markdown(history).encode("utf-8"),
        },
    )
    _print_summary(rebuild_from_authoritative_sources(preferences, include_seen=include_seen))


@app.command("capture-server")
def capture_server() -> None:
    """Run the local browser-extension capture receiver."""
    run_capture_server(host="127.0.0.1", port=8765)


@app.command("sources")
def sources_command() -> None:
    """Show source configuration, credentials, and last run status."""
    preferences = _load_or_exit()
    statuses = load_statuses(preferences)
    write_statuses(preferences, statuses)
    table = Table(title="Sources")
    table.add_column("Source", no_wrap=True)
    table.add_column("Enabled", no_wrap=True)
    table.add_column("Mode", no_wrap=True)
    table.add_column("Credentials", no_wrap=True)
    table.add_column("Last success")
    table.add_column("Last error")
    table.add_column("Status")
    table.add_column("Priority", no_wrap=True)
    table.add_column("Raw", no_wrap=True)
    table.add_column("Cards", no_wrap=True)
    table.add_column("Opened", no_wrap=True)
    table.add_column("Main", no_wrap=True)
    table.add_column("Review", no_wrap=True)
    for status in statuses.values():
        table.add_row(
            status.source,
            str(status.enabled),
            status.mode,
            status.credential_status,
            status.last_successful_run or "n/a",
            status.last_error or "n/a",
            status.status,
            status.priority,
            str(status.raw_count),
            str(status.card_prefilter_count),
            str(status.opened_vacancy_count),
            str(status.shortlist_count),
            str(status.manual_review_count),
        )
    console.print(table)


@app.command("linkedin-queue")
def linkedin_queue(
    status: bool = typer.Option(False, "--status", help="Show LinkedIn queue counts by status."),
    next_item: bool = typer.Option(False, "--next", help="Show the next pending LinkedIn URL."),
    open_item: bool = typer.Option(
        False, "--open", help="Open the next pending LinkedIn URL in the default browser. Requires --next."
    ),
    list_items: bool = typer.Option(False, "--list", help="List LinkedIn queue candidates."),
    pending_only: bool = typer.Option(False, "--pending-only", help="Only list pending manual-capture candidates."),
    select: str | None = typer.Option(None, "--select", help="Show one candidate by queue ID or LinkedIn job ID."),
) -> None:
    """Inspect LinkedIn email candidates awaiting browser capture."""
    preferences = _load_or_exit()
    try:
        candidates = load_queue(preferences)
        validate_linkedin_queue(candidates)
    except LinkedInQueueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    if open_item and not next_item:
        console.print("[red]--open is only supported together with --next.[/red]")
        raise typer.Exit(1)
    if pending_only and not any([status, next_item, list_items, select]):
        list_items = True
    if status or not any([next_item, list_items, select]):
        _print_linkedin_queue_status(candidates)
    if next_item:
        pending = pending_linkedin_candidates(candidates)
        if not pending:
            console.print("No pending LinkedIn candidates.")
        else:
            _print_linkedin_candidate(*pending[0])
            if open_item:
                try:
                    result = open_next_pending(preferences)
                except LinkedInQueueError as exc:
                    console.print(f"[red]{exc}[/red]")
                    raise typer.Exit(1) from exc
                if result.get("opened"):
                    console.print(f"Opened {result.get('url')}.", markup=False)
                else:
                    error = result.get("error")
                    if error:
                        console.print(f"[yellow]Could not open {result.get('url')}: {error}[/yellow]", markup=False)
                    else:
                        console.print("No pending LinkedIn candidates.")
    if select:
        selected = select_candidate(candidates, select)
        if selected is None:
            console.print(f"[red]No LinkedIn queue candidate found for {select!r}.[/red]")
            raise typer.Exit(1)
        _print_linkedin_candidate(*selected)
    if list_items:
        items = (
            pending_linkedin_candidates(candidates)
            if pending_only
            else [
                (index, item)
                for index, item in enumerate(candidates, start=1)
                if isinstance(item, dict) and item.get("source") == "linkedin"
            ]
        )
        if not items:
            console.print("No LinkedIn candidates found.")
        for index, item in items:
            _print_linkedin_candidate(index, item)


@app.command("linkedin-fetch")
def linkedin_fetch(
    login: bool = typer.Option(
        False, "--login", help="Open dedicated headed Chromium profile for manual LinkedIn login."
    ),
    limit: int | None = typer.Option(
        5, "--limit", min=1, max=1000, help="Maximum pending LinkedIn candidates to process."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Open and extract without writing queue/import/shortlist files."
    ),
    pause_seconds: float | None = typer.Option(
        None,
        "--pause-seconds",
        min=5.0,
        max=20.0,
        help="Optional safe fixed delay; omit to choose a different 5-20 second delay after each LinkedIn page.",
    ),
    location_prefilter: bool = typer.Option(
        False,
        "--location-prefilter",
        help="Reject only explicit non-Tbilisi onsite/hybrid locations from queue metadata before navigation.",
    ),
    prioritize: bool = typer.Option(
        False,
        "--prioritize",
        help="Prioritize Tbilisi/remote and stronger titles while keeping EMEA ambiguous.",
    ),
    shortlist_size: int | None = typer.Option(None, "--shortlist-size", "-n", min=1, max=500),
    recheck_shortlist: bool = typer.Option(
        False,
        "--recheck-shortlist",
        help="Open current LinkedIn shortlist candidates and exclude vacancies no longer accepting applications.",
    ),
    recheck_all_saved: bool = typer.Option(
        False,
        "--recheck-all-saved",
        help="With --recheck-shortlist, include saved candidates of any age; --since-days still limits the queue.",
    ),
    since_days: int | None = typer.Option(
        None,
        "--since-days",
        min=1,
        max=90,
        help="Process this date window; undated records qualify. Rechecks follow it unless --recheck-all-saved.",
    ),
    include_seen: IncludeSeen = False,
) -> StageResult:
    """Fetch queued LinkedIn vacancies through a dedicated Playwright browser profile."""
    if login:
        run_login()
        console.print("LinkedIn login window closed. Cookies remain only in the dedicated local browser profile.")
        return StageResult(stage="linkedin", status="success")
    preferences = _load_or_exit(shortlist_size, publishing=not dry_run)
    if not preferences.sources.linkedin.enabled:
        console.print("LinkedIn skipped: disabled in configuration.")
        return StageResult(stage="linkedin", status="skipped", reason="disabled in configuration")
    try:
        stats = fetch_pending_linkedin(
            preferences,
            limit=limit,
            dry_run=dry_run,
            pause_seconds=pause_seconds,
            location_prefilter=location_prefilter,
            prioritize=prioritize,
            pending_since_days=since_days,
            recheck_shortlist_size=preferences.run.shortlist_size if recheck_shortlist else 0,
            recheck_since_days=None if recheck_all_saved else since_days,
            include_seen=include_seen,
        )
    except LinkedInStopRun as exc:
        if isinstance(exc.__cause__, OSError):
            raise PublicationError("LinkedIn protective stop state could not be saved; run stopped.") from None
        console.print(f"[red]LinkedIn fetch stopped:[/red] {sanitize_error(exc)}")
        raise SourceStageExit("linkedin", str(exc)) from exc
    except LinkedInFetchError as exc:
        console.print(f"[red]LinkedIn fetch failed:[/red] {sanitize_error(exc)}")
        raise SourceStageExit("linkedin", str(exc)) from exc
    console.print(
        f"LinkedIn fetch: opened={stats['opened']} imported={stats['imported']} "
        f"title_prefilter_rejected={stats['title_prefilter_rejected']} "
        f"location_prefilter_rejected={stats['location_prefilter_rejected']} expired={stats['expired']} "
        f"extraction_failed={stats['extraction_failed']} rechecked={stats['rechecked']} "
        f"recheck_expired={stats['recheck_expired']} recheck_failed={stats['recheck_failed']} "
        f"pending_outside_window={stats['pending_outside_window']} dry_run={dry_run}"
    )
    metrics = {key: value for key, value in stats.items() if type(value) is int}
    if stats.get("errors") or stats["extraction_failed"] or stats["recheck_failed"]:
        reason = (
            "; ".join(sanitize_error(error) for error in stats.get("errors", []))
            or "incomplete LinkedIn extraction/recheck"
        )
        console.print(f"[red]LinkedIn stage incomplete:[/red] {reason}")
        error = SourceStageExit("linkedin", reason)
        error.result.metrics = metrics
        raise error
    return StageResult(stage="linkedin", status="success", metrics=metrics)


@app.command("telegram-login")
def telegram_login_command(
    qr: bool = typer.Option(
        False,
        "--qr",
        help="Use local terminal QR login from an already-authorized Telegram client.",
    ),
) -> None:
    """Authorize the local read-only Telegram user session."""
    preferences = _load_or_exit()
    try:
        status = asyncio.run(telegram_login(preferences, qr=qr))
    except TelegramConnectionError as exc:
        console.print(f"[red]Telegram connection failed:[/red] {sanitize_error(exc)}")
        raise typer.Exit(1) from None
    except TelegramError as exc:
        console.print(f"[red]Telegram login failed:[/red] {sanitize_error(exc)}")
        raise typer.Exit(1) from None
    if status == "already_authorized":
        console.print("Telegram session is already authorized. No credential values were displayed.")
    else:
        console.print("Telegram session authorized and stored locally with restricted permissions.")


@app.command("telegram-fetch")
def telegram_fetch(
    since_days: int = typer.Option(
        3, "--since-days", min=1, max=90, help="Initial history window; checkpoints take precedence on later runs."
    ),
    limit: int | None = typer.Option(
        None, "--limit", min=1, max=10000, help="Dry-run-only maximum messages to read across the allowlist."
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Read and parse without importing, checkpointing, rebuilding, or updating source status.",
    ),
    all_history: bool = typer.Option(
        False,
        "--all-history",
        help="With --dry-run and --limit, select the newest messages across the allowlist without a day cutoff.",
    ),
    show_targets: bool = typer.Option(
        False,
        "--show-targets",
        help="Print eligible target vacancies in the shared shortlist score/date order.",
    ),
    export_shortlist_preview: bool = typer.Option(
        False,
        "--export-shortlist",
        help="With --dry-run, write only the eligible Telegram preview to output/shortlist_tg.md.",
    ),
    export_channel_check: bool = typer.Option(
        False,
        "--export-channel-check",
        help="With --dry-run, export one count-ranked shortlist per channel for the full --since-days window.",
    ),
    shortlist_size: int | None = typer.Option(None, "--shortlist-size", "-n", min=1, max=500),
    include_seen: IncludeSeen = False,
) -> StageResult:
    """Read allowlisted joined Telegram sources through the user API."""
    if limit is not None and not dry_run:
        console.print("[red]--limit requires --dry-run so a partial history cannot advance checkpoints.[/red]")
        raise typer.Exit(1)
    if all_history and (not dry_run or limit is None):
        console.print("[red]--all-history requires both --dry-run and --limit.[/red]")
        raise typer.Exit(1)
    if show_targets and not dry_run:
        console.print("[red]--show-targets requires --dry-run.[/red]")
        raise typer.Exit(1)
    if export_shortlist_preview and not dry_run:
        console.print("[red]--export-shortlist requires --dry-run.[/red]")
        raise typer.Exit(1)
    if export_channel_check and not dry_run:
        console.print("[red]--export-channel-check requires --dry-run.[/red]")
        raise typer.Exit(1)
    preferences = _load_or_exit(shortlist_size, publishing=not dry_run)
    if not preferences.sources.telegram.enabled:
        console.print("Telegram skipped: disabled in configuration.")
        return StageResult(stage="telegram", status="skipped", reason="disabled in configuration")
    try:
        result = asyncio.run(
            fetch_telegram(
                preferences,
                since_days=since_days,
                limit=limit,
                dry_run=dry_run,
                all_history=all_history,
                ignore_checkpoints=export_channel_check,
                include_seen=include_seen,
            )
        )
    except TelegramError as exc:
        console.print(f"[red]Telegram fetch failed:[/red] {sanitize_error(exc)}")
        raise SourceStageExit("telegram", str(exc)) from None
    _print_telegram_fetch(result)
    if show_targets:
        _print_telegram_targets(result.eligible_targets)
    if export_shortlist_preview:
        path = output_paths(preferences)["telegram_shortlist"]
        count = export_shortlist(result.eligible_targets, len(result.eligible_targets), path, include_seen=include_seen)
        console.print(f"Telegram preview shortlist: {count} records written to {path}.")
    if export_channel_check:
        directory = output_paths(preferences)["dir"] / (
            f"telegram_channel_check_{datetime.now().astimezone():%Y%m%dT%H%M%S}_{since_days}d"
        )
        vacancies_by_channel = {
            source: result.eligible_targets_by_source.get(source, []) for source in result.source_reports
        }
        channel_errors = {source: report.error for source, report in result.source_reports.items()}
        exported = export_channel_shortlists(vacancies_by_channel, channel_errors, directory, include_seen=include_seen)
        console.print(f"Telegram channel check: {len(exported)} channel files written to {directory}.")
    if not dry_run:
        status = "success" if not result.errors else "partial"
        mark_status(
            preferences,
            "telegram",
            status,
            result.imported_records,
            sum(1 for report in result.source_reports.values() if report.error is None),
            result.errors[-1] if result.errors else None,
            role_relevant_count=sum(report.target_role_matches for report in result.source_reports.values()),
            shortlist_count=int((result.summary or {}).get("shortlist_count", 0)),
        )
    if result.errors:
        return StageResult(
            stage="telegram", status="error", reason="; ".join(sanitize_error(error) for error in result.errors)
        )
    return StageResult(stage="telegram", status="success")


@app.command("telegram-audit")
def telegram_audit(
    since_days: int = typer.Option(
        3, "--since-days", min=1, max=30, help="Current audit window; the preceding equal window is also checked."
    ),
) -> None:
    """Report source yield, cross-source containment, and conservative removal evidence."""
    preferences = _load_or_exit()
    try:
        result = asyncio.run(audit_telegram(preferences, since_days=since_days))
    except TelegramError as exc:
        console.print(f"[red]Telegram audit failed:[/red] {sanitize_error(exc)}")
        raise typer.Exit(1) from None
    _print_telegram_audit(result)


@app.command("import-manual")
def import_manual(
    source: Annotated[str, typer.Option(help="linkedin")],
    url: Annotated[str, typer.Option(help="Original vacancy URL; never fetched")],
    file: Annotated[Path, typer.Option(help="Local text file provided by the user")],
    title: Annotated[str | None, typer.Option(help="Explicit vacancy title")] = None,
    company: Annotated[str | None, typer.Option(help="Explicit company name")] = None,
    language: Annotated[str | None, typer.Option(help="Explicit language code")] = None,
    include_seen: IncludeSeen = False,
) -> None:
    """Import user-provided vacancy text without fetching the URL."""
    if source != "linkedin":
        console.print("[red]Manual source must be linkedin; other sources are not supported.[/red]")
        raise typer.Exit(1)
    preferences = _load_or_exit(publishing=True)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        console.print(f"[red]Could not read manual import file:[/red] {exc}")
        raise typer.Exit(1) from exc
    raw = {
        "query": "manual_import",
        "record": {
            "__source": source,
            "manual_source": source,
            "url": url,
            "text": text,
            "title": title or _infer_title(text),
            "company": company or _infer_company(text),
            "language": language,
        },
    }
    paths = output_paths(preferences)
    recover_publication(paths["dir"])
    existing_raw = read_raw_store(paths["manual_imports"], "manual")
    validate_raw_records([raw], "manual")
    if raw not in existing_raw:
        existing_raw.append(raw)
        write_json(paths["manual_imports"], existing_raw)
    summary = rebuild_from_authoritative_sources(
        preferences, BatchStats(raw_records_received=1), include_seen=include_seen
    )
    _print_summary(summary)


@app.command("lp-fetch")
def linkedin_posts_fetch(
    since_days: int = typer.Option(7, "--since-days", min=1, max=90),
    shortlist_size: int | None = typer.Option(None, "--shortlist-size", "-n", min=1, max=500),
) -> StageResult:
    """Collect bounded LinkedIn Posts. Use qf WINDOW lp SIZE for final publication."""
    prefs = _load_or_exit(shortlist_size, publishing=True)
    if not prefs.sources.linkedin_posts.enabled:
        return StageResult(stage="linkedin_posts", status="skipped", reason="disabled in configuration")
    try:
        stats = fetch_posts(prefs, since_days)
    except LinkedInFetchError as exc:
        mark_status(prefs, "linkedin_posts", "error", error=str(exc))
        console.print(f"[red]LinkedIn Posts stopped[/red] {sanitize_error(exc)}")
        raise SourceStageExit("linkedin_posts", str(exc)) from exc
    console.print("LinkedIn Posts", stats)
    partial = stats["errors"] or stats["unknown_date"]
    mark_status(
        prefs,
        "linkedin_posts",
        "error" if partial else "success",
        records=stats["complete"],
        requests_made=stats.get("requests", stats["queries"] + stats["opened"]),
        opened_vacancy_count=stats["opened"],
        error="incomplete post evidence" if partial else None,
    )
    if partial:
        error = SourceStageExit("linkedin_posts", "incomplete post text, date or availability")
        error.result.metrics = stats
        raise error
    return StageResult(stage="linkedin_posts", status="success", metrics=stats)


@app.command("lp-import")
def lp_import(path: Path = typer.Argument(exists=True, dir_okay=False)):
    """Ingest a local JSONL file of typed post observations. No network or delivery."""
    prefs = _load_or_exit(publishing=True)
    try:
        count = import_observations(prefs, path)
    except StoreError:
        raise
    except (ValueError, OSError):
        console.print("Invalid or unreadable post observations. Nothing imported.")
        raise typer.Exit(1) from None
    console.print(f"LinkedIn Posts observations added: {count}")


@app.command("lp-review-export")
def lp_review_export(limit: int = typer.Option(5, "--limit", min=1, max=50)):
    """Write pending masked LP cases with instructions and JSON schema. No model call."""
    prefs = _load_or_exit(publishing=True)
    paths = output_paths(prefs)
    batch = prepare_posts(prefs)
    cases = batch.pending[:limit]
    data = "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases)
    publish_files(
        paths["dir"],
        {
            paths["lp_exchange"]: data.encode(),
            paths["lp_schema"]: json_bytes(SCHEMA),
            paths["lp_instructions"]: INSTRUCTION.encode(),
        },
        expected_digests={paths["lp_store"]: batch.digest},
    )
    console.print(f"Exported {len(cases)} of {len(batch.pending)} masked LP cases.")


@app.command("lp-review-import")
def lp_review_import(
    path: Path = typer.Argument(exists=True, dir_okay=False),
    manual: bool = typer.Option(False, "--manual", help="Confirm against the original and record human review."),
):
    """Validate a JSONL reply and resume from the next unresolved case. No delivery."""
    prefs = _load_or_exit(publishing=True)
    try:
        count = import_answers(prefs, path, manual)
    except StoreError:
        raise
    except (ValueError, OSError):
        console.print("Invalid, conflicting, unsafe or stale review. Nothing imported.")
        raise typer.Exit(1) from None
    console.print(f"LP assessments added: {count}")


@app.command("qf")
def quick_fetch(
    ctx: typer.Context,
    window: QuickWindow = typer.Argument(help="Lookback: 1d, 2d, 3d, 1w, 10d, 2w, 3w, or 1m."),
    source: QuickSource = typer.Argument(
        help="all includes hh/email, lj (Jobs), lp (Posts), tg. li deprecated. See combined_shortlist.md."
    ),
    shortlist_size: int = typer.Argument(min=1, max=500, help="Maximum shortlist entries."),
    force: bool = typer.Option(False, "--force", help="Allow another successful HeadHunter fetch today."),
    include_seen: IncludeSeen = False,
) -> None:
    """Refresh sources and publish the canonical shortlist of this run.

    With all, independent sources continue after a source error or protective stop;
    valid saved records remain available. Stage results are printed and saved in
    run_summary.json; partial failure exits 1 after final publication. Ctrl+C stops
    everything. Storage/publication failures stop unsafe rebuilding.
    """
    if source is QuickSource.legacy_linkedin:
        typer.echo("Deprecated source 'li'. Use 'lj' for LinkedIn Jobs.", err=True)
        source = QuickSource.linkedin
    fetch_window = window.fetch_window
    linkedin_stopped = False

    stages: list[StageResult] = []

    def run_stage(name, callback, **kwargs):
        nonlocal linkedin_stopped
        try:
            with defer_shortlist_publication():
                result = ctx.invoke(callback, **kwargs)
        except SourceStageExit as exc:
            stages.append(exc.result)
            if isinstance(exc.__cause__, LinkedInStopRun):
                linkedin_stopped = True
        except LinkedInStopRun as exc:
            linkedin_stopped = True
            stages.append(StageResult(stage=name, status="error", reason=sanitize_error(exc)))
        except (StoreError, PublicationError, OSError, ValidationError, json.JSONDecodeError):
            console.print(f"[red]{name}: storage/publication failure; qf stopped before final shortlist.[/red]")
            raise
        except (typer.Abort, typer.Exit):
            # A user abort or an unclassified CLI exit is not a recoverable source error.
            raise
        except Exception as exc:
            stages.append(StageResult(stage=name, status="error", reason=sanitize_error(exc)))
            console.print(f"[red]{name} failed:[/red] {sanitize_error(exc)}")
        else:
            outcomes = result if isinstance(result, list) else [result or StageResult(stage=name, status="success")]
            stages.extend(outcomes)
            if name == "linkedin" and any(
                stage.status == "error" and stage.reason in STOP_REASONS for stage in outcomes
            ):
                linkedin_stopped = True

    if source is QuickSource.all:
        run_stage("headhunter/email", fetch_all, force=force, shortlist_size=shortlist_size, last=fetch_window)
    elif source is QuickSource.headhunter:
        run_stage(
            "headhunter",
            fetch,
            source="headhunter",
            force=force,
            shortlist_size=shortlist_size,
            last=fetch_window,
        )
    if source in {QuickSource.all, QuickSource.linkedin}:
        console.print("LinkedIn will process all pending queue items inside the requested lookback window.")
        run_stage(
            "linkedin",
            linkedin_fetch,
            login=False,
            limit=None,
            dry_run=False,
            pause_seconds=None,
            location_prefilter=False,
            prioritize=False,
            shortlist_size=shortlist_size,
            recheck_shortlist=True,
            recheck_all_saved=False,
            include_seen=include_seen,
            since_days=window.days,
        )
    if source in {QuickSource.all, QuickSource.linkedin_posts}:
        if linkedin_stopped:
            stages.append(StageResult(stage="linkedin_posts", status="skipped", reason="LinkedIn protective stop"))
        else:
            run_stage("linkedin_posts", linkedin_posts_fetch, since_days=window.days, shortlist_size=shortlist_size)
    if source in {QuickSource.all, QuickSource.telegram}:
        run_stage(
            "telegram",
            telegram_fetch,
            since_days=window.days,
            limit=None,
            dry_run=False,
            all_history=False,
            show_targets=False,
            export_shortlist_preview=False,
            export_channel_check=False,
            shortlist_size=shortlist_size,
        )
    shortlist_source = (
        None
        if source is QuickSource.all
        else {
            QuickSource.headhunter: "headhunter",
            QuickSource.linkedin: "linkedin",
            QuickSource.linkedin_posts: "linkedin_posts",
            QuickSource.telegram: "telegram",
        }[source]
    )
    ctx.meta["qf_stages"] = stages
    try:
        ctx.invoke(
            shortlist,
            ctx=ctx,
            source=shortlist_source,
            size=shortlist_size,
            since_days=window.days,
            include_seen=include_seen,
        )
    finally:
        ctx.meta.pop("qf_stages", None)
    table = Table(title="qf stages")
    for column in ("Stage", "Status", "Reason"):
        table.add_column(column)
    for stage in stages:
        table.add_row(stage.stage, stage.status, stage.reason or "")
    table.add_row("shortlist", "success", "published from valid authoritative stores")
    console.print(table)
    partial = any(stage.status == "error" for stage in stages)
    console.print("qf: partial failure (exit 1)." if partial else "qf: success.")
    if partial:
        raise typer.Exit(1)


def qf_app() -> None:
    """Expose quick fetch as a standalone console command."""
    try:
        typer.run(quick_fetch)
    except (StoreError, PublicationError) as exc:
        console.print(f"[red]Storage error:[/red] {exc}")
        raise SystemExit(1) from None


@app.command()
def shortlist(
    source: str | None = typer.Option(
        None, "--source", help="Optional view: headhunter (hh), linkedin (lj), linkedin_posts (lp), telegram (tg)."
    ),
    size: int | None = typer.Option(None, "--size", "-n", min=1, max=500, help="Shortlist entries for this run."),
    since_days: int | None = typer.Option(
        None, "--since-days", min=1, max=90, help="Exclude source records older than this many days."
    ),
    ctx: typer.Context = None,
    include_seen: IncludeSeen = False,
) -> None:
    """Publish combined_shortlist.md for this run from valid authoritative stores.

    By default use all saved sources, including previous successful imports.
    --source limits the canonical shortlist; shortlist_hh/li/lp/tg.md are source views.
    """
    preferences = _load_or_exit(size, publishing=True)
    source_key = _short_source_key(source) if source is not None else None
    if source_key is not None and source_key not in {"headhunter", "linkedin", "linkedin_posts", "telegram"}:
        console.print(
            "[red]--source supports headhunter (hh), linkedin (lj), linkedin_posts (lp), telegram (tg).[/red]"
        )
        raise typer.Exit(1)
    published_since = datetime.now(UTC) - timedelta(days=since_days) if since_days is not None else None
    linkedin_email_since = published_since if ctx is not None and "qf_stages" in ctx.meta else None
    if linkedin_email_since is not None and source_key == "linkedin":
        published_since = None
    stages = ctx.meta.get("qf_stages", []) if ctx is not None else []
    stats = BatchStats(
        stages=stages, errors=[f"{stage.stage}: {stage.reason}" for stage in stages if stage.status == "error"]
    )
    summary = rebuild_from_authoritative_sources(
        preferences,
        stats,
        shortlist_source=source_key,
        published_since=published_since,
        linkedin_email_since=linkedin_email_since,
        include_seen=include_seen,
    )
    _print_summary(summary)
    if source_key is not None:
        count = summary["shortlist_count"]
        report = output_paths(preferences)["combined_shortlist"]
        console.print(f"{source_key.title()}-only shortlist: {count} records written to {report}.")


@app.command("recover-output")
def recover_output() -> None:
    """Finish an interrupted local publication without fetching any vacancies."""
    preferences = _load_or_exit()
    recovered = recover_publication(output_paths(preferences)["dir"])
    console.print("Output publication recovered." if recovered else "No unfinished output publication.")


@app.command("shortlist-deduplicated")
def shortlist_deduplicated(
    size: int | None = typer.Option(None, "--size", "-n", min=1, max=500, help="Maximum new shortlist entries."),
    include_seen: IncludeSeen = False,
) -> None:
    """Publish a ranked shortlist using the cumulative delivery history."""
    preferences = _load_or_exit(size, publishing=True)
    snapshot = load_history_snapshot(preferences)
    _, vacancies, _ = prepare_authoritative_vacancies(preferences, compare_history=False, snapshot=snapshot)
    count = export_deduplicated_shortlist(
        vacancies,
        preferences,
        include_seen=include_seen,
        history=snapshot.shortlist,
        prepared_applications=snapshot.applications,
    )
    console.print(
        f"Deduplicated shortlist: {count} records written to {output_paths(preferences)['deduplicated_shortlist']}."
    )


def _load_or_exit(shortlist_size: int | None = None, *, publishing: bool = False):
    try:
        preferences = load_preferences()
    except ConfigLoadError as exc:
        console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(1) from exc
    if publishing:
        paths = output_paths(preferences)
        recover_publication(paths["dir"], preserve_delivery=paths["shortlist_history"])
    if shortlist_size is None:
        return preferences
    return preferences.model_copy(update={"run": preferences.run.model_copy(update={"shortlist_size": shortlist_size})})


def _short_source_key(source: str) -> str:
    key = _source_key(source)
    if key == "li":
        typer.echo("Deprecated source 'li'. Use 'lj' for LinkedIn Jobs.", err=True)
    return {"hh": "headhunter", "li": "linkedin", "lj": "linkedin", "lp": "linkedin_posts", "tg": "telegram"}.get(
        key, key
    )


def _tag_email_errors(errors: list[object]) -> list[str]:
    return [
        sanitized if sanitized.startswith("email ") else f"email request=imap_sync: {sanitized}"
        for error in errors
        if (sanitized := sanitize_error(error))
    ]


def _fetch_source(
    preferences, source: str, force: bool, since_days: int | None = None
) -> tuple[list[dict], BatchStats, str | None]:
    source = _short_source_key(source)
    if source == "linkedin_posts":
        return [], BatchStats(errors=["Use qf WINDOW lp SIZE or lp-import."]), "explicit_posts"
    if source == "linkedin":
        message = (
            f"{LINKEDIN_EXECUTION_MODE}: use `uv run python -m job_assistant capture-server` "
            "with the Chromium extension, or explicitly run "
            "`uv run python -m job_assistant linkedin-fetch`; Playwright never starts through `fetch` or `fetch-all`"
        )
        return [], BatchStats(errors=[message]), LINKEDIN_EXECUTION_MODE
    if source == "telegram":
        mode = "explicit_read_only_allowlist"
        message = (
            "use `uv run python -m job_assistant telegram-fetch`; Telegram never starts through `fetch` or `fetch-all`"
        )
        return [], BatchStats(errors=[message]), mode
    if source != "headhunter":
        console.print("[red]This source is no longer supported by fetch.[/red]")
        raise typer.Exit(1)
    config = preferences.sources.headhunter
    if not config.enabled:
        return [], BatchStats(), "disabled"
    if not any(sample.enabled for sample in config.samples):
        return [], BatchStats(), "skipped_empty_configuration"
    statuses = load_statuses(preferences)
    status = statuses[source]
    if status.credential_status == "missing":
        return [], BatchStats(errors=["disabled_missing_credentials"]), "disabled_missing_credentials"
    if status.credential_status == "authentication_missing":
        return [], BatchStats(errors=["authentication_missing"]), "authentication_missing"
    if already_succeeded_today(status) and not force:
        return [], BatchStats(), "already_successful_today"
    if force:
        console.print(
            f"[yellow]Warning: --force bypasses the one-successful-fetch-per-day guard for {source}.[/yellow]"
        )
    connector = HeadHunterConnector(preferences, since_days=since_days)
    raw, stats = connector.fetch()
    return raw, stats, None


def _fetch_all_sources() -> list[str]:
    return ["headhunter"]


def _source_key(source: str) -> str:
    return source.strip().lower().replace("-", "_")


def _infer_title(text: str) -> str:
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned[:120]
    return "Manual import vacancy"


def _infer_company(text: str) -> str | None:
    for line in text.splitlines()[1:5]:
        cleaned = line.strip()
        if cleaned:
            return cleaned[:120]
    return None
