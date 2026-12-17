"""GeminiClient cache and offline behavior tests (T05)."""
import json
from pathlib import Path

import pytest

from asthma_flow.contracts import NoteDraft
from asthma_flow.llm import GeminiClient, LLMUnavailable


def _sample_draft_payload() -> dict:
    """Minimal valid NoteDraft JSON payload for cache tests."""
    return {
        "statements": [
            {
                "section": "S",
                "text": "Mother reports daily Flovent use.",
                "source_ids": ["s02"],
                "attributed_to": "parent",
                "status": "supported",
            }
        ],
        "diagnoses": [
            {
                "icd10": "J45.901",
                "label": "Unspecified asthma with (acute) exacerbation",
                "certainty": "confirmed",
                "source_ids": ["s01"],
            }
        ],
    }


def _write_cache_entry(client: GeminiClient, system: str, user: str, prompt_version: str,
                       response: dict) -> Path:
    """Write a cache file matching client.cache_key."""
    key = client.cache_key(system, user, prompt_version)
    path = client.cache_dir / f"{key}.json"
    path.write_text(
        json.dumps({"model": client.model, "prompt_version": prompt_version, "response": response}, indent=2),
        encoding="utf-8",
    )
    return path


def test_cached_response_returns_note_draft_without_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-written cache file returns validated NoteDraft even when GEMINI_API_KEY is unset."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = GeminiClient(model="gemini-2.5-flash", cache_dir=tmp_path)
    _write_cache_entry(client, "sys", "usr", "note-v1", _sample_draft_payload())

    result = client.generate("sys", "usr", NoteDraft, "note-v1")
    assert isinstance(result, NoteDraft)
    assert result.statements[0].source_ids == ["s02"]
    assert result.diagnoses[0].icd10 == "J45.901"


def test_no_cache_and_no_key_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing cache and missing API key raises LLMUnavailable."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = GeminiClient(model="gemini-2.5-flash", cache_dir=tmp_path)

    with pytest.raises(LLMUnavailable):
        client.generate("sys", "usr", NoteDraft, "note-v1")


def test_cache_key_deterministic_and_prompt_version_sensitive(tmp_path: Path) -> None:
    """cache_key is stable for identical inputs and changes when prompt_version changes."""
    client = GeminiClient(model="gemini-2.5-flash", cache_dir=tmp_path)
    k1 = client.cache_key("sys", "usr", "note-v1")
    k2 = client.cache_key("sys", "usr", "note-v1")
    k3 = client.cache_key("sys", "usr", "note-v2")

    assert k1 == k2
    assert len(k1) == 24
    assert k1 != k3


def test_refresh_ignores_cache_and_requires_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """refresh=True bypasses existing cache and raises LLMUnavailable without an API key."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = GeminiClient(model="gemini-2.5-flash", refresh=True, cache_dir=tmp_path)
    _write_cache_entry(client, "sys", "usr", "note-v1", _sample_draft_payload())

    with pytest.raises(LLMUnavailable):
        client.generate("sys", "usr", NoteDraft, "note-v1")


def test_empty_or_invalid_json_raises_llm_unavailable_without_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty or invalid JSON responses raise LLMUnavailable and write no cache file (P3-4)."""
    from types import SimpleNamespace
    from google import genai

    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    for bad_text in (None, "", "not json", "{}"):
        class _BadClient:
            def __init__(self, api_key: str):
                self.models = SimpleNamespace(
                    generate_content=lambda **kw: SimpleNamespace(text=bad_text)
                )

        monkeypatch.setattr(genai, "Client", _BadClient)
        client = GeminiClient(model="gemini-2.5-flash", cache_dir=tmp_path)
        with pytest.raises(LLMUnavailable):
            client.generate("sys", "usr", NoteDraft, "note-v2")
    assert list(tmp_path.glob("*.json")) == []


def test_network_error_retries_and_recovers_or_raises_llm_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient network errors retry up to 3 attempts, succeeding on recovery or raising LLMUnavailable (P3-4)."""
    from types import SimpleNamespace
    from google import genai

    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr("asthma_flow.llm.time.sleep", lambda _: None)

    attempts = {"n": 0}
    payload = json.dumps(_sample_draft_payload())

    def _flaky_generate(**kw):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ConnectionError("transient network drop")
        return SimpleNamespace(text=payload)

    class _FlakyClient:
        def __init__(self, api_key: str):
            self.models = SimpleNamespace(generate_content=_flaky_generate)

    monkeypatch.setattr(genai, "Client", _FlakyClient)
    client = GeminiClient(model="gemini-2.5-flash", cache_dir=tmp_path)
    result = client.generate("sys", "usr", NoteDraft, "note-v2")
    assert isinstance(result, NoteDraft)
    assert attempts["n"] == 3

    def _always_fail(**kw):
        raise TimeoutError("timed out")

    class _DeadClient:
        def __init__(self, api_key: str):
            self.models = SimpleNamespace(generate_content=_always_fail)

    monkeypatch.setattr(genai, "Client", _DeadClient)
    client2 = GeminiClient(model="gemini-2.5-flash", refresh=True, cache_dir=tmp_path)
    with pytest.raises(LLMUnavailable):
        client2.generate("sys", "usr", NoteDraft, "note-v2")
