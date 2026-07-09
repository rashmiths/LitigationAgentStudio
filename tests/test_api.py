"""HTTP layer tests — routing, request/response shape, error mapping.

Agents + ingest are mocked so these run offline (no DB, no cloud). The real
agent logic is covered by the other test modules.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import lit_agent_studio.api.app as api
from lit_agent_studio.api.app import app
from lit_agent_studio.ingest import IngestedFile

client = TestClient(app)

CASE = "11111111-1111-1111-1111-111111111111"
FILE = "22222222-2222-2222-2222-222222222222"


class FakeNormalizer:
    def normalize_file(self, ctx, fid):
        return {"pages_total": 3, "pages_ocr": 3}

    def run(self, ctx):
        return SimpleNamespace(status="done", stats={"files_done": 1})


class FakeAnnexurizer:
    def run_structural(self, ctx, fid):
        return ["s1", "s2", "s3"]

    def run_enrich(self, ctx, fid):
        return 3

    def run_complete(self, ctx, fid):
        return uuid.UUID(CASE), {"segments": 3, "enriched": 3, "standalone": 1}


@pytest.fixture
def mocked(monkeypatch):
    # Bypass real DB/cloud context + agent construction.
    monkeypatch.setattr(api, "_ctx", lambda case_id: object())
    monkeypatch.setattr(api, "build_normalizer", lambda ctx=None: FakeNormalizer())
    monkeypatch.setattr(api, "build_annexurizer", lambda ctx=None: FakeAnnexurizer())


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_create_case(monkeypatch):
    captured = {}

    def _create(name, **intake):
        captured.update(name=name, **intake)
        return uuid.UUID(CASE)

    monkeypatch.setattr(api.intake_service, "create_case", _create)
    r = client.post(
        "/cases",
        json={"name": "Acme v. Beta", "acting_for": "claimant",
              "client_party": "Acme", "opposing_party": "Beta",
              "matter_type": "construction_epc"},
    )
    assert r.status_code == 200 and r.json()["case_id"] == CASE
    assert captured["acting_for"] == "claimant" and captured["client_party"] == "Acme"


def test_create_case_bad_enum_returns_400(monkeypatch):
    def _create(name, **intake):
        raise ValueError("'nope' is not a valid ActingFor")

    monkeypatch.setattr(api.intake_service, "create_case", _create)
    r = client.post("/cases", json={"name": "X", "acting_for": "nope"})
    assert r.status_code == 400


def test_update_case(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        api.intake_service, "update_intake",
        lambda cid, **f: captured.update(cid=str(cid), **f),
    )
    r = client.patch(f"/cases/{CASE}", json={"forum": "Commercial Court, Bengaluru"})
    assert r.status_code == 200
    assert captured["forum"] == "Commercial Court, Bengaluru"


def test_get_case(monkeypatch):
    monkeypatch.setattr(
        api.reads, "get_case",
        lambda cid: {"case_id": CASE, "name": "X", "profile": {"matter_type": "property"}},
    )
    r = client.get(f"/cases/{CASE}")
    assert r.status_code == 200 and r.json()["profile"]["matter_type"] == "property"


def test_register_file(monkeypatch):
    monkeypatch.setattr(
        api, "_register_gcs_object",
        lambda key: IngestedFile(uuid.UUID(FILE), "gs://b/k", "sha", uuid.UUID(CASE)),
    )
    r = client.post("/files/register", json={"name": f"cases/{CASE}/raw/{FILE}/x.pdf"})
    body = r.json()
    assert r.status_code == 200
    assert body["case_id"] == CASE and body["source_file_id"] == FILE


def test_register_file_bad_key(monkeypatch):
    def _raise(key):
        raise ValueError("not a raw upload")

    monkeypatch.setattr(api, "_register_gcs_object", _raise)
    r = client.post("/files/register", json={"name": "junk/key"})
    assert r.status_code == 400


def test_normalize_one_file(mocked):
    r = client.post("/normalize", json={"case_id": CASE, "file_id": FILE})
    assert r.status_code == 200 and r.json()["stats"]["pages_ocr"] == 3


def test_normalize_whole_case(mocked):
    r = client.post("/normalize", json={"case_id": CASE})
    assert r.status_code == 200 and r.json()["status"] == "done"


def test_normalize_invalid_uuid_returns_400():
    # No mocking: _uuid() runs before storage is built and rejects bad ids.
    r = client.post("/normalize", json={"case_id": "not-a-uuid", "file_id": FILE})
    assert r.status_code == 400


def test_annexurize_structural(mocked):
    r = client.post("/annexurize/structural", json={"case_id": CASE, "file_id": FILE})
    assert r.status_code == 200 and r.json()["count"] == 3


def test_annexurize_enrich(mocked):
    r = client.post("/annexurize/enrich", json={"case_id": CASE, "file_id": FILE})
    assert r.status_code == 200 and r.json()["enriched"] == 3


def test_annexurize_complete(mocked):
    r = client.post("/annexurize/complete", json={"case_id": CASE, "file_id": FILE})
    assert r.status_code == 200 and r.json()["stats"]["segments"] == 3


def test_annexurize_all(mocked):
    r = client.post("/annexurize", json={"case_id": CASE, "file_id": FILE})
    assert r.status_code == 200 and r.json()["artifact_id"] == CASE


# ── reads (GET output) ────────────────────────────────────────────────────────
def test_get_cases(monkeypatch):
    monkeypatch.setattr(api.reads, "list_cases", lambda: [{"case_id": CASE, "name": "X"}])
    r = client.get("/cases")
    assert r.status_code == 200 and r.json()["cases"][0]["case_id"] == CASE


def test_get_case_segments(monkeypatch):
    monkeypatch.setattr(
        api.reads, "list_segments",
        lambda cid: [{"segment_id": "s1", "label": "Affidavit", "start_page": 1}],
    )
    r = client.get(f"/cases/{CASE}/segments")
    assert r.status_code == 200 and r.json()["segments"][0]["label"] == "Affidavit"


def test_get_segment_404(monkeypatch):
    monkeypatch.setattr(api.reads, "get_segment", lambda sid: None)
    r = client.get(f"/segments/{FILE}")
    assert r.status_code == 404


def test_get_normalized(monkeypatch):
    monkeypatch.setattr(api.reads, "get_normalized", lambda fid: {"page_count": 6})
    r = client.get(f"/files/{FILE}/normalized")
    assert r.status_code == 200 and r.json()["page_count"] == 6


def test_get_annexure_404(monkeypatch):
    monkeypatch.setattr(api.reads, "get_annexure", lambda fid: None)
    r = client.get(f"/files/{FILE}/annexure")
    assert r.status_code == 404


def test_get_segments_invalid_uuid_400():
    r = client.get("/cases/not-a-uuid/segments")
    assert r.status_code == 400
