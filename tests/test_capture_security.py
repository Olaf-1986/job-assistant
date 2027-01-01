from __future__ import annotations

import asyncio
import sys
import time
from types import SimpleNamespace

import fastapi.routing
import httpx
import pytest
from job_assistant.capture import create_app, run_capture_server
from job_assistant.config import load_preferences
from job_assistant.utils import read_json


@pytest.fixture(autouse=True)
def run_fastapi_sync_endpoints_inline(monkeypatch):
    async def run_inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(fastapi.routing, "run_in_threadpool", run_inline)


def post_to_app(app, url: str, base_url: str, **kwargs) -> httpx.Response:
    async def post() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
            return await client.post(url, **kwargs)

    return asyncio.run(post())


def capture_payload() -> dict[str, str]:
    return {
        "page_url": "https://linkedin.test/jobs/1",
        "document_title": "Synthetic capture",
        "visible_text": "Requirements analysis",
        "selected_text": "",
        "hostname": "linkedin.test",
        "captured_at": "2026-01-01T00:00:00Z",
        "source_label": "linkedin",
    }


def test_token_is_loaded_once_and_original_value_survives_provider_changes(monkeypatch):
    calls: list[int] = []

    def get_token() -> str:
        calls.append(1)
        return "synthetic-original-token"

    monkeypatch.setattr("job_assistant.capture.get_or_create_token", get_token)
    monkeypatch.setattr(
        "job_assistant.capture.process_manual_capture",
        lambda *args, **kwargs: {"status": "saved"},
    )
    app = create_app()
    monkeypatch.setattr(
        "job_assistant.capture.get_or_create_token",
        lambda: (_ for _ in ()).throw(AssertionError("token provider called per request")),
    )

    for host in ("localhost", "127.0.0.1:8765"):
        response = post_to_app(
            app,
            "/api/v1/manual-capture",
            f"http://{host}",
            json=capture_payload(),
            headers={"x-job-assistant-token": "synthetic-original-token"},
        )
        assert response.status_code == 200
    assert len(calls) == 1


def test_token_file_changes_do_not_rotate_active_token(monkeypatch, tmp_path):
    token_path = tmp_path / "capture_token"
    token_path.write_text("synthetic-original-token", encoding="utf-8")
    monkeypatch.setattr("job_assistant.capture.TOKEN_PATH", token_path)
    monkeypatch.setattr(
        "job_assistant.capture.process_manual_capture",
        lambda *args, **kwargs: {"status": "saved"},
    )
    app = create_app()
    token_path.unlink()

    valid = post_to_app(
        app,
        "/api/v1/manual-capture",
        "http://localhost",
        json=capture_payload(),
        headers={"x-job-assistant-token": "synthetic-original-token"},
    )
    token_path.write_text("synthetic-replacement-token", encoding="utf-8")
    invalid = post_to_app(
        app,
        "/api/v1/manual-capture",
        "http://localhost",
        json=capture_payload(),
        headers={"x-job-assistant-token": "synthetic-replacement-token"},
    )
    assert valid.status_code == 200
    assert invalid.status_code == 401


def test_run_capture_server_loads_token_only_through_create_app(monkeypatch, capsys):
    calls: list[int] = []
    uvicorn_calls: list[tuple[tuple, dict]] = []

    def get_token() -> str:
        calls.append(1)
        return "synthetic-run-token"

    monkeypatch.setattr("job_assistant.capture.get_or_create_token", get_token)

    def fake_run(*args, **kwargs):
        uvicorn_calls.append((args, kwargs))

    fake_uvicorn = SimpleNamespace(run=fake_run)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    run_capture_server()

    assert calls == [1]
    assert len(uvicorn_calls) == 1
    assert uvicorn_calls[0][1] == {"host": "127.0.0.1", "port": 8765}
    assert "synthetic-run-token" not in capsys.readouterr().out


def test_trusted_hosts_and_ports_are_accepted(monkeypatch):
    monkeypatch.setattr("job_assistant.capture.get_or_create_token", lambda: "synthetic-token")
    monkeypatch.setattr(
        "job_assistant.capture.process_manual_capture",
        lambda *args, **kwargs: {"status": "saved"},
    )
    app = create_app()

    for host in ("localhost", "localhost:8765", "127.0.0.1", "127.0.0.1:8765"):
        response = post_to_app(
            app,
            "/api/v1/manual-capture",
            f"http://{host}",
            json=capture_payload(),
            headers={"x-job-assistant-token": "synthetic-token"},
        )
        assert response.status_code == 200


def test_untrusted_host_is_rejected_before_capture_processing(monkeypatch):
    monkeypatch.setattr("job_assistant.capture.get_or_create_token", lambda: "synthetic-token")
    processed = []
    monkeypatch.setattr(
        "job_assistant.capture.process_manual_capture",
        lambda *args, **kwargs: processed.append(True),
    )
    app = create_app()

    response = post_to_app(
        app,
        "/api/v1/manual-capture",
        "http://malicious.example",
        json=capture_payload(),
        headers={"x-job-assistant-token": "synthetic-token"},
    )

    assert response.status_code == 400
    assert processed == []
    assert "synthetic-token" not in response.text


def test_concurrent_captures_retain_every_linkedin_manual_import(monkeypatch, tmp_path):
    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )
    monkeypatch.setattr("job_assistant.capture.get_or_create_token", lambda: "synthetic-token")
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)

    from job_assistant.capture import write_json as original_write_json

    def delayed_write_json(path, data):
        time.sleep(0.05)
        original_write_json(path, data)

    monkeypatch.setattr("job_assistant.capture.write_json", delayed_write_json)
    app = create_app()

    async def capture_all() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/manual-capture",
                        json={
                            **capture_payload(),
                            "vacancy_title": title,
                            "page_url": f"https://www.linkedin.com/jobs/view/{index}",
                        },
                        headers={"x-job-assistant-token": "synthetic-token"},
                    )
                    for index, title in enumerate(("First capture", "Second capture"), start=1)
                ]
            )

    responses = asyncio.run(capture_all())
    manual_imports = read_json(preferences.outputs.output_dir() / preferences.outputs.manual_imports_file, [])

    assert [response.status_code for response in responses] == [200, 200]
    assert {item["record"]["vacancy_title"] for item in manual_imports} == {"First capture", "Second capture"}


@pytest.mark.parametrize("include_source", [True, False])
def test_other_capture_is_rejected_without_touching_storage(monkeypatch, tmp_path, include_source):
    from job_assistant.paths import output_paths
    from job_assistant.utils import write_json

    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )
    monkeypatch.setattr("job_assistant.capture.get_or_create_token", lambda: "synthetic-token")
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    paths = output_paths(preferences)
    old_other = {
        "query": "manual_capture",
        "record": {
            "__source": "manual_capture",
            "source_label": "other",
            "page_url": "https://legacy.test/jobs/old",
            "visible_text": "Preserved legacy record",
        },
    }
    write_json(paths["manual_imports"], [old_other])
    before = paths["manual_imports"].read_bytes()
    monkeypatch.setattr(
        "job_assistant.capture.process_manual_capture",
        lambda *args, **kwargs: pytest.fail("rejected source reached capture processing"),
    )
    app = create_app()
    payload = capture_payload()
    payload["source_label"] = "other"
    if not include_source:
        payload.pop("source_label")

    response = post_to_app(
        app,
        "/api/v1/manual-capture",
        "http://localhost",
        json=payload,
        headers={"x-job-assistant-token": "synthetic-token"},
    )

    assert response.status_code == 422
    assert "other" in response.json()["detail"]
    assert paths["manual_imports"].read_bytes() == before
    assert not paths["combined_json"].exists()


@pytest.mark.parametrize("source", ["headhunter", "greenhouse", "lever"])
def test_unsupported_capture_source_is_rejected_before_writing(monkeypatch, source):
    monkeypatch.setattr("job_assistant.capture.get_or_create_token", lambda: "synthetic-token")
    monkeypatch.setattr("job_assistant.capture.process_manual_capture", lambda *a, **kw: pytest.fail("capture write"))
    response = post_to_app(
        create_app(),
        "/api/v1/manual-capture",
        "http://localhost",
        json={**capture_payload(), "source_label": source},
        headers={"x-job-assistant-token": "synthetic-token"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "source_fields",
    [
        {"__source": "manual_capture", "source_label": "other"},
        {"source_label": "other"},
        {"manual_source": "other"},
    ],
)
def test_saved_other_record_does_not_block_linkedin_capture(monkeypatch, tmp_path, source_fields):
    from job_assistant.linkedin_queue import mark_linkedin_manual_expired
    from job_assistant.paths import output_paths
    from job_assistant.utils import write_json

    preferences = load_preferences()
    preferences = preferences.model_copy(
        update={"outputs": preferences.outputs.model_copy(update={"directory": str(tmp_path / "output")})}
    )
    monkeypatch.setattr("job_assistant.capture.get_or_create_token", lambda: "synthetic-token")
    monkeypatch.setattr("job_assistant.capture.load_preferences", lambda: preferences)
    paths = output_paths(preferences)
    old_other = {
        "query": "manual_capture",
        "record": {
            **source_fields,
            "page_url": "https://www.linkedin.com/jobs/view/321",
            "visible_text": "Preserved legacy record",
        },
    }
    write_json(paths["manual_imports"], [old_other])
    app = create_app()

    response = post_to_app(
        app,
        "/api/v1/manual-capture",
        "http://localhost",
        json={
            **capture_payload(),
            "hostname": "www.linkedin.com",
            "page_url": old_other["record"]["page_url"],
            "vacancy_title": "Synthetic LinkedIn Analyst",
            "visible_text": "Business analysis requirements stakeholder collaboration and process mapping. " * 4,
        },
        headers={"x-job-assistant-token": "synthetic-token"},
    )

    stored = read_json(paths["manual_imports"])
    combined = read_json(paths["combined_json"])
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "saved"
    assert stored[0] == old_other
    assert len(stored) == 2
    assert [item["source"] for item in combined] == ["linkedin"]
    assert mark_linkedin_manual_expired(preferences, "321")
    old, new = read_json(paths["manual_imports"])
    assert old == old_other
    assert new["record"]["linkedin_status"] == "expired"
