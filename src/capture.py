from __future__ import annotations

import secrets
from threading import Lock
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Preferences, load_preferences
from .linkedin_content import (
    _description_from_main_text,
    _requirements_text_from_content,
    linkedin_description_for_language,
)
from .linkedin_policy import LINKEDIN_CLOSED_BLOCKER_REASON, has_linkedin_no_longer_accepting_marker
from .linkedin_queue import (
    CAPTURED_STATUS,
    PROCESSED_STATUS,
    LinkedInQueueError,
    find_linkedin_manual_record,
    linkedin_job_id,
    linkedin_pipeline_outcome,
    load_queue,
    mark_linkedin_manual_expired,
    open_next_pending,
    update_queue_processed,
    validate_linkedin_queue,
)
from .models import BatchStats
from .paths import output_paths
from .persistence import rebuild_with_authoritative_vacancies
from .publication import PublicationError, recover_publication
from .raw_store import StoreError, read_raw_store
from .utils import ROOT, write_json

TOKEN_PATH = ROOT / "data" / "capture_token"
MAX_TEXT_LENGTH = 200_000
SourceLabel = Literal["linkedin", "other"]


class ManualCapturePayload(BaseModel):
    page_url: str = Field(max_length=2048)
    document_title: str = Field(max_length=500)
    visible_text: str = Field(max_length=MAX_TEXT_LENGTH)
    requirements_text: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    selected_text: str = Field(default="", max_length=MAX_TEXT_LENGTH)
    hostname: str = Field(max_length=255)
    captured_at: str = Field(max_length=80)
    source_label: SourceLabel = "other"
    vacancy_title: str | None = Field(default=None, max_length=500)
    company: str | None = Field(default=None, max_length=500)

    @field_validator("page_url")
    @classmethod
    def only_http_urls(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("page_url must be http(s)")
        return value


def get_or_create_token() -> str:
    if TOKEN_PATH.exists():
        return TOKEN_PATH.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(32)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(token, encoding="utf-8")
    TOKEN_PATH.chmod(0o600)
    return token


def create_app(allowed_origin: str | None = None) -> FastAPI:
    expected_token = get_or_create_token()
    capture_lock = Lock()
    app = FastAPI(title="Job Assistant Capture Server")
    origins = [allowed_origin] if allowed_origin else []
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["POST"],
        allow_headers=["x-job-assistant-token", "content-type"],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.post("/api/v1/manual-capture")
    def manual_capture(
        payload: ManualCapturePayload, x_job_assistant_token: str = Header(default="")
    ) -> dict[str, object]:
        if not secrets.compare_digest(x_job_assistant_token, expected_token):
            raise HTTPException(status_code=401, detail="invalid capture token")
        if payload.source_label == "other":
            raise HTTPException(status_code=422, detail="source_label 'other' is no longer supported")
        preferences = load_preferences()
        try:
            with capture_lock:
                return process_manual_capture(preferences, payload, auto_open_next=True)
        except LinkedInQueueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (StoreError, PublicationError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None

    return app


def process_manual_capture(
    preferences: Preferences,
    payload: ManualCapturePayload,
    auto_open_next: bool = False,
    *,
    defer_rebuild: bool = False,
) -> dict[str, object]:
    if payload.source_label != "linkedin":
        raise ValueError(f"source_label {payload.source_label!r} is no longer supported")
    record = payload.model_dump()
    cleaned_text = _description_from_main_text(str(record.get("visible_text") or ""))
    if cleaned_text:
        record["visible_text"] = cleaned_text
    if not record.get("requirements_text"):
        record["requirements_text"] = _requirements_text_from_content(str(record.get("visible_text") or ""), None)
    raw = {"query": "manual_capture", "record": {"__source": payload.source_label, **record}}
    paths = output_paths(preferences)
    recover_publication(paths["dir"], preserve_delivery=paths["shortlist_history"])
    existing_raw = read_raw_store(paths["manual_imports"], "manual")
    job_id = linkedin_job_id(payload.page_url)
    queue_before = load_queue(preferences)
    validate_linkedin_queue(queue_before)
    saved_record = find_linkedin_manual_record(existing_raw, job_id)
    duplicate = saved_record is not None
    captured_at = payload.captured_at
    expired = False
    if saved_record is None:
        existing_raw.append(raw)
        write_json(paths["manual_imports"], existing_raw)
    elif job_id:
        saved_at = saved_record.get("captured_at")
        if isinstance(saved_at, str) and saved_at:
            captured_at = saved_at
        expired = saved_record.get("linkedin_status") == "expired"
        if not expired and has_linkedin_no_longer_accepting_marker(str(record.get("visible_text") or "")):
            expired = mark_linkedin_manual_expired(preferences, job_id, checked_at=payload.captured_at)
        elif not expired and not _capture_has_body(saved_record) and _capture_has_body(record):
            # Fill a header-only capture; a repeat must not replace a real
            # description, erase a closure, or create a second raw record.
            saved_record.update({k: value for k, value in record.items() if value not in (None, "")})
            captured_at = payload.captured_at
            write_json(paths["manual_imports"], existing_raw)

    # Raw storage is authoritative. Batched qf imports durably save each capture
    # first and defer one shared rebuild/queue acknowledgement until the batch ends.
    if defer_rebuild:
        return {
            "status": "duplicate" if duplicate else "saved",
            "source": payload.source_label,
            "queue": {"matched": False, "job_id": job_id, "queue_id": None},
            "processed": {"matched": False},
            "summary": None,
            "next_opened": False,
            "next_queue_id": None,
            "next_url": None,
            "warning": None,
            "pending_rebuild": True,
        }
    summary, vacancies = rebuild_with_authoritative_vacancies(
        preferences, BatchStats(raw_records_received=0 if duplicate else 1)
    )
    queue_result: dict[str, object] = {"matched": False, "job_id": job_id, "queue_id": None}
    processed_result: dict[str, object] = {"matched": False}
    next_result: dict[str, object] = {"opened": False, "queue_id": None, "url": None, "error": None}
    warning = None
    if job_id:
        outcome = linkedin_pipeline_outcome(vacancies, job_id) or {"pipeline_outcome": "extraction_failed"}
        if expired:
            outcome = {
                "pipeline_outcome": "expired",
                "blocker_reasons": [LINKEDIN_CLOSED_BLOCKER_REASON],
            }
        queue_result = update_queue_processed(preferences, job_id, outcome, captured_at=captured_at)
        if queue_result.get("matched"):
            processed_result = queue_result
            # Public capture and processing receipts are distinct. No captured
            # queue state is written before the durable raw record and rebuild.
            previous = queue_before[queue_result["queue_id"] - 1]
            if previous.get("status") != PROCESSED_STATUS:
                captured = {**previous, "status": CAPTURED_STATUS, "captured_at": captured_at}
                captured.pop("last_open_error", None)
                queue_result = {**processed_result, "candidate": captured}
            if auto_open_next and not duplicate:
                try:
                    next_result = open_next_pending(preferences)
                except LinkedInQueueError as exc:
                    warning = str(exc)
    if next_result.get("error"):
        warning = f"next_open_failed: {next_result.get('error')}"
    return {
        "status": "duplicate" if duplicate else "saved",
        "source": payload.source_label,
        "queue": queue_result,
        "processed": processed_result,
        "summary": summary,
        "next_opened": bool(next_result.get("opened")),
        "next_queue_id": next_result.get("queue_id"),
        "next_url": next_result.get("url"),
        "warning": warning,
    }


def _capture_has_body(record: dict) -> bool:
    text = record.get("visible_text") or record.get("text") or record.get("selected_text") or ""
    return bool(linkedin_description_for_language(str(text)).strip())


def run_capture_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    print(f"Capture token stored at {TOKEN_PATH}. Configure it in the extension options. Token value is not logged.")
    app = create_app()
    uvicorn.run(app, host=host, port=port)
