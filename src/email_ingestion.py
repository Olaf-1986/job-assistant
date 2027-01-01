from __future__ import annotations

import hashlib
import imaplib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.message import Message
from email.policy import default
from html import unescape
from typing import Any, Callable

from . import application_email
from .config import Preferences
from .connectors.headhunter import HeadHunterBatchStats, HeadHunterConnector
from .headhunter_state import is_complete_hh_detail, observed_hh_detail
from .linkedin_queue import PENDING_STATUS, load_queue, pending_linkedin_candidates
from .mail import (
    MailSessionError,
    bad_status,
    extract_fetch_bytes,
    extract_urls,
    get_message_id,
    imap_session,
    load_email_settings,
    message_received_at,
    parse_search_uids,
    part_text,
    vacancy_url,
)
from .models import BatchStats, RawRecord, with_raw_source
from .paths import output_paths
from .persistence import merge_headhunter_raw, read_headhunter_raw
from .publication import PublicationError, json_bytes, publish_files, recover_publication
from .raw_store import StoreError
from .utils import canonical_url, normalize_space, read_json_strict


@dataclass
class EmailSyncResult:
    candidates: list[dict[str, Any]]
    headhunter_raw: list[RawRecord]
    linkedin_queue_count: int
    processed_message_count: int
    stats: BatchStats
    dry_run: bool = False
    application_messages_count: int = 0


def sync_email_alerts(
    preferences: Preferences,
    since_days: int,
    dry_run: bool = False,
    full_refresh: bool = False,
    imap_factory: Callable[..., Any] = imaplib.IMAP4_SSL,
    hh_lookup: Callable[[str], tuple[dict[str, Any] | None, BatchStats]] | None = None,
    include_applications: bool = False,
    *,
    headhunter_snapshot: list[RawRecord] | None = None,
    hh_access_blocked: bool = False,
) -> EmailSyncResult:
    """Collect alerts and publish their checkpoint with the work it acknowledges."""
    if not dry_run:
        recover_publication(output_paths(preferences)["dir"])
    stats = BatchStats()
    application_messages_count = 0
    if include_applications:
        try:
            application_result = application_email.sync_application_emails(
                preferences, dry_run=dry_run, imap_factory=imap_factory
            )
        except (application_email.ApplicationEmailError, MailSessionError) as exc:
            stats.errors.append(f"application check: {exc}")
        except OSError:
            # The IMAP boundary already classified transport failures. Do not
            # run a later publication over a failed application-history write.
            raise PublicationError("Cannot access application state; check local storage before continuing.") from None
        else:
            application_messages_count = application_result.recorded_messages
            stats.errors.extend(application_result.errors)
    settings = load_email_settings()
    state = _load_state(preferences)
    existing_candidates = _load_candidates(preferences)
    candidates_by_key = {_candidate_key(item): item for item in existing_candidates}
    # Legacy checkpoints have no trustworthy account or message numbering epoch.
    # Keep the candidate ledger and re-read the requested window on first use.
    checkpoints = state.setdefault("mailbox_checkpoints", {})
    scope = hashlib.sha256(
        json_bytes(
            [
                settings["host"].lower(),
                settings["port"],
                settings["user"],
                settings["mailbox"],
            ]
        )
    ).hexdigest()
    processed_count = 0
    with imap_session(settings, imap_factory) as client:
        status, _ = client.select(settings["mailbox"], readonly=True)
        if bad_status(status):
            raise RuntimeError(
                f"email_select_failed: could not open configured mailbox {settings['mailbox']!r} read-only"
            )
        _, validity = client.response("UIDVALIDITY")
        if not validity or not isinstance(validity[0], bytes) or not validity[0].isdigit():
            raise RuntimeError("email_uidvalidity_missing: safe incremental alert sync is unavailable")
        epoch = validity[0].decode("ascii")
        checkpoint = checkpoints.get(scope, {})
        if checkpoint.get("uidvalidity") != epoch:
            checkpoint = {}
        processed_uids = set(checkpoint.get("processed_uids", []))
        processed_message_ids = set(checkpoint.get("processed_message_ids", []))
        since = (datetime.now(UTC) - timedelta(days=since_days)).strftime("%d-%b-%Y")
        status, data = client.uid("SEARCH", None, "SINCE", since)
        if bad_status(status):
            raise RuntimeError("email_search_failed: IMAP UID SEARCH failed")
        uids = parse_search_uids(data)
        if any(not uid.isascii() or not uid.isdecimal() for uid in uids):
            raise RuntimeError("email_search_failed: invalid IMAP UID response")
        for uid in uids:
            if not full_refresh and uid in processed_uids:
                continue
            status, payload = client.uid("FETCH", uid, "(BODY.PEEK[])")
            if bad_status(status):
                stats.errors.append(f"email_fetch_failed: uid={uid}")
                continue
            raw_message = extract_fetch_bytes(payload)
            if raw_message is None:
                stats.errors.append(f"email_fetch_failed: empty body for uid={uid}")
                continue
            message = message_from_bytes(raw_message, policy=default)
            message_id = get_message_id(message)
            if not full_refresh and message_id and message_id in processed_message_ids:
                processed_uids.add(uid)
                continue
            processed_count += 1
            for candidate in extract_candidates_from_message(message):
                key = _candidate_key(candidate)
                if key and key not in candidates_by_key:
                    candidates_by_key[key] = candidate
                elif key and candidate["source"] == "linkedin":
                    _merge_linkedin_email_occurrence(candidates_by_key[key], candidate)
                elif full_refresh and key and candidate["source"] == "headhunter":
                    # An explicit rescan refreshes HH details found in this
                    # window, not the dispositions of unrelated LinkedIn jobs.
                    candidates_by_key[key]["status"] = "pending_hh_lookup"
            processed_uids.add(uid)
            if message_id:
                processed_message_ids.add(message_id)
    headhunter_raw = (
        []
        if dry_run
        else _lookup_pending_hh(preferences, candidates_by_key.values(), stats, hh_lookup, hh_access_blocked)
    )
    candidates = sorted(
        candidates_by_key.values(),
        key=lambda item: (str(item.get("received_at") or ""), item["source"], item["external_id"]),
        reverse=True,
    )
    if not dry_run:
        checkpoints[scope] = {
            "uidvalidity": epoch,
            "processed_uids": sorted(processed_uids, key=_uid_sort_key),
            "processed_message_ids": sorted(processed_message_ids),
        }
        try:
            _write_email_outputs(preferences, candidates, state, headhunter_raw, headhunter_snapshot)
        except OSError:
            raise PublicationError(
                "Email output write failed; stop and inspect local state before continuing."
            ) from None
    stats.raw_records_received += len(candidates)
    return EmailSyncResult(
        candidates=candidates,
        headhunter_raw=headhunter_raw,
        linkedin_queue_count=len(pending_linkedin_candidates(candidates)),
        processed_message_count=processed_count,
        stats=stats,
        dry_run=dry_run,
        application_messages_count=application_messages_count,
    )


def _lookup_pending_hh(
    preferences: Preferences,
    candidates: Iterable[dict[str, Any]],
    stats: BatchStats,
    hh_lookup: Callable[[str], tuple[dict[str, Any] | None, BatchStats]] | None,
    access_blocked: bool,
) -> list[RawRecord]:
    # Failed candidates, including legacy rows, are the durable retry queue.
    # Imported candidates stay imported even if a later search replaces the raw store.
    lookup = hh_lookup or HeadHunterConnector(preferences).fetch_vacancy_by_id
    observations: list[RawRecord] = []
    for candidate in candidates:
        if candidate["source"] != "headhunter" or candidate.get("status") not in (
            "pending_hh_lookup",
            "hh_lookup_failed",
        ):
            continue
        if access_blocked:
            stats.errors.append("HeadHunter email detail lookups deferred after an access stop")
            break
        vacancy_id = str(candidate["external_id"])
        detail, lookup_stats = lookup(vacancy_id)
        stats.requests_made += lookup_stats.requests_made
        stats.raw_records_received += lookup_stats.raw_records_received
        stats.errors.extend(lookup_stats.errors)
        if not lookup_stats.complete or lookup_stats.errors or not is_complete_hh_detail(detail, vacancy_id):
            candidate["status"] = "hh_lookup_failed"
            if not lookup_stats.errors:
                stats.errors.append("Incomplete HeadHunter email detail; previous record retained")
            if isinstance(lookup_stats, HeadHunterBatchStats) and lookup_stats.access_blocked:
                break
            continue
        candidate["status"] = "imported"
        observations.append(
            {
                "query": "email_alert",
                "record": with_raw_source(observed_hh_detail(detail, "email"), "headhunter", "email alert"),
            }
        )
    return observations


def extract_candidates_from_message(message: Message) -> list[dict[str, Any]]:
    message_id = get_message_id(message)
    received_at = message_received_at(message)
    subject = str(message.get("subject") or "")
    parts = _message_text_parts(message)
    anchors: dict[str, str] = {}
    texts: list[str] = []
    for content_type, text in parts:
        texts.append(text)
        if content_type == "text/html":
            anchors.update(_html_anchors(text))
    joined = "\n".join(texts)
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw_url in extract_urls(joined):
        parsed = vacancy_url(raw_url)
        if parsed is None:
            continue
        source, external_id, canonical = parsed
        key = (source, external_id)
        if key in seen:
            continue
        seen.add(key)
        metadata_text = _context_for_url(joined, raw_url)
        anchor_title = anchors.get(raw_url) or anchors.get(canonical)
        candidates.append(
            {
                "source": source,
                "external_id": external_id,
                "title": _extract_field(metadata_text, "title") or anchor_title or _subject_title(subject),
                "company": _extract_field(metadata_text, "company"),
                "location": _extract_field(metadata_text, "location"),
                "canonical_url": canonical,
                "received_at": received_at,
                "email_received_at": [received_at],
                "message_id": message_id,
                "status": PENDING_STATUS if source == "linkedin" else "pending_hh_lookup",
            }
        )
    return candidates


def _write_email_outputs(
    preferences: Preferences,
    candidates: list[dict[str, Any]],
    state: dict[str, Any],
    headhunter_raw: list[RawRecord],
    headhunter_snapshot: list[RawRecord] | None,
) -> None:
    paths = output_paths(preferences)
    files = {}
    if headhunter_raw or headhunter_snapshot is not None:
        # Validate even a store that a successful complete snapshot will replace.
        stored = read_headhunter_raw(preferences)
        base = stored if headhunter_snapshot is None else headhunter_snapshot
        files[paths["raw"]] = json_bytes(merge_headhunter_raw(base, headhunter_raw))
    files.update(
        {
            paths["email_candidates"]: json_bytes(candidates),
            paths["linkedin_email_queue"]: _linkedin_queue_markdown(candidates).encode("utf-8"),
            paths["email_state"]: json_bytes(state),
        }
    )
    publish_files(paths["dir"], files)


def _linkedin_queue_markdown(candidates: list[dict[str, Any]]) -> str:
    lines = ["# LinkedIn Email Queue", ""]
    for _, item in pending_linkedin_candidates(candidates):
        title = item.get("title") or "LinkedIn vacancy"
        company = item.get("company") or "Unknown company"
        lines.extend(
            [
                f"## {title} - {company}",
                f"- URL: [{item['canonical_url']}]({item['canonical_url']})",
                f"- Location: {item.get('location') or 'n/a'}",
                f"- Received: {item.get('received_at') or 'n/a'}",
                f"- Status: {item['status']}",
                "",
            ]
        )
    return "\n".join(lines)


def _load_state(preferences: Preferences) -> dict[str, Any]:
    data = _load_email_json(preferences, "email_state", _empty_state())
    checkpoints = data.get("mailbox_checkpoints", {}) if isinstance(data, dict) else None
    if not isinstance(checkpoints, dict) or any(
        not isinstance(entry, dict)
        or not isinstance(entry.get("uidvalidity"), str)
        or any(
            not isinstance(entry.get(key), list) or any(not isinstance(value, str) for value in entry[key])
            for key in ("processed_uids", "processed_message_ids")
        )
        for entry in checkpoints.values()
    ):
        raise StoreError("Invalid email alert checkpoint; saved state was not replaced")
    return data


def _load_candidates(preferences: Preferences) -> list[dict[str, Any]]:
    data = load_queue(preferences)
    keys = [_candidate_key(item) for item in data]
    if None in keys or len(set(keys)) != len(keys):
        raise StoreError("Invalid email alert candidates; saved queue was not replaced")
    return data


def _load_email_json(preferences: Preferences, key: str, default_value: Any) -> Any:
    path = output_paths(preferences)[key]
    try:
        return read_json_strict(path)
    except FileNotFoundError:
        if path.is_symlink():
            raise StoreError(f"Cannot read {key}; restore the original file.") from None
        return default_value
    except (OSError, ValueError):
        raise StoreError(f"Cannot read {key}; saved data was not replaced") from None


def _empty_state() -> dict[str, Any]:
    return {"mailbox_checkpoints": {}}


def _message_text_parts(message: Message) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    if message.is_multipart():
        for part in message.walk():
            if part.is_multipart():
                continue
            content_type = part.get_content_type()
            if content_type in {"text/plain", "text/html"}:
                parts.append((content_type, part_text(part)))
    else:
        content_type = message.get_content_type()
        if content_type in {"text/plain", "text/html"}:
            parts.append((content_type, part_text(message)))
    return parts


def _html_anchors(html: str) -> dict[str, str]:
    anchors: dict[str, str] = {}
    for match in re.finditer(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", html, re.IGNORECASE | re.DOTALL):
        href = unescape(match.group(1))
        text = normalize_space(re.sub(r"<[^>]+>", " ", unescape(match.group(2))))
        if text:
            anchors[href] = text
            parsed = vacancy_url(href)
            if parsed:
                anchors[parsed[2]] = text
    return anchors


def _context_for_url(text: str, raw_url: str) -> str:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if raw_url in line or canonical_url(raw_url) in line:
            return "\n".join(lines[max(0, index - 4) : index + 5])
    return text[:1000]


def _extract_field(text: str, field: str) -> str | None:
    match = re.search(rf"\b{re.escape(field)}\s*:\s*(.+)", text, re.IGNORECASE)
    if not match:
        return None
    value = normalize_space(match.group(1))
    value = re.split(r"\s{2,}|\s+[A-Z][a-z]+:\s+", value, maxsplit=1)[0]
    return value[:300] if value else None


def _subject_title(subject: str) -> str | None:
    cleaned = normalize_space(subject)
    return cleaned[:300] if cleaned else None


def _merge_linkedin_email_occurrence(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Retain every mail date for a repeated LinkedIn URL, not just its first alert."""
    dates = existing.get("email_received_at")
    if not isinstance(dates, list):
        dates = [existing.get("received_at")]
    incoming_dates = incoming.get("email_received_at")
    if not isinstance(incoming_dates, list):
        incoming_dates = [incoming.get("received_at")]
    merged = sorted({value for value in (*dates, *incoming_dates) if isinstance(value, str) and value.strip()})
    if merged:
        existing["email_received_at"] = merged
        existing["received_at"] = max(merged)


def _candidate_key(candidate: dict[str, Any]) -> tuple[str, str] | None:
    source = candidate.get("source")
    external_id = candidate.get("external_id")
    if not source or not external_id:
        return None
    return str(source), str(external_id)


def _uid_sort_key(uid: str) -> tuple[int, str]:
    return (int(uid), uid) if uid.isdigit() else (0, uid)
