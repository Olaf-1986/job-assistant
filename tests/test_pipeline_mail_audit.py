from __future__ import annotations

from email.message import EmailMessage

import pytest
from job_assistant import application_email, publication
from job_assistant.connectors.headhunter import HeadHunterBatchStats
from job_assistant.email_ingestion import sync_email_alerts
from job_assistant.models import BatchStats
from job_assistant.paths import output_paths
from job_assistant.raw_store import StoreError
from job_assistant.utils import read_json_strict, write_json

from tests.test_email_ingestion import FakeIMAP, fixture, temp_preferences


@pytest.fixture
def mail_case(tmp_path, monkeypatch):
    preferences = temp_preferences(tmp_path)
    settings = {
        "host": "imap.example.test",
        "port": 993,
        "user": "first@example.test",
        "password": "fixture",
        "mailbox": "JobAlerts",
    }
    for module in ("email_ingestion", "application_email"):
        monkeypatch.setattr(f"job_assistant.{module}.load_email_settings", lambda: settings)
    return preferences, output_paths(preferences), settings


def hh_success(job_id):
    return {"id": job_id, "name": "Business Analyst", "description": "Requirements analysis."}, BatchStats(
        requests_made=1,
        raw_records_received=1,
    )


def test_failed_hh_retries_without_the_old_mail_and_does_not_resurrect_after_replacement(mail_case):
    preferences, paths, _ = mail_case
    first = sync_email_alerts(
        preferences,
        30,
        imap_factory=lambda *args: FakeIMAP({"1": fixture("gmail_job_alert_hh_failed.eml")}),
        hh_lookup=lambda job_id: (None, BatchStats(complete=False, errors=["fixture timeout"])),
    )
    assert first.stats.errors == ["fixture timeout"]
    assert first.candidates[0]["status"] == "hh_lookup_failed"
    assert not paths["raw"].exists()

    def empty(*args):
        return FakeIMAP({})

    second = sync_email_alerts(preferences, 1, imap_factory=empty, hh_lookup=hh_success)
    assert second.processed_message_count == 0
    assert second.candidates[0]["status"] == "imported"
    assert read_json_strict(paths["raw"]) == second.headhunter_raw

    def never(job_id):
        pytest.fail("Completed candidate must not be replayed")

    sync_email_alerts(preferences, 1, imap_factory=empty, hh_lookup=never, headhunter_snapshot=[])
    sync_email_alerts(preferences, 1, imap_factory=empty, hh_lookup=never)
    assert read_json_strict(paths["raw"]) == []


@pytest.mark.parametrize("durable", [False, True])
def test_alert_publication_retries_on_both_sides_of_journal_commit(mail_case, monkeypatch, durable):
    preferences, paths, _ = mail_case
    lookups = []

    def lookup(job_id):
        lookups.append(job_id)
        return hh_success(job_id)

    def run():
        return sync_email_alerts(
            preferences,
            30,
            imap_factory=lambda *args: FakeIMAP({"1": fixture("gmail_job_alert_multipart.eml")}),
            hh_lookup=lookup,
            headhunter_snapshot=[],
        )

    if durable:
        original = publication.write_bytes
        fail_at = paths["email_state"]
        function = "write_bytes"
    else:
        original = publication.write_json
        fail_at = paths["dir"] / publication.JOURNAL
        function = "write_json"

    def fail_at_boundary(path, payload):
        if path == fail_at:
            raise PermissionError("fixture interrupted publication")
        original(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(publication, function, fail_at_boundary)
        with pytest.raises(publication.PublicationError):
            run()
    journal = paths["dir"] / publication.JOURNAL
    assert journal.exists() is durable
    assert not paths["email_state"].exists()
    if durable:
        # This retry is a fresh email-only invocation, not a newer HH snapshot.
        result = sync_email_alerts(
            preferences,
            30,
            imap_factory=lambda *args: FakeIMAP({"1": fixture("gmail_job_alert_multipart.eml")}),
            hh_lookup=lookup,
        )
    else:
        assert not paths["raw"].exists()
        result = run()
    assert result.processed_message_count == (0 if durable else 1)
    assert lookups == (["123"] if durable else ["123", "123"])
    assert not journal.exists()
    assert len(read_json_strict(paths["raw"])) == 1
    assert read_json_strict(paths["raw"])[0]["record"]["id"] == "123"
    assert {item["status"] for item in read_json_strict(paths["email_candidates"])} == {"imported", "pending"}
    assert "linkedin.com/jobs/view/111" in paths["linkedin_email_queue"].read_text(encoding="utf-8")


def test_alert_checkpoint_ignores_legacy_uid_and_message_id_but_keeps_candidates(mail_case):
    preferences, paths, settings = mail_case
    legacy = {
        "source": "linkedin",
        "external_id": "77",
        "status": "processed",
        "canonical_url": "https://www.linkedin.com/jobs/view/77",
    }
    mid = "<reused@example.test>"
    write_json(paths["email_candidates"], [legacy])
    write_json(paths["email_state"], {"processed_uids": {"JobAlerts": ["1"]}, "processed_message_ids": [mid]})

    def run(job_id, validity):
        message = EmailMessage()
        message["Message-ID"] = mid
        message.set_content(f"https://www.linkedin.com/jobs/view/{job_id}")
        return sync_email_alerts(
            preferences,
            30,
            imap_factory=lambda *args: FakeIMAP({"1": message.as_bytes()}, validity=validity),
        )

    assert run(81, b"1").processed_message_count == 1
    assert run(81, b"1").processed_message_count == 0
    assert run(82, b"2").processed_message_count == 1
    settings["user"] = "second@example.test"
    assert run(83, b"2").processed_message_count == 1
    saved = read_json_strict(paths["email_candidates"])
    assert legacy in saved
    assert {item["external_id"] for item in saved} == {"77", "81", "82", "83"}
    with pytest.raises(RuntimeError, match="email_uidvalidity_missing"):
        run(84, None)
    assert read_json_strict(paths["email_candidates"]) == saved


def test_restricted_application_failure_has_no_fallback_and_keeps_alerts_independent(mail_case):
    preferences, paths, _ = mail_case

    class UnsupportedGmail(FakeIMAP):
        def capability(self):
            return "OK", [b"IMAP4rev1"]

        def uid(self, *args):
            pytest.fail("Unsupported application search must not fall back")

    alerts = FakeIMAP({"1": fixture("gmail_job_alert_multipart.eml")})
    clients = iter([UnsupportedGmail({}), alerts])
    result = sync_email_alerts(
        preferences,
        30,
        include_applications=True,
        imap_factory=lambda *args: next(clients),
        hh_lookup=hh_success,
    )
    assert result.processed_message_count == 1
    assert any("application_search_unsupported" in error for error in result.stats.errors)
    assert ("select", "JobAlerts", True) in alerts.commands
    assert not paths["application_history"].exists()
    assert len(read_json_strict(paths["email_candidates"])) == 2


@pytest.mark.parametrize(
    "error", [StoreError("bad history"), publication.PublicationError("bad journal"), PermissionError("storage I/O")]
)
def test_application_storage_failure_is_not_swallowed(mail_case, monkeypatch, error):
    preferences, paths, _ = mail_case

    def broken_store(*args):
        raise error

    monkeypatch.setattr(application_email, "load_application_history", broken_store)
    with pytest.raises(publication.PublicationError if isinstance(error, OSError) else type(error)):
        sync_email_alerts(
            preferences,
            30,
            include_applications=True,
            imap_factory=lambda *args: pytest.fail("Stop before accessing either mailbox"),
        )
    assert not paths["email_state"].exists()


def test_hh_access_stop_leaves_email_candidates_pending_for_later_sync(mail_case):
    preferences, _, _ = mail_case
    mail = EmailMessage()
    mail.set_content("https://hh.ru/vacancy/201\nhttps://hh.ru/vacancy/202")

    def factory(*args):
        return FakeIMAP({"1": mail.as_bytes()})

    attempted = []

    def blocked(job_id):
        attempted.append(job_id)
        return None, HeadHunterBatchStats(complete=False, access_blocked=True, errors=["fixture access stop"])

    result = sync_email_alerts(preferences, 30, imap_factory=factory, hh_lookup=blocked, hh_access_blocked=True)
    assert attempted == []
    assert {item["status"] for item in result.candidates} == {"pending_hh_lookup"}
    result = sync_email_alerts(preferences, 30, imap_factory=factory, hh_lookup=blocked)
    assert len(attempted) == 1
    assert {item["status"] for item in result.candidates} == {"pending_hh_lookup", "hh_lookup_failed"}
    assert len(sync_email_alerts(preferences, 30, imap_factory=factory, hh_lookup=hh_success).headhunter_raw) == 2
