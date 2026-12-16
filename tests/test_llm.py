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
