"""Unhappy-path handling: OCR-failure flag + corrupt-sidecar fallback."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

from lit_agent_studio.agents.base import AgentContext
from lit_agent_studio.agents.normalizer.agent import NormalizerAgent
from lit_agent_studio.agents.normalizer.extractors.base import RawPage
from lit_agent_studio.agents.normalizer.schemas import ExtractionMethod


class _Raising:
    """OCR tool whose call always fails (e.g. auth/config error)."""

    name = "ocr"

    def run(self, req):
        raise RuntimeError("Document AI permission denied")


class _OkLang:
    name = "language_detect"

    def run(self, req):
        return SimpleNamespace(languages=[])


class _Dummy:
    def run(self, req):
        raise AssertionError("should not be called")


class _Storage:
    """Minimal storage stub returning canned bytes for get_bytes."""

    def __init__(self, data=None, raise_on_get=False):
        self._data = data
        self._raise = raise_on_get

    def get_bytes(self, key):
        if self._raise:
            raise RuntimeError("blob unreadable")
        return self._data


def _agent(ocr):
    return NormalizerAgent({"file_read": _Dummy(), "ocr": ocr, "language_detect": _OkLang()})


def _ctx(storage):
    return AgentContext(case_id=uuid.uuid4(), storage=storage, artifacts=object())


def test_resolve_page_flags_ocr_call_failure():
    agent = _agent(_Raising())
    raw = RawPage(needs_ocr=True, image_png=b"PNGDATA", source_page_in_origin=1)
    res = agent._resolve_page(_ctx(_Storage()), uuid.uuid4(), 1, raw)
    text, method, conf, image_uri, langs, ocr_failed = res
    assert method is ExtractionMethod.EMPTY
    assert ocr_failed is True  # systemic-failure signal


def test_resolve_page_native_text_not_a_failure():
    agent = _agent(_Raising())
    raw = RawPage(text="hello", method=ExtractionMethod.NATIVE_TEXT, confidence=1.0)
    res = agent._resolve_page(_ctx(_Storage()), uuid.uuid4(), 1, raw)
    assert res[0] == "hello" and res[5] is False  # ocr_failed=False for direct read


def test_load_sidecar_safe_returns_none_on_corrupt():
    agent = _agent(_Raising())
    ctx = _ctx(_Storage(data=b"this is not json"))
    assert agent._load_sidecar_safe(ctx, "some/key.json", 1) is None  # → re-OCR


def test_load_sidecar_safe_returns_none_on_read_error():
    agent = _agent(_Raising())
    ctx = _ctx(_Storage(raise_on_get=True))
    assert agent._load_sidecar_safe(ctx, "some/key.json", 1) is None


class _LowOcr:
    """OCR that always returns weak confidence (→ triggers LLM escalation)."""

    name = "ocr"

    def run(self, req):
        from lit_agent_studio.agents.tools.ocr import OcrResult

        return OcrResult(text="grbl", confidence=0.2, detected_languages=[])


class _Gemini:
    name = "gemini"

    def __init__(self):
        self.calls = 0

    def run(self, req):
        from lit_agent_studio.agents.tools.gemini import GeminiResult

        self.calls += 1
        return GeminiResult(text="", data={"text": "clean transcription"})


class _PutStorage:
    def put_bytes(self, key, data, content_type):
        from lit_agent_studio.storage.base import StorageObject

        return StorageObject(uri=f"gs://b/{key}", key=key)


def _agent_with_gemini(gem):
    return NormalizerAgent(
        {"file_read": _Dummy(), "ocr": _LowOcr(), "language_detect": _OkLang(), "gemini": gem}
    )


def test_resolve_page_escalates_to_llm_when_ocr_weak():
    from lit_agent_studio.agents.normalizer.agent import _LlmBudget

    gem = _Gemini()
    agent = _agent_with_gemini(gem)
    ctx = _ctx(_PutStorage())
    raw = RawPage(needs_ocr=True, image_png=b"PNGDATA", source_page_in_origin=1)
    res = agent._resolve_page(ctx, uuid.uuid4(), 1, raw, _LlmBudget(5))
    assert res[1] is ExtractionMethod.LLM_VISION
    assert res[0] == "clean transcription"
    assert gem.calls == 1


def test_no_escalation_when_budget_exhausted():
    from lit_agent_studio.agents.normalizer.agent import _LlmBudget

    gem = _Gemini()
    agent = _agent_with_gemini(gem)
    ctx = _ctx(_PutStorage())
    raw = RawPage(needs_ocr=True, image_png=b"PNGDATA", source_page_in_origin=1)
    res = agent._resolve_page(ctx, uuid.uuid4(), 1, raw, _LlmBudget(0))  # no budget
    assert res[1] is ExtractionMethod.OCR_RETRY  # stayed on OCR (retry ran)
    assert gem.calls == 0


def test_normalize_file_is_audited_on_success(monkeypatch):
    agent = _agent(_Raising())
    closed = {}
    monkeypatch.setattr(agent, "_open_run", lambda case_id: "RUN1")
    monkeypatch.setattr(
        agent, "_close_run",
        lambda run_id, *, status, error, stats: closed.update(status=status, stats=stats),
    )
    monkeypatch.setattr(agent, "_load_source_file", lambda fid: {"id": str(fid)})
    monkeypatch.setattr(
        agent, "_normalize_one", lambda ctx, sf, stats: (uuid.uuid4(), "normalized")
    )
    monkeypatch.setattr(agent, "_set_status", lambda fid, status: None)

    out = agent.normalize_file(_ctx(_Storage()), uuid.uuid4())
    assert out["status"] == "normalized"
    assert closed["status"] == "done"  # AgentRun recorded as done


def test_normalize_file_audits_failure_and_marks_failed(monkeypatch):
    agent = _agent(_Raising())
    closed = {}
    statuses = []
    monkeypatch.setattr(agent, "_open_run", lambda case_id: "RUN1")
    monkeypatch.setattr(
        agent, "_close_run",
        lambda run_id, *, status, error, stats: closed.update(status=status, error=error),
    )
    monkeypatch.setattr(agent, "_load_source_file", lambda fid: {"id": str(fid)})

    def _boom(ctx, sf, stats):
        raise RuntimeError("ocr exploded")

    monkeypatch.setattr(agent, "_normalize_one", _boom)
    monkeypatch.setattr(agent, "_set_status", lambda fid, status: statuses.append(status))

    import pytest

    with pytest.raises(RuntimeError):
        agent.normalize_file(_ctx(_Storage()), uuid.uuid4())
    assert closed["status"] == "failed"  # AgentRun recorded as failed
    assert "ocr exploded" in closed["error"]
    assert "failed" in statuses  # source file marked failed too


def test_llm_budget_caps_takes():
    from lit_agent_studio.agents.normalizer.agent import _LlmBudget

    b = _LlmBudget(2)
    assert b.take() and b.take() and not b.take()


def test_outcome_status_distinguishes_unsupported_empty_normalized():
    from lit_agent_studio.agents.normalizer.agent import _outcome_status
    from lit_agent_studio.agents.normalizer.schemas import FileType

    assert _outcome_status(FileType.UNKNOWN, 0) == "unsupported"
    assert _outcome_status(FileType.UNKNOWN, 5) == "unsupported"  # type wins
    assert _outcome_status(FileType.PDF_SCANNED, 0) == "empty"
    assert _outcome_status(FileType.PDF_DIGITAL, 3) == "normalized"


def test_load_sidecar_safe_loads_valid():
    agent = _agent(_Raising())
    payload = json.dumps(
        {"text": "page text", "method": "ocr", "confidence": 0.88,
         "image_uri": "gs://b/p1.png", "languages": [{"language": "en", "share": 1.0}]}
    ).encode()
    ctx = _ctx(_Storage(data=payload))
    res = agent._load_sidecar_safe(ctx, "k", 1)
    assert res is not None
    assert res[0] == "page text" and res[2] == 0.88 and res[5] is False
