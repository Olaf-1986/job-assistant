"""IMAP sessions, message decoding and vacancy links shared by both email workflows."""

from __future__ import annotations

import imaplib
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC
from email.message import EmailMessage, Message
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from dotenv import dotenv_values

from .utils import ROOT

LINKEDIN_RE = re.compile(r"/jobs/view/(\d+)")
HH_RE = re.compile(r"/vacancy/(\d+)")
HREF_RE = re.compile(r"href=[\"']([^\"']+)[\"']", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>'\")]+", re.IGNORECASE)


class MailSessionError(RuntimeError):
    """Connection or protocol failure, without account or message content."""


@contextmanager
def imap_session(settings: dict[str, Any], factory: Callable[..., Any]) -> Iterator[Any]:
    # Both callers perform storage I/O outside this IMAP-only scope.
    phase = "connect"
    try:
        client = factory(settings["host"], settings["port"])
        try:
            phase = "login"
            client.login(settings["user"], settings["password"])
            phase = "command"
            yield client
        finally:
            with suppress(Exception):
                client.close()
            with suppress(Exception):
                client.logout()
    except (OSError, imaplib.IMAP4.error):
        raise MailSessionError(f"email_imap_{phase}_failed") from None


def load_email_settings(env_path: Path | None = None) -> dict[str, Any]:
    values = dotenv_values(env_path or ROOT / ".env")
    host = str(os.getenv("EMAIL_IMAP_HOST") or values.get("EMAIL_IMAP_HOST") or "imap.gmail.com")
    port = int(str(os.getenv("EMAIL_IMAP_PORT") or values.get("EMAIL_IMAP_PORT") or "993"))
    user = str(os.getenv("EMAIL_IMAP_USER") or values.get("EMAIL_IMAP_USER") or "").strip()
    password = str(os.getenv("EMAIL_IMAP_APP_PASSWORD") or values.get("EMAIL_IMAP_APP_PASSWORD") or "").strip()
    mailbox = (
        str(os.getenv("EMAIL_IMAP_MAILBOX") or values.get("EMAIL_IMAP_MAILBOX") or "JobAlerts").strip() or "JobAlerts"
    )
    if not user or not password:
        raise RuntimeError("email_credentials_missing: set EMAIL_IMAP_USER and EMAIL_IMAP_APP_PASSWORD in .env")
    return {"host": host, "port": port, "user": user, "password": password, "mailbox": mailbox}


def vacancy_url(raw_url: str) -> tuple[str, str, str] | None:
    raw_url = unescape(raw_url).strip().rstrip(".,);]")
    parsed = urlparse(raw_url)
    host = parsed.netloc.lower()
    path = parsed.path
    linkedin = LINKEDIN_RE.search(path)
    if linkedin and (host == "linkedin.com" or host.endswith(".linkedin.com")):
        external_id = linkedin.group(1)
        return "linkedin", external_id, f"https://www.linkedin.com/jobs/view/{external_id}"
    hh = HH_RE.search(path)
    if hh and _is_headhunter_host(host):
        external_id = hh.group(1)
        canonical = urlunparse((parsed.scheme or "https", host, f"/vacancy/{external_id}", "", "", ""))
        return "headhunter", external_id, canonical
    return None


def part_text(part: Message) -> str:
    if isinstance(part, EmailMessage):
        content = part.get_content()
        return content if isinstance(content, str) else str(content)
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return str(part.get_payload() or "")


def extract_urls(text: str) -> list[str]:
    urls = [unescape(match.group(1)) for match in HREF_RE.finditer(text)]
    urls.extend(unescape(match.group(0)) for match in URL_RE.finditer(text))
    return urls


def message_received_at(message: Message) -> str | None:
    raw = message.get("date")
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(str(raw))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    except (TypeError, ValueError):
        return None


def get_message_id(message: Message) -> str | None:
    value = str(message.get("message-id") or "").strip()
    return value or None


def _is_headhunter_host(host: str) -> bool:
    return host == "hh.ru" or host.endswith(".hh.ru") or host.startswith("hh.") or host.startswith("headhunter.")


def parse_search_uids(data: Any) -> list[str]:
    if not data:
        return []
    first = data[0]
    if isinstance(first, bytes):
        return [item for item in first.decode("ascii", errors="ignore").split() if item]
    if isinstance(first, str):
        return [item for item in first.split() if item]
    return []


def extract_fetch_bytes(payload: Any) -> bytes | None:
    if not isinstance(payload, list):
        return None
    for item in payload:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1]
    return None


def bad_status(status: Any) -> bool:
    if isinstance(status, bytes):
        status = status.decode("ascii", errors="ignore")
    return str(status).upper() != "OK"
