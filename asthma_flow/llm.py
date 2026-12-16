"""Gemini client with a response cache, so evals repeat exactly and run without an API key.

Task T05. Key from .env via config.load_env(); never print it.
"""
from pathlib import Path

from pydantic import BaseModel

from .config import CACHE

DEFAULT_MODEL = "gemini-2.5-flash"   # override with GEMINI_MODEL in .env


class LLMUnavailable(RuntimeError):
    """No cached response and no API key (or the API failed after retries)."""


class GeminiClient:
    """generate() returns a validated pydantic object; every response is cached on disk."""

    def __init__(self, model: str | None = None, refresh: bool = False, cache_dir: Path = CACHE):
        """model: GEMINI_MODEL env var, else DEFAULT_MODEL. refresh=True ignores the cache."""
        raise NotImplementedError("T05")

    def cache_key(self, system: str, user: str, prompt_version: str) -> str:
        """SHA-256 of model, prompt_version, system and user text (first 24 hex chars)."""
        raise NotImplementedError("T05")

    def generate(self, system: str, user: str, schema: type[BaseModel],
                 prompt_version: str) -> BaseModel:
        """Return schema-validated output for this prompt.

        1. If llm_cache/<key>.json exists and not refresh: validate its "response" and return it.
        2. Else need GEMINI_API_KEY (raise LLMUnavailable with a clear message if missing).
        3. Call google.genai Client.models.generate_content with system_instruction=system,
           temperature=0, response_mime_type="application/json", response_schema=schema.
        4. Retry up to 3 times on errors with HTTP code 429/500/503 (sleep 2s, 4s).
        5. Write llm_cache/<key>.json: {"model", "prompt_version", "response": <parsed JSON>}.
        """
        raise NotImplementedError("T05")
