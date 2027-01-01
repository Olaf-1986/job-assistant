from __future__ import annotations

import os
import re
import shutil
import subprocess
import webbrowser
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Preferences
from .models import NormalizedVacancy
from .paths import output_paths
from .publication import recover_publication
from .raw_store import StoreError, is_linkedin_manual_record, read_raw_store
from .utils import canonical_url, read_json_strict, write_json

LINKEDIN_CANONICAL_RE = re.compile(r"^https://www\.linkedin\.com/jobs/view/(\d+)$")
PENDING_STATUS = "pending"
LEGACY_PENDING_STATUS = "manual_capture_required"
PENDING_STATUSES = (PENDING_STATUS, LEGACY_PENDING_STATUS)
OPENED_STATUS = "opened"
CAPTURED_STATUS = "captured"
PROCESSED_STATUS = "processed"
FAILED_STATUS = "failed"
EXPIRED_STATUS = "expired"


class LinkedInQueueError(RuntimeError):
    pass


def linkedin_job_id(url: str | None) -> str | None:
    if not url:
        return None
    match = LINKEDIN_CANONICAL_RE.fullmatch(canonical_url(url) or "")
    return match.group(1) if match else None


def canonical_linkedin_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}"


def load_queue(preferences: Preferences) -> list[dict[str, Any]]:
    path = output_paths(preferences)["email_candidates"]
    try:
        data = read_json_strict(path)
    except FileNotFoundError:
        if path.is_symlink():
            raise StoreError("Unreadable email candidate queue; restore the original file.") from None
        return []
    except (OSError, ValueError):
        raise StoreError("Cannot read email candidate queue; file retained unchanged.") from None
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise StoreError("Invalid email candidate queue; expected a list of records. File retained unchanged.")
    return data


def write_queue(preferences: Preferences, candidates: list[dict[str, Any]]) -> None:
    path = output_paths(preferences)["email_candidates"]
    write_json(path, candidates)


def validate_linkedin_queue(candidates: list[dict[str, Any]]) -> None:
    seen: set[str] = set()
    errors: list[str] = []
    for index, item in enumerate(candidates, start=1):
        if not isinstance(item, dict) or item.get("source") != "linkedin":
            continue
        external_id = str(item.get("external_id") or "").strip()
        canonical_url = str(item.get("canonical_url") or "").strip()
        match = LINKEDIN_CANONICAL_RE.match(canonical_url)
        if not external_id or match is None or match.group(1) != external_id:
            errors.append(
                f"queue_id={index}: malformed LinkedIn URL/id external_id={external_id!r} "
                f"canonical_url={canonical_url!r}"
            )
            continue
        if external_id in seen:
            errors.append(f"queue_id={index}: duplicate LinkedIn job id {external_id}")
        seen.add(external_id)
    if errors:
        raise LinkedInQueueError("Invalid LinkedIn queue:\n" + "\n".join(errors))


def status_counts(candidates: list[dict[str, Any]]) -> Counter[str]:
    return Counter(
        PENDING_STATUS if item.get("status") == LEGACY_PENDING_STATUS else str(item.get("status") or "unknown")
        for item in candidates
        if isinstance(item, dict) and item.get("source") == "linkedin"
    )


def pending_linkedin_candidates(candidates: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    return [(index, item) for index, item in enumerate(candidates, start=1) if _is_pending_linkedin(item)]


def _is_pending_linkedin(item: Any) -> bool:
    return isinstance(item, dict) and item.get("source") == "linkedin" and item.get("status") in PENDING_STATUSES


def select_candidate(candidates: list[dict[str, Any]], selector: str) -> tuple[int, dict[str, Any]] | None:
    selector = selector.strip()
    if not selector:
        return None
    if selector.isdigit():
        queue_id = int(selector)
        if 1 <= queue_id <= len(candidates):
            item = candidates[queue_id - 1]
            if isinstance(item, dict) and item.get("source") == "linkedin":
                return queue_id, item
        for index, item in enumerate(candidates, start=1):
            if (
                isinstance(item, dict)
                and item.get("source") == "linkedin"
                and str(item.get("external_id") or "") == selector
            ):
                return index, item
    return None


def update_queue_after_capture(
    preferences: Preferences, page_url: str, captured_at: str | None = None
) -> dict[str, Any]:
    candidates = load_queue(preferences)
    validate_linkedin_queue(candidates)
    job_id = linkedin_job_id(page_url)
    if not job_id:
        return {"matched": False, "job_id": None, "queue_id": None}
    for index, item in enumerate(candidates, start=1):
        if isinstance(item, dict) and item.get("source") == "linkedin" and str(item.get("external_id") or "") == job_id:
            if item.get("status") != PROCESSED_STATUS:
                item["status"] = CAPTURED_STATUS
                item["captured_at"] = captured_at or datetime.now(UTC).isoformat()
                item.pop("last_open_error", None)
                write_queue(preferences, candidates)
            return {"matched": True, "job_id": job_id, "queue_id": index, "candidate": item}
    return {"matched": False, "job_id": job_id, "queue_id": None}


def manual_import_has_linkedin_job(manual_imports_path: Path, job_id: str | None) -> bool:
    recover_publication(manual_imports_path.parent)
    if not job_id or not manual_imports_path.exists():
        return False
    return find_linkedin_manual_record(read_raw_store(manual_imports_path, "manual"), job_id) is not None


def find_linkedin_manual_record(records: list[dict[str, Any]], job_id: str | None) -> dict[str, Any] | None:
    """Find a LinkedIn job in an already validated manual-store snapshot, without I/O."""
    if not job_id:
        return None
    canonical = canonical_linkedin_url(job_id)
    for item in records:
        record = item.get("record", item)
        if not is_linkedin_manual_record(record):
            continue
        if (
            linkedin_job_id(str(record.get("page_url") or record.get("url") or "")) == job_id
            or record.get("canonical_url") == canonical
        ):
            return record
    return None


def mark_linkedin_manual_expired(preferences: Preferences, job_id: str, *, checked_at: str | None = None) -> bool:
    """Persist an observed closed status on the authoritative LinkedIn capture."""
    path = output_paths(preferences)["manual_imports"]
    recover_publication(output_paths(preferences)["dir"])
    if not path.exists():
        return False
    data = read_raw_store(path, "manual")
    changed = False
    checked_at = checked_at or datetime.now(UTC).isoformat()
    updated: list[Any] = []
    for item in data:
        is_wrapper = isinstance(item.get("record"), dict)
        record = item["record"] if is_wrapper else item
        urls = [
            record.get(field) for field in ("page_url", "url", "canonical_url") if isinstance(record.get(field), str)
        ]
        if not is_linkedin_manual_record(record) or not any(linkedin_job_id(url) == job_id for url in urls):
            updated.append(item)
            continue
        enriched = {
            **record,
            "linkedin_status": "expired",
            "linkedin_status_checked_at": checked_at,
        }
        updated.append({**item, "record": enriched} if is_wrapper else enriched)
        changed = True
    if changed:
        write_json(path, updated)
    return changed


def open_url_default_browser(url: str) -> tuple[bool, str | None]:
    try:
        if _running_under_wsl():
            for command in (
                ["wslview", url],
                ["powershell.exe", "-NoProfile", "-Command", "Start-Process", url],
                ["cmd.exe", "/C", "start", "", url],
            ):
                if shutil.which(command[0]):
                    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                    return True, None
        return (True, None) if webbrowser.open(url) else (False, "default browser opener returned false")
    except Exception as exc:
        return False, str(exc)


def open_next_pending(preferences: Preferences, opener=None) -> dict[str, Any]:
    opener = opener or open_url_default_browser
    candidates = load_queue(preferences)
    validate_linkedin_queue(candidates)
    pending = pending_linkedin_candidates(candidates)
    if not pending:
        return {"opened": False, "queue_id": None, "url": None, "error": None}
    queue_id, item = pending[0]
    url = str(item.get("canonical_url") or "").strip()
    ok, error = opener(url)
    if not ok:
        item["last_open_error"] = error or "browser open failed"
        write_queue(preferences, candidates)
        return {"opened": False, "queue_id": queue_id, "url": url, "error": item["last_open_error"], "candidate": item}
    item["status"] = OPENED_STATUS
    item["opened_at"] = datetime.now(UTC).isoformat()
    item.pop("last_open_error", None)
    write_queue(preferences, candidates)
    return {"opened": True, "queue_id": queue_id, "url": url, "error": None, "candidate": item}


def update_queue_processed(
    preferences: Preferences, job_id: str, outcome: dict[str, Any], *, captured_at: str | None = None
) -> dict[str, Any]:
    candidates = load_queue(preferences)
    validate_linkedin_queue(candidates)
    for index, item in enumerate(candidates, start=1):
        if isinstance(item, dict) and item.get("source") == "linkedin" and str(item.get("external_id") or "") == job_id:
            updates = {"status": PROCESSED_STATUS, "pipeline_outcome": outcome.get("pipeline_outcome")}
            for field in ("score", "blocker_reasons", "prefilter_reasons"):
                if outcome.get(field) is not None:
                    updates[field] = outcome[field]
            clear_open_error = captured_at is not None and "last_open_error" in item
            if captured_at is not None:
                updates["captured_at"] = captured_at
            if clear_open_error or any(key not in item or item[key] != value for key, value in updates.items()):
                item.update(updates)
                item["processed_at"] = datetime.now(UTC).isoformat()
                if clear_open_error:
                    item.pop("last_open_error")
                write_queue(preferences, candidates)
            return {"matched": True, "job_id": job_id, "queue_id": index, "candidate": item}
    return {"matched": False, "job_id": job_id, "queue_id": None}


def linkedin_pipeline_outcome(vacancies: list[NormalizedVacancy], job_id: str) -> dict[str, Any] | None:
    vacancy = _find_linkedin_vacancy(vacancies, job_id)
    if vacancy is None:
        return {"pipeline_outcome": "extraction_failed"}
    blocked = vacancy.blocker
    return {
        "pipeline_outcome": "blocked" if blocked else "shortlisted",
        "score": vacancy.score,
        "blocker_reasons": vacancy.blocker_reasons if blocked else [],
    }


def _find_linkedin_vacancy(records: list[NormalizedVacancy], job_id: str) -> NormalizedVacancy | None:
    canonical = canonical_linkedin_url(job_id)
    for item in records:
        if item.source != "linkedin" and "linkedin" not in item.sources:
            continue
        urls = [
            item.source_url,
            item.apply_url,
            item.application_url,
            *item.source_urls,
        ]
        if any(linkedin_job_id(str(url or "")) == job_id or str(url or "").rstrip("/") == canonical for url in urls):
            return item
    return None


def _running_under_wsl() -> bool:
    if "WSL_DISTRO_NAME" in os.environ:
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False
