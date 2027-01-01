"""Read only Gmail messages with target-role subjects and retain application evidence."""

from __future__ import annotations

import hashlib
import imaplib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes
from email.message import Message
from email.policy import default
from html import unescape
from typing import Any, Callable

from .application_history import ApplicationEvidence, application_history_markdown, load_application_history
from .config import Preferences
from .mail import (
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
from .models import NormalizedVacancy
from .paths import output_paths
from .publication import json_bytes, publish_files, recover_publication
from .role_relevance import title_prefilter_matches
from .utils import canonical_url, normalize_space

EXTRA_ROLE_TERMS = (
    "project manager",
    "менеджер проектов",
    "менеджер проекта",
    "руководитель проекта",
    "руководитель проектов",
)
ADMIN_TERMS = (
    "admin",
    "administrator",
    "engineer",
    "consultant",
    "specialist",
    "администратор",
    "инженер",
    "консультант",
)
ALERT_SUBJECT = re.compile(
    r"\b(?:job alerts?|jobs for you|recommended jobs|new jobs|newsletter|digest|"
    r"подборка|дайджест|новые вакансии|вакансии для вас|вакансий для вас)\b",
    re.I,
)
APPLICATION_PROOF = re.compile(
    r"\b(?:we (?:have )?received your application|thank you for (?:your application|applying)|"
    r"thanks for applying|you (?:have )?applied|your application (?:has been |was )?(?:received|submitted|viewed)|"
    r"(?:reviewed|reviewing|considered|considering|regarding|about) your application|"
    r"application (?:for .{1,160}? )?(?:has been |was )?(?:submitted|received|viewed)|"
    r"(?:получили|рассмотрели|просмотрели).{0,50}?ваш(?:е|у)? (?:отклик|резюме|заявку)|"
    r"ваш отклик.{0,100}?(?:отправлен|доставлен|получен|просмотрен|рассмотрен|отклонён)|"
    r"вы откликнулись|в ответ на ваш отклик|спасибо.{0,50}?что откликнулись|"
    r"(?:спасибо|благодарим).{0,100}?за (?:ваш )?отклик)\b",
    re.I,
)
REJECTION = re.compile(
    r"not (?:been )?selected|not (?:be )?(?:moving|proceeding|proceed)|unsuccessful|"
    r"other candidates|друг(?:им|ого) кандидат|отказ|не готовы пригласить|не можем предложить",
    re.I,
)
INTERVIEW = re.compile(r"invite.{0,80}?interview|schedule.{0,80}?interview|приглашаем.{0,80}?собеседован", re.I)
RECOMMENDATIONS = re.compile(
    r"you\s+(?:might|may)\s+also\s+like|recommended\s+(?:jobs|vacancies)|similar\s+(?:jobs|vacancies)|"
    r"other\s+jobs\s+you|вам\s+могут\s+подойти|похожие\s+вакансии|другие\s+вакансии|рекомендуемые\s+вакансии",
    re.I,
)


class ApplicationEmailError(RuntimeError):
    """The restricted application reader could not complete its check."""


@dataclass
class ApplicationSyncResult:
    searched_messages: int = 0
    read_messages: int = 0
    recorded_messages: int = 0
    unresolved_messages: int = 0
    errors: list[str] = field(default_factory=list)
    dry_run: bool = False


def application_role_terms(preferences: Preferences) -> list[str]:
    return list(dict.fromkeys([*preferences.role_relevance.relevant_title_keywords, *EXTRA_ROLE_TERMS]))


def application_subject_matches(subject: str, preferences: Preferences) -> bool:
    if ALERT_SUBJECT.search(subject):
        return False
    terms = application_role_terms(preferences)
    ordinary = [term for term in terms if term.casefold() not in {"jira", "confluence", "atlassian"}]
    if title_prefilter_matches(subject, ordinary):
        return True
    return bool(
        title_prefilter_matches(subject, ["jira", "confluence", "atlassian"])
        and re.search(
            r"\b(?:admin\w*|engineer|consultant|specialist|администратор\w*|инженер\w*|консультант\w*)\b", subject, re.I
        )
    )


def application_gmail_query(preferences: Preferences) -> str:
    terms = application_role_terms(preferences)
    if not terms or any(any(char in term for char in '\r\n"\\') for term in terms):
        raise ValueError("Application subject terms must be nonempty phrases without quotes or control characters")
    admin_subjects = " ".join(f'subject:"{term}"' for term in ADMIN_TERMS)
    subjects = " ".join(
        f'(subject:"{term}" {{{admin_subjects}}})'
        if term.casefold() in {"jira", "confluence", "atlassian"}
        else f'subject:"{term}"'
        for term in terms
    )
    return (
        f"-in:sent -in:drafts {{{subjects}}} "
        '-subject:newsletter -subject:digest -subject:"job alerts" -subject:"jobs for you" -subject:подборка'
    )


def _subject_identity(subject: str) -> tuple[str, str | None]:
    title = re.sub(r"^(?:(?:re|fw|fwd):\s*)+", "", subject.strip(), flags=re.I)
    title = re.sub(
        r"^(?:your application (?:for|to)|application (?:for|to)|"
        r"(?:ваш )?отклик на вакансию|ответ на отклик на вакансию)\s*[:—-]?\s*",
        "",
        title,
        flags=re.I,
    )
    parts = re.split(r"\s+(?:at|в компании|в компанию)\s+", title, maxsplit=1, flags=re.I)
    return parts[0].strip(' «»"'), parts[1].strip(' «»"') if len(parts) == 2 else None


def extract_application_evidence(message: Message, preferences: Preferences) -> ApplicationEvidence | None:
    subject = str(message.get("subject") or "")
    if not application_subject_matches(subject, preferences):
        return None
    texts = []
    for part in message.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        if part.get_content_type() not in {"text/plain", "text/html"}:
            continue
        text = part_text(part)
        text = re.sub(r"<(script|style|blockquote)\b[^>]*>.*?</\1>", "", text, flags=re.I | re.S)
        if part.get_content_type() == "text/html":
            text = re.sub(r"<a\b[^>]*href=[\"\x27]([^\"\x27]+)[\"\x27][^>]*>", r" \1 ", text, flags=re.I)
            text = re.sub(r"</(?:p|div|li|h[1-6])>|<br\s*/?>", "\n", text, flags=re.I)
            text = unescape(re.sub(r"<[^>]+>", " ", text))
        # Recommendations cannot supply the identity of the application itself.
        texts.append(RECOMMENDATIONS.split(text, maxsplit=1)[0])
    joined = "\n".join(texts)
    plain = normalize_space(unescape(re.sub(r"<[^>]+>", " ", joined)))
    if not APPLICATION_PROOF.search(f"{subject}\n{plain}"):
        return None
    title, company = _subject_identity(subject)
    if not company:
        company_match = re.search(r"(?:company|компания)\s*:\s*([^\n<]+)", joined, re.I)
        company = normalize_space(company_match.group(1)) if company_match else None
    identities = {}
    for url in extract_urls(joined):
        normalized = canonical_url(unescape(url))
        parsed = vacancy_url(normalized or "")
        if parsed:
            identities[(parsed[0], parsed[1])] = parsed
    received = message_received_at(message)
    identity = None
    method = "unresolved"
    if len(identities) == 1:
        source, job_id, url = next(iter(identities.values()))
        identity = NormalizedVacancy(
            source=source,
            source_id=job_id,
            source_ids={source: [job_id]},
            source_url=url,
            source_urls=[url],
            apply_url=url,
            title=title,
            normalized_title=title.casefold(),
            company=company,
            fetched_at=datetime.now(UTC),
        )
        method = "job_link"
    elif identities:
        method = "ambiguous_links"
    status = "rejected" if REJECTION.search(plain) else "interview" if INTERVIEW.search(plain) else "applied"
    return ApplicationEvidence(
        title=title,
        company=company,
        received_at=received,
        status=status,
        identity=identity,
        match_method=method,
    )


def _gmail_all_mail(client: Any) -> bytes:
    status, folders = client.list()
    if bad_status(status):
        raise ApplicationEmailError("application_mailboxes_failed: Gmail mailbox listing failed")
    for folder in folders or []:
        if not isinstance(folder, bytes):
            continue
        match = re.fullmatch(rb'\(([^)]*)\)\s+(?:"[^"]*"|NIL)\s+(.+)', folder)
        if match and b"\\all" in match[1].lower().split():
            return match[2]
    raise ApplicationEmailError("application_mailbox_missing: Gmail All Mail is unavailable over IMAP")


def _digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def sync_application_emails(
    preferences: Preferences,
    *,
    dry_run: bool = False,
    rescan: bool = False,
    imap_factory: Callable[..., Any] = imaplib.IMAP4_SSL,
) -> ApplicationSyncResult:
    """Search all incoming history server-side; fetch bodies only after a subject gate."""
    paths = output_paths(preferences)
    if not dry_run:
        recover_publication(paths["dir"])
    history = load_application_history(preferences)
    settings = load_email_settings()
    try:
        query = application_gmail_query(preferences)
    except ValueError:
        raise ApplicationEmailError("application_query_invalid: check configured role phrases") from None
    result = ApplicationSyncResult(dry_run=dry_run)
    with imap_session(settings, imap_factory) as client:
        status, capabilities = client.capability()
        advertised = b" ".join(item for item in capabilities or [] if isinstance(item, bytes)).upper().split()
        if bad_status(status) or b"X-GM-EXT-1" not in advertised:
            raise ApplicationEmailError("application_search_unsupported: Gmail's restricted search is required")
        mailbox = _gmail_all_mail(client)
        status, _ = client.select(mailbox, readonly=True)
        if bad_status(status):
            raise ApplicationEmailError("application_select_failed: could not open Gmail All Mail read-only")
        _, validity = client.response("UIDVALIDITY")
        if not validity or not isinstance(validity[0], bytes) or not validity[0].isdigit():
            raise ApplicationEmailError("application_uidvalidity_missing: safe incremental sync is unavailable")
        account = _digest(f"{settings['host']}:{settings['port']}:{settings['user'].casefold()}")
        scope = _digest(account.encode() + mailbox + validity[0] + query.encode("utf-8"))
        processed = set(history.processed_uids.get(scope, []))
        # imaplib sends this UTF-8 literal after the server's continuation. No
        # Unicode subject is interpolated into an IMAP command or broad SEARCH.
        client.literal = query.encode("utf-8")
        try:
            status, data = client.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
        except imaplib.IMAP4.error:
            raise ApplicationEmailError("application_search_failed: restricted Gmail subject search failed") from None
        if bad_status(status):
            raise ApplicationEmailError("application_search_failed: restricted Gmail subject search failed")
        uids = parse_search_uids(data)
        if any(not uid.isdigit() for uid in uids):
            raise ApplicationEmailError("application_search_failed: invalid Gmail UID response")
        result.searched_messages = len(uids)
        for uid in uids:
            if uid in processed and not rescan:
                continue
            status, payload = client.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
            raw_header = extract_fetch_bytes(payload)
            if bad_status(status) or raw_header is None:
                result.errors.append("application_header_fetch_failed")
                continue
            header = message_from_bytes(raw_header, policy=default)
            if not application_subject_matches(str(header.get("subject") or ""), preferences):
                processed.add(uid)
                continue
            status, payload = client.uid("FETCH", uid, "(BODY.PEEK[])")
            raw_message = extract_fetch_bytes(payload)
            if bad_status(status) or raw_message is None:
                result.errors.append("application_body_fetch_failed")
                continue
            message = message_from_bytes(raw_message, policy=default)
            if normalize_space(str(message.get("subject") or "")) != normalize_space(
                str(header.get("subject") or "")
            ) or get_message_id(message) != get_message_id(header):
                result.errors.append("application_message_changed_during_fetch")
                continue
            result.read_messages += 1
            try:
                evidence = extract_application_evidence(message, preferences)
            except (ValueError, TypeError, LookupError, UnicodeError):
                result.errors.append("application_message_parse_failed")
                continue
            if evidence is not None:
                key = _digest(account + (get_message_id(message) or _digest(raw_message)))
                if key not in history.evidence:
                    history.evidence[key] = evidence
                    result.recorded_messages += 1
                elif history.evidence[key].identity is None and evidence.identity is not None:
                    # A rescan may identify evidence that an older parser left unresolved.
                    # Never replace a previously bound identity with a different vacancy.
                    history.evidence[key] = evidence
            processed.add(uid)
        history.processed_uids[scope] = sorted(processed, key=int)
    result.unresolved_messages = sum(entry.identity is None for entry in history.evidence.values())
    if not dry_run:
        publish_files(
            paths["dir"],
            {
                paths["application_history"]: json_bytes(history.model_dump(mode="json")),
                paths["applications"]: application_history_markdown(history).encode("utf-8"),
            },
        )
    return result
