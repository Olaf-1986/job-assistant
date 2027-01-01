"""Offline integration checks at the boundaries between ingestion, selection and delivery."""

import os
import time
from datetime import UTC, datetime
from itertools import permutations
from pathlib import Path

import pytest
from job_assistant import application_history, cli, deduplicate
from job_assistant.application_history import ApplicationEvidence, ApplicationHistory
from job_assistant.config import load_preferences
from job_assistant.deduplicate import deduplicate_vacancies, vacancy_identity_keys
from job_assistant.filters import apply_filters
from job_assistant.models import NormalizedVacancy
from job_assistant.normalize import normalize_record
from job_assistant.paths import output_paths
from job_assistant.persistence import rebuild_from_authoritative_sources
from job_assistant.shortlist import sorted_shortlist
from job_assistant.shortlist_history import ShortlistHistory
from job_assistant.telegram_parser import parse_telegram_message
from job_assistant.utils import read_json_strict, write_json
from typer.testing import CliRunner

from tests.fixtures.headhunter_records import REMOTE_BA
from tests.fixtures.telegram_messages import MULTIPLE_VACANCIES


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    prefs = load_preferences()
    prefs.outputs.directory = str(tmp_path / "out")
    monkeypatch.setattr(cli, "load_preferences", lambda: prefs)
    return prefs


def job(i, **kwargs):
    fields = dict(
        source="manual",
        source_id=str(i),
        title="Analyst",
        normalized_title="analyst",
        company="Fixture",
        source_url=f"https://jobs.example.test/{i}",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return NormalizedVacancy(**(fields | kwargs))


def test_multi_opening_post_survives_publication_and_next_delivery(prefs):
    prefs.run.shortlist_size = 1
    paths = output_paths(prefs)
    records = parse_telegram_message(MULTIPLE_VACANCIES, prefs).target_records
    assert len(records) == 2
    write_json(paths["telegram_raw"], records)
    delivered = set()
    for count in [1, 1, 0]:
        summary = rebuild_from_authoritative_sources(prefs)
        assert summary["normalized_records"] == 2
        assert summary["shortlist_count"] == count
        for line in paths["combined_shortlist"].read_text().splitlines():
            if line.startswith("- Vacancy URL: "):
                delivered.add(line.split(": ", 1)[1])
    assert delivered == {r["apply_url"] for r in records}


def test_recruiter_handle_is_not_identity_but_provider_job_is():
    a = job(1, source="telegram", apply_url="https://t.me/shared_recruiter")
    b = job(2, source="telegram", apply_url=a.apply_url)
    assert len(deduplicate_vacancies([a, b])[0]) == 2
    for v in [a, b]:
        v.apply_url = "https://hh.ru/vacancy/123"
    assert len(deduplicate_vacancies([a, b])[0]) == 1


def test_cross_provider_merge_never_manufactures_primary_id():
    left = job(1, source="headhunter", source_id=None)
    right = job(71, source="linkedin", source_url=left.source_url)
    unrelated = job(71, source="headhunter")
    result, count = deduplicate_vacancies([left, right, unrelated])
    assert count == 1 and len(result) == 2
    assert "id:linkedin:71" in vacancy_identity_keys(result[0])
    assert "id:headhunter:71" not in vacancy_identity_keys(result[0])


@pytest.mark.parametrize("order", list(permutations([0, 1])))
def test_fuzzy_seen_candidate_is_not_evidence_of_another_delivery(order):
    words = [f"word{i}" for i in range(50)]
    a = job(1, description_text=" ".join(words))
    words[0] = "firstchange"
    b = job(2, description_text=" ".join(words))
    words[1] = "secondchange"
    c = job(3, description_text=" ".join(words))
    history = ShortlistHistory(schema_version=1, keys=set(), reposts={})
    history.remember(a)
    original = history.payload()
    history.mark([[b, c][i] for i in order])
    history.mark([c])
    assert b.previously_exported and not c.previously_exported
    assert history.payload() == original


@pytest.mark.parametrize(
    ("cmd", "target"), [("shortlist", "combined_shortlist"), ("shortlist-deduplicated", "deduplicated_shortlist")]
)
def test_direct_retry_keeps_the_recovered_final_report(prefs, monkeypatch, cmd, target):
    paths = output_paths(prefs)
    write_json(paths["raw"], [{"record": REMOTE_BA}])
    runner = CliRunner()
    replace = os.replace

    def interrupt(src, dst):
        if Path(dst) == paths["shortlist_history"]:
            raise OSError("fixture interruption")
        return replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", interrupt)
        assert runner.invoke(cli.app, [cmd]).exit_code == 1
    retry = runner.invoke(cli.app, [cmd])
    assert "recovered" in retry.output.lower()
    assert REMOTE_BA["alternate_url"] in paths[target].read_text()
    assert (paths["dir"] / ".publication.json").exists() is False
    assert runner.invoke(cli.app, [cmd]).exit_code == 0
    assert REMOTE_BA["alternate_url"] not in paths[target].read_text()


def test_deduplicated_report_commits_new_application_binding(prefs):
    paths = output_paths(prefs)
    evidence = ApplicationEvidence(title=REMOTE_BA["name"], company=REMOTE_BA["employer"]["name"])
    write_json(paths["application_history"], ApplicationHistory(evidence={"test": evidence}).model_dump(mode="json"))
    write_json(paths["raw"], [{"record": REMOTE_BA}])
    result = CliRunner().invoke(cli.app, ["shortlist-deduplicated"])
    assert result.exit_code == 0, result.output
    entry = application_history.load_application_history(prefs).evidence["test"]
    assert entry.identity is not None and entry.identity.source_id == REMOTE_BA["id"]
    assert REMOTE_BA["alternate_url"] not in paths["deduplicated_shortlist"].read_text()


def test_rebuild_reads_application_evidence_once(prefs, monkeypatch):
    target = output_paths(prefs)["application_history"]
    calls = []
    original = Path.read_text

    def counted(self, *args, **kwargs):
        if self == target:
            calls.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    rebuild_from_authoritative_sources(prefs, headhunter_raw=[{"record": REMOTE_BA}])
    assert len(calls) == 1


def test_manual_import_validates_new_record_before_writing(prefs, tmp_path):
    text = tmp_path / "fixture.txt"
    text.write_text("Business Analyst\nRequirements analysis and documentation.")
    paths = output_paths(prefs)
    write_json(paths["manual_imports"], [])
    before = paths["manual_imports"].read_bytes()

    def run(url):
        return CliRunner().invoke(cli.app, ["import-manual", "--source", "linkedin", "--file", str(text), "--url", url])

    assert run(" ").exit_code != 0 and paths["manual_imports"].read_bytes() == before
    for _ in range(2):
        assert run("https://www.linkedin.com/jobs/view/123").exit_code == 0
    assert len(read_json_strict(paths["manual_imports"])) == 1


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs process-local timezone control")
def test_naive_posting_rank_uses_utc_independently_of_local_timezone():
    old = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "UTC-4"
        time.tzset()
        a = job(1, publication_date=datetime(2026, 5, 1, 12))
        b = job(2, publication_date=datetime(2026, 5, 1, 11, tzinfo=UTC))
        assert sorted_shortlist([b, a], 2) == [a, b]
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


@pytest.mark.parametrize("reverse", [True, False])
def test_empty_linkedin_capture_does_not_veto_supported_same_job(prefs, reverse):
    raw = {
        "__source": "linkedin",
        "page_url": "https://www.linkedin.com/jobs/view/71",
        "vacancy_title": "Business Analyst",
    }
    blank = normalize_record(raw, "earlier", prefs)
    valid = normalize_record(
        raw | {"visible_text": "Requirements analysis and stakeholder management. Work remotely worldwide."},
        "later",
        prefs,
    )
    assert blank.blocker and not valid.blocker
    merged, count = deduplicate_vacancies([valid, blank] if reverse else [blank, valid])
    filtered = apply_filters(merged, prefs)[0]
    assert count == 1 and not filtered.blocker and filtered.work_mode == "remote"


def test_different_repost_groups_do_not_require_pairwise_text_comparisons(monkeypatch):
    original = deduplicate._near_identical_company_title_description
    calls = []

    def count(a, b):
        calls.append((a.company, b.company))
        return original(a, b)

    monkeypatch.setattr(deduplicate, "_near_identical_company_title_description", count)
    jobs = [job(i, company=f"Co {i}") for i in range(60)]
    assert len(deduplicate_vacancies(jobs)[0]) == len(jobs)
    assert not calls


def test_damaged_email_queue_is_not_replaced_or_moved_during_preview_or_capture(prefs):
    from job_assistant.linkedin_queue import load_queue
    from job_assistant.persistence import read_linkedin_manual_raw
    from job_assistant.raw_store import StoreError

    path = output_paths(prefs)["email_candidates"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{unfinished")
    for reader in (load_queue, read_linkedin_manual_raw):
        with pytest.raises(StoreError):
            reader(prefs)
        assert path.read_bytes() == b"{unfinished" and not list(path.parent.glob("*.corrupt-*"))


def test_recapture_can_fill_an_empty_saved_linkedin_body(prefs):
    from job_assistant.capture import ManualCapturePayload, process_manual_capture

    url = "https://www.linkedin.com/jobs/view/71"
    payload = ManualCapturePayload(
        page_url=url,
        document_title="Business Analyst",
        visible_text="",
        hostname="www.linkedin.com",
        captured_at="2026-05-01T00:00:00Z",
        source_label="linkedin",
    )
    process_manual_capture(prefs, payload)
    body = "Requirements analysis and stakeholder management. Work remotely worldwide."
    process_manual_capture(
        prefs, payload.model_copy(update={"visible_text": body, "captured_at": "2026-05-02T00:00:00Z"})
    )
    (saved,) = read_json_strict(output_paths(prefs)["manual_imports"])
    assert saved["record"]["visible_text"] == body
    (record,) = read_json_strict(output_paths(prefs)["combined_json"])
    assert not record["blocker"]
