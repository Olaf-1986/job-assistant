from __future__ import annotations

import imaplib
from datetime import UTC, datetime
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default

import pytest
from typer.testing import CliRunner

from job_assistant.application_email import (
    application_role_terms,
    application_subject_matches,
    extract_application_evidence,
    sync_application_emails,
)
from job_assistant.application_history import (
    APPLIED_REASON,
    ApplicationEvidence,
    ApplicationHistory,
    apply_application_history,
    load_application_history,
)
from job_assistant.cli import app
from job_assistant.config import load_preferences
from job_assistant.deduplicate import deduplicate_vacancies
from job_assistant.export import export_all, sorted_shortlist
from job_assistant.models import BatchStats, NormalizedVacancy
from job_assistant.paths import output_paths
from job_assistant.persistence import rebuild_from_authoritative_sources
from job_assistant.publication import PublicationError, json_bytes, publish_files
from job_assistant.raw_store import StoreError
from tests.test_workflow_updates import seed_sources


@pytest.fixture
def preferences(tmp_path, monkeypatch):
    preferences = load_preferences()
    preferences.outputs.directory = str(tmp_path / "output")
    monkeypatch.setattr(
        "job_assistant.application_email.load_email_settings",
        lambda: {
            "host": "imap.gmail.test",
            "port": 993,
            "user": "fixture@example.test",
            "password": "fixture",
        },
    )
    return preferences


def mail(subject="Business Analyst at Example Co", body=None, *, sender="noreply@hh.ru", message_id="one"):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "fixture@example.test"
    message["Subject"] = subject
    message["Date"] = "Mon, 02 Nov 2026 10:00:00 +0000"
    message["Message-ID"] = f"<{message_id}@example.test>"
    message.set_content(body or "We have received your application. https://hh.ru/vacancy/123")
    return message.as_bytes()


class Gmail:
    def __init__(self, messages, preferences, *, validity=b"123", sent=(), fail_body=(), gmail=True):
        self.messages = messages
        self.preferences = preferences
        self.validity = validity
        self.sent = set(sent)
        self.fail_body = set(fail_body)
        self.gmail = gmail
        self.commands = []
        self.literal = None

    def login(self, user, password):
        return "OK", []

    def capability(self):
        return "OK", [b"IMAP4rev1 X-GM-EXT-1" if self.gmail else b"IMAP4rev1"]

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"']

    def select(self, mailbox, readonly=False):
        self.commands.append(("select", mailbox, readonly))
        return "OK", []

    def response(self, name):
        return name, [self.validity]

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if command == "SEARCH":
            assert args == ("CHARSET", "UTF-8", "X-GM-RAW")
            query = self.literal.decode("utf-8")
            assert "-in:sent -in:drafts" in query and 'subject:"business analyst"' in query
            assert 'subject:"бизнес-аналитик"' in query
            self.literal = None
            terms = application_role_terms(self.preferences)
            uids = [
                uid
                for uid, raw in self.messages.items()
                if uid not in self.sent
                and any(
                    term.casefold() in str(message_from_bytes(raw, policy=default)["Subject"]).casefold()
                    for term in terms
                )
            ]
            return "OK", [" ".join(uids).encode()]
        assert command == "FETCH"
        uid, fields = args
        if fields == "(BODY.PEEK[])":
            return ("NO", []) if uid in self.fail_body else ("OK", [(b"BODY[]", self.messages[uid])])
        assert fields == "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"
        message = message_from_bytes(self.messages[uid], policy=default)
        headers = EmailMessage()
        for name in ("From", "Subject", "Date", "Message-ID"):
            headers[name] = message[name]
        return "OK", [(b"BODY[HEADER.FIELDS]", headers.as_bytes())]

    def close(self):
        self.commands.append(("close",))

    def logout(self):
        self.commands.append(("logout",))


def sync(preferences, messages, **kwargs):
    client = Gmail(messages, preferences, **kwargs.pop("gmail_options", {}))
    result = sync_application_emails(preferences, imap_factory=lambda *args: client, **kwargs)
    return result, client


def test_restricted_unicode_search_uses_utf8_charset_on_imap_wire(preferences):
    from job_assistant.application_email import application_gmail_query

    # Exercise imaplib's actual command encoder without a socket or credentials.
    client = object.__new__(imaplib.IMAP4)
    client.state = "SELECTED"
    client.untagged_responses = {}
    client.is_readonly = True
    client._encoding = "ascii"
    client.debug = 0
    client._log = lambda *args: None
    client._new_tag = lambda: b"A1"
    client._get_response = lambda: None  # Server continuation permits the literal.
    sent = []
    client.send = sent.append
    query = application_gmail_query(preferences).encode("utf-8")
    client.literal = query
    client._command("UID", "SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
    assert sent == [f"A1 UID SEARCH CHARSET UTF-8 X-GM-RAW {{{len(query)}}}\r\n".encode(), query, b"\r\n"]


@pytest.mark.parametrize(
    "subject",
    [
        "Lead Business Analyst at Example Co",
        "Project Manager at Example Co",
        "Product Manager",
        "Jira/Confluence Administrator",
        "Администратор Jira",
        "Ваш отклик на вакансию Бизнес-аналитик",
    ],
)
def test_target_subjects(preferences, subject):
    assert application_subject_matches(subject, preferences)


@pytest.mark.parametrize(
    "subject",
    [
        "Bank statement",
        "New Business Analyst job alerts",
        "Jira newsletter",
        "Confluence release notes",
        "Software Engineer",
        "Подборка вакансий: Бизнес-аналитик",
    ],
)
def test_unrelated_or_digest_subjects(preferences, subject):
    assert not application_subject_matches(subject, preferences)


def test_search_and_headers_gate_bodies_and_never_read_unrelated_or_sent_mail(preferences):
    messages = {
        "1": mail(),
        "2": mail("Private bank statement", "Sensitive unrelated fixture", message_id="private"),
        "3": mail("Jira release notes", "Unrelated fixture", message_id="release"),
        "4": mail("Lead Business Analyst at Example Co", sender="notifications@smartrecruiters.com", message_id="ats"),
        "5": mail(message_id="sent"),
    }
    result, client = sync(preferences, messages, gmail_options={"sent": {"5"}})
    assert result.read_messages == result.recorded_messages == 2
    fetched = [(command[1], command[2]) for command in client.commands if command[0] == "FETCH"]
    assert not any(uid in {"2", "5"} for uid, _ in fetched)
    assert ("3", "(BODY.PEEK[])") not in fetched
    assert ("select", b'"[Gmail]/All Mail"', True) in client.commands
    assert all(command[0] not in {"STORE", "COPY", "MOVE", "EXPUNGE"} for command in client.commands)
    stored = output_paths(preferences)["application_history"].read_text()
    assert "Sensitive unrelated" not in stored and "We have received" not in stored
    assert "fixture@example.test" not in stored and "password" not in stored


@pytest.mark.parametrize(
    "body",
    [
        "Please send your application to apply. https://hh.ru/vacancy/123",
        "Отправьте ваш отклик и обновите ваше резюме. https://hh.ru/vacancy/123",
        "Here is a role you might like. https://hh.ru/vacancy/123",
    ],
)
def test_title_alone_does_not_prove_application(preferences, body):
    message = message_from_bytes(mail(body=body), policy=default)
    assert extract_application_evidence(message, preferences) is None


@pytest.mark.parametrize(
    "body",
    [
        "Вы откликнулись на вакансию. https://hh.ru/applicant/vacancy_response?vacancyId=123",
        "Ваш отклик на вакансию доставлен. https://hh.ru/vacancy/123",
        "Мы рассмотрели ваше резюме. https://hh.ru/vacancy/123",
    ],
)
def test_russian_application_and_hh_response_links(preferences, body):
    entry = extract_application_evidence(
        message_from_bytes(mail("Бизнес-аналитик", body), policy=default),
        preferences,
    )
    assert entry is not None and entry.identity.source_id == "123"
    assert entry.identity.source == "headhunter"


def test_linkless_rejection_matches_screenshot_shape(preferences):
    raw = mail(
        "Lead Business Analyst at Example Co",
        "We have received your application for the position. "
        "After careful consideration, you have not been selected for this position.",
        sender="notifications@smartrecruiters.com",
    )
    evidence = extract_application_evidence(message_from_bytes(raw, policy=default), preferences)
    assert evidence.title == "Lead Business Analyst"
    assert evidence.company == "Example Co"
    assert evidence.status == "rejected"
    assert evidence.identity is None


def test_recommendation_links_do_not_hide_other_jobs(preferences):
    raw = mail(
        body="We received your application. https://hh.ru/vacancy/123\nRecommended jobs\nhttps://hh.ru/vacancy/456"
    )
    entry = extract_application_evidence(message_from_bytes(raw, policy=default), preferences)
    assert entry.identity.source_id == "123"


def test_html_recommendation_heading_split_by_markup_is_removed(preferences):
    message = EmailMessage()
    message["Subject"] = "Business Analyst at Example Co"
    message.set_content(
        '<p>We received your application.</p><a href="https://hh.ru/vacancy/123">Business Analyst</a>'
        '<h2>Recommended <b>jobs</b></h2><a href="https://hh.ru/vacancy/456">Another job</a>',
        subtype="html",
    )
    evidence = extract_application_evidence(message, preferences)
    assert evidence.identity.source_id == "123"


def test_matching_subject_does_not_read_text_attachments_as_application_evidence(preferences):
    message = EmailMessage()
    message["Subject"] = "Business Analyst at Example Co"
    message.set_content("Here is a role to consider.")
    message.add_attachment("We received your application. https://hh.ru/vacancy/123", filename="attachment.txt")
    assert extract_application_evidence(message, preferences) is None


def test_multiple_application_links_remain_unresolved(preferences):
    raw = mail(body="We received your application. https://hh.ru/vacancy/123 https://hh.ru/vacancy/456")
    entry = extract_application_evidence(message_from_bytes(raw, policy=default), preferences)
    assert entry.identity is None and entry.match_method == "ambiguous_links"


def test_application_confirmation_in_subject_is_evidence(preferences):
    message = message_from_bytes(
        mail("You applied to Business Analyst at Example Co", "View the role: https://hh.ru/vacancy/123"),
        policy=default,
    )
    entry = extract_application_evidence(message, preferences)
    assert entry is not None and entry.identity.source_id == "123"


def test_rescan_can_resolve_existing_evidence_without_rebinding_it(preferences, monkeypatch):
    messages = {"1": mail()}
    with monkeypatch.context() as patch:
        patch.setattr(
            "job_assistant.application_email.extract_application_evidence",
            lambda *args: ApplicationEvidence(title="Business Analyst", company="Example Co"),
        )
        sync(preferences, messages)
    assert next(iter(load_application_history(preferences).evidence.values())).identity is None
    sync(preferences, messages, rescan=True)
    entry = next(iter(load_application_history(preferences).evidence.values()))
    assert entry.identity.source_id == "123"
    sync(preferences, {"1": mail(body="We received your application. https://hh.ru/vacancy/456")}, rescan=True)
    assert next(iter(load_application_history(preferences).evidence.values())).identity.source_id == "123"


def test_repeated_sync_and_uid_reset_preserve_history_without_duplicate_evidence(preferences):
    messages = {"1": mail()}
    first, _ = sync(preferences, messages)
    second, client = sync(preferences, messages)
    reset, _ = sync(preferences, {"25": mail()}, gmail_options={"validity": b"456"})
    assert first.recorded_messages == 1
    assert second.read_messages == second.recorded_messages == 0
    assert not any(command[0] == "FETCH" for command in client.commands)
    assert reset.recorded_messages == 0
    assert len(load_application_history(preferences).evidence) == 1
    assert len(load_application_history(preferences).processed_uids) == 2


def test_dry_run_writes_nothing_and_rescan_retains_history(preferences):
    result, _ = sync(preferences, {"1": mail()}, dry_run=True)
    assert result.recorded_messages == 1
    assert not output_paths(preferences)["application_history"].exists()
    sync(preferences, {"1": mail()})
    sync(preferences, {"2": mail(message_id="two")}, rescan=True)
    assert len(load_application_history(preferences).evidence) == 2


def test_failed_body_is_retried_without_losing_successful_records(preferences):
    messages = {"1": mail(), "2": mail(message_id="two")}
    first, _ = sync(preferences, messages, gmail_options={"fail_body": {"2"}})
    assert first.errors == ["application_body_fetch_failed"]
    second, client = sync(preferences, messages)
    assert second.recorded_messages == 1
    assert not any(command[:2] == ("FETCH", "1") for command in client.commands)
    assert len(load_application_history(preferences).evidence) == 2


@pytest.mark.parametrize("header_role", [b"Business  Analyst", b"Business\r\n\tAnalyst"])
def test_subject_refolding_does_not_discard_application_evidence(preferences, header_role):
    class RefoldingGmail(Gmail):
        def uid(self, command, *args):
            status, payload = super().uid(command, *args)
            if command == "FETCH" and "HEADER.FIELDS" in args[1]:
                payload = [(payload[0][0], payload[0][1].replace(b"Business Analyst", header_role))]
            return status, payload

    client = RefoldingGmail({"1": mail()}, preferences)
    result = sync_application_emails(preferences, imap_factory=lambda *args: client)
    assert result.errors == []
    assert result.recorded_messages == 1
    assert len(load_application_history(preferences).evidence) == 1


@pytest.mark.parametrize("changed_field", ["company", "message_id"])
def test_real_header_identity_change_stays_retryable(preferences, changed_field):
    class ChangedGmail(Gmail):
        def uid(self, command, *args):
            status, payload = super().uid(command, *args)
            if command == "FETCH" and "HEADER.FIELDS" in args[1]:
                raw = payload[0][1]
                raw = (
                    raw.replace(b"Example Co", b"Other Co")
                    if changed_field == "company"
                    else raw.replace(b"one@example.test", b"another@example.test")
                )
                payload = [(payload[0][0], raw)]
            return status, payload

    client = ChangedGmail({"1": mail()}, preferences)
    result = sync_application_emails(preferences, imap_factory=lambda *args: client)
    assert result.errors == ["application_message_changed_during_fetch"]
    assert result.recorded_messages == 0
    retried, _ = sync(preferences, {"1": mail()})
    assert retried.recorded_messages == 1


def test_no_unrestricted_fallback_when_gmail_search_is_unavailable(preferences):
    client = Gmail({"1": mail()}, preferences, gmail=False)
    with pytest.raises(RuntimeError, match="restricted search"):
        sync_application_emails(preferences, imap_factory=lambda *args: client)
    assert not any(command[0] in {"FETCH", "SEARCH"} for command in client.commands)


def test_missing_uidvalidity_stops_before_reading_messages(preferences):
    client = Gmail({"1": mail()}, preferences, validity=b"")
    with pytest.raises(RuntimeError, match="uidvalidity_missing"):
        sync_application_emails(preferences, imap_factory=lambda *args: client)
    assert not any(command[0] in {"FETCH", "SEARCH"} for command in client.commands)


def test_publication_failure_keeps_previous_history_and_checkpoints(preferences, monkeypatch):
    sync(preferences, {"1": mail()})
    path = output_paths(preferences)["application_history"]
    previous = path.read_bytes()

    def fail(*args, **kwargs):
        raise PublicationError("fixture write failure")

    monkeypatch.setattr("job_assistant.application_email.publish_files", fail)
    with pytest.raises(PublicationError):
        sync(preferences, {"2": mail(message_id="two")})
    assert path.read_bytes() == previous


def vacancy(job_id="123", **kwargs):
    fields = {
        "source": "headhunter",
        "source_id": job_id,
        "title": "Business Analyst",
        "normalized_title": "business analyst",
        "company": "Example Co",
        "source_url": f"https://hh.ru/vacancy/{job_id}",
        "fetched_at": datetime.now(UTC),
    }
    return NormalizedVacancy(**{**fields, **kwargs})


def save_history(preferences, evidence):
    history = ApplicationHistory(evidence={"fixture": evidence})
    path = output_paths(preferences)["application_history"]
    publish_files(path.parent, {path: json_bytes(history.model_dump(mode="json"))})


def test_exclusion_follows_deduplicated_aliases_and_keeps_other_jobs(preferences):
    sync(preferences, {"1": mail()})
    hh = vacancy(location_restrictions=["Tbilisi"])
    li = vacancy(
        "9001",
        source="linkedin",
        source_url="https://www.linkedin.com/jobs/view/9001",
        location_restrictions=["Tbilisi"],
    )
    others = vacancy("456", company="Other Co")
    merged, count = deduplicate_vacancies([li, hh, others])
    assert count == 1
    apply_application_history(merged, preferences)
    assert merged[0].source == "linkedin" and APPLIED_REASON in merged[0].blocker_reasons
    assert sorted_shortlist(merged, 25) == [others]


def test_exact_title_company_binding_is_saved_and_never_reassigned(preferences):
    evidence = ApplicationEvidence(title="Business Analyst", company="Example Co")
    save_history(preferences, evidence)
    original = vacancy()
    export_all([], [original], preferences, BatchStats(), [])
    assert original.blocker
    entry = next(iter(load_application_history(preferences).evidence.values()))
    assert entry.match_method == "title_company" and entry.identity.source_id == "123"
    another = vacancy("456")
    apply_application_history([another], preferences)
    assert not another.blocker


def test_ambiguous_title_company_does_not_hide_multiple_requisitions(preferences):
    save_history(preferences, ApplicationEvidence(title="Business Analyst", company="Example Co"))
    jobs = [vacancy("123"), vacancy("456")]
    apply_application_history(jobs, preferences)
    assert not any(job.blocker for job in jobs)


@pytest.mark.parametrize("separator", ["-", "—", "–", "|"])
def test_linkless_role_company_subject_can_bind_only_a_unique_full_pair(preferences, separator):
    save_history(preferences, ApplicationEvidence(title=f"Business Analyst {separator} Example Co"))
    job = vacancy()
    export_all([], [job], preferences, BatchStats(), [])
    assert job.blocker and APPLIED_REASON in job.blocker_reasons
    entry = next(iter(load_application_history(preferences).evidence.values()))
    assert entry.company == "Example Co" and entry.identity.source_id == "123"
    assert entry.match_method == "title_company"


def test_role_company_subject_does_not_resolve_multiple_requisitions(preferences):
    history = ApplicationHistory(evidence={"fixture": ApplicationEvidence(title="Business Analyst — Example Co")})
    jobs = [vacancy("123"), vacancy("456")]
    apply_application_history(jobs, preferences, history=history, resolve_unmatched=True)
    assert not any(job.blocker for job in jobs)
    assert history.evidence["fixture"].identity is None


def test_explicit_company_preserves_a_role_title_containing_a_dash(preferences):
    history = ApplicationHistory(
        evidence={"fixture": ApplicationEvidence(title="Business Analyst - Integrations", company="Example Co")}
    )
    jobs = [vacancy("123", title="Business Analyst - Integrations"), vacancy("456")]
    apply_application_history(jobs, preferences, history=history, resolve_unmatched=True)
    assert jobs[0].blocker and not jobs[1].blocker


@pytest.mark.parametrize("subject,company", [("Business Analyst - ", None), ("Business Analyst", "!!!")])
def test_empty_company_identity_cannot_resolve_by_title_alone(preferences, subject, company):
    history = ApplicationHistory(evidence={"fixture": ApplicationEvidence(title=subject, company=company)})
    job = vacancy(company=None)
    apply_application_history([job], preferences, history=history, resolve_unmatched=True)
    assert not job.blocker
    assert history.evidence["fixture"].identity is None


def test_partial_preview_does_not_resolve_ambiguous_unmatched_history(preferences):
    save_history(preferences, ApplicationEvidence(title="Business Analyst", company="Example Co"))
    jobs = [vacancy("456")]
    apply_application_history(jobs, preferences)
    assert not jobs[0].blocker


def test_unresolved_email_is_matched_when_vacancy_enters_authoritative_pipeline(preferences):
    raw = mail("Business Analyst at LinkedIn Fixture", "We received your application.")
    sync(preferences, {"1": raw})
    assert next(iter(load_application_history(preferences).evidence.values())).identity is None
    paths = seed_sources(preferences)
    assert "linkedin.com/jobs/view/9001" not in paths["combined_shortlist"].read_text()
    identity = next(iter(load_application_history(preferences).evidence.values())).identity
    assert identity.source_url == "https://www.linkedin.com/jobs/view/9001"


def test_application_sync_is_included_in_alert_workflow_without_resetting_history(preferences, monkeypatch):
    from job_assistant.application_email import ApplicationSyncResult
    from job_assistant.email_ingestion import sync_email_alerts
    from tests.test_email_ingestion import FakeIMAP

    calls = []

    def application_sync(p, **kwargs):
        calls.append(kwargs)
        return ApplicationSyncResult(recorded_messages=3)

    monkeypatch.setattr("job_assistant.application_email.sync_application_emails", application_sync)
    monkeypatch.setattr(
        "job_assistant.email_ingestion.load_email_settings",
        lambda: {
            "host": "fixture",
            "port": 993,
            "user": "fixture",
            "password": "fixture",
            "mailbox": "JobAlerts",
        },
    )
    result = sync_email_alerts(
        preferences,
        since_days=7,
        full_refresh=True,
        dry_run=True,
        include_applications=True,
        imap_factory=lambda *a: FakeIMAP({}),
    )
    assert len(calls) == 1 and calls[0]["dry_run"] is True
    assert "rescan" not in calls[0] and "since_days" not in calls[0]
    assert result.application_messages_count == 3


@pytest.mark.parametrize("contents", ["{", "{}", '{"schema_version":99,"evidence":{},"processed_uids":{}}'])
def test_corrupt_history_stops_rebuild_instead_of_resurrecting_applied_jobs(preferences, contents):
    path = output_paths(preferences)["application_history"]
    path.parent.mkdir(parents=True)
    path.write_text(contents)
    with pytest.raises(StoreError):
        rebuild_from_authoritative_sources(preferences)
    assert path.read_text() == contents


def test_missing_or_unresolved_history_is_visible_in_published_shortlist(preferences):
    paths = seed_sources(preferences)
    summary = rebuild_from_authoritative_sources(preferences)
    assert summary["application_history_status"] == "missing"
    assert "Application history has not been synced" in paths["combined_shortlist"].read_text()
    save_history(preferences, ApplicationEvidence(title="Business Analyst", company="Unmatched Co"))
    summary = rebuild_from_authoritative_sources(preferences)
    assert summary["application_history_status"] == "loaded"
    assert summary["application_unresolved_count"] == 1
    assert "could not be matched" in paths["combined_shortlist"].read_text()
    assert "has not been synced" not in paths["combined_shortlist"].read_text()


def test_applied_job_stays_out_of_rebuild_source_and_deduplicated_shortlists(preferences, monkeypatch):
    paths = seed_sources(preferences)
    sync(preferences, {"1": mail(body="Thank you for applying. https://www.linkedin.com/jobs/view/9001")})
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    runner = CliRunner()
    for args in (["shortlist"], ["shortlist", "--source", "li"], ["shortlist-deduplicated"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
    assert "linkedin.com/jobs/view/9001" not in paths["combined_shortlist"].read_text()
    assert "linkedin.com/jobs/view/9001" not in paths["linkedin_shortlist"].read_text()
    assert "linkedin.com/jobs/view/9001" not in paths["deduplicated_shortlist"].read_text()
    assert len(load_application_history(preferences).evidence) == 1


def test_dedicated_cli_reads_only_application_reader_and_rebuilds(preferences, monkeypatch):
    seed_sources(preferences)
    client = Gmail({"1": mail(body="Thank you for applying. https://www.linkedin.com/jobs/view/9001")}, preferences)
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr(
        "job_assistant.cli.sync_application_emails",
        lambda p, **kw: sync_application_emails(
            p,
            **kw,
            imap_factory=lambda *args: client,
        ),
    )
    monkeypatch.setattr("job_assistant.cli.sync_email_alerts", lambda *a, **kw: pytest.fail("Must not read alerts"))
    result = CliRunner().invoke(app, ["email-applications-sync"])
    assert result.exit_code == 0, result.output
    assert "new evidence=1" in result.output
    assert "linkedin.com/jobs/view/9001" not in output_paths(preferences)["combined_shortlist"].read_text()


def test_user_confirmed_application_is_offline_idempotent_and_retained(preferences, monkeypatch):
    paths = seed_sources(preferences)
    original = paths["manual_imports"].read_bytes()
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    monkeypatch.setattr("job_assistant.cli.sync_application_emails", lambda *a, **kw: pytest.fail("No email access"))
    runner = CliRunner()
    for _ in range(2):
        result = runner.invoke(app, ["application-record", "https://www.linkedin.com/jobs/view/9001"])
        assert result.exit_code == 0, result.output
        assert "linkedin.com/jobs/view/9001" not in paths["combined_shortlist"].read_text()
    history = load_application_history(preferences)
    assert len(history.evidence) == 1
    assert next(iter(history.evidence.values())).evidence_source == "user"
    assert paths["manual_imports"].read_bytes() == original


def test_invalid_application_url_does_not_modify_history(preferences, monkeypatch):
    monkeypatch.setattr("job_assistant.cli.load_preferences", lambda: preferences)
    result = CliRunner().invoke(app, ["application-record", "https://example.test/unrelated"])
    assert result.exit_code == 1
    assert not output_paths(preferences)["application_history"].exists()
