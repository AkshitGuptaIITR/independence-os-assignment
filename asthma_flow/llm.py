"""Gemini client with a response cache, so evals repeat exactly and run without an API key.

Task T05. Key from .env via config.load_env(); never print it.
"""
import hashlib
import json
import os
import time
from pathlib import Path

from pydantic import BaseModel, ValidationError

from .config import CACHE

DEFAULT_MODEL = "gemini-3.5-flash-lite"   # override with GEMINI_MODEL in .env
_RETRY_CODES = (429, 500, 503)
_RETRY_DELAYS = (2, 4)


def _network_errors() -> tuple[type[Exception], ...]:
    """Return transient network/HTTP exception types available in the environment."""
    types_list: list[type[Exception]] = [OSError, TimeoutError, ConnectionError]
    for mod_name, attr in (("httpx", "HTTPError"), ("httpx2", "HTTPError"), ("requests", "RequestException")):
        try:
            mod = __import__(mod_name, fromlist=[attr])
            exc = getattr(mod, attr, None)
            if isinstance(exc, type) and issubclass(exc, Exception):
                types_list.append(exc)
        except ImportError:
            pass
    return tuple(types_list)


class LLMUnavailable(RuntimeError):
    """No cached response and no API key (or the API failed after retries)."""


class GeminiClient:
    """generate() returns a validated pydantic object; every response is cached on disk."""

    def __init__(self, model: str | None = None, refresh: bool = False, cache_dir: Path = CACHE):
        """model: GEMINI_MODEL env var, else DEFAULT_MODEL. refresh=True ignores the cache."""
        self.model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self.refresh = refresh
        self.cache_dir = Path(cache_dir)

    def cache_key(self, system: str, user: str, prompt_version: str) -> str:
        """SHA-256 of model, prompt_version, system and user text (first 24 hex chars)."""
        raw = json.dumps([self.model, prompt_version, system, user]).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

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
        key = self.cache_key(system, user, prompt_version)
        cache_file = self.cache_dir / f"{key}.json"
        if not self.refresh and cache_file.exists():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            return schema.model_validate(cached["response"])

        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise LLMUnavailable(
                "No cached response and GEMINI_API_KEY is not set; add it to .env or run without --refresh-llm"
            )

        from google import genai
        from google.genai import errors, types

        client = genai.Client(api_key=api_key)
        net_errors = _network_errors()
        resp = None
        for attempt in range(len(_RETRY_DELAYS) + 1):
            try:
                resp = client.models.generate_content(
                    model=self.model,
                    contents=user,
                    config=types.GenerateContentConfig(
                        system_instruction=system,
                        temperature=0,
                        response_mime_type="application/json",
                        response_schema=schema,
                    ),
                )
                break
            except errors.APIError as e:
                if e.code in _RETRY_CODES and attempt < len(_RETRY_DELAYS):
                    time.sleep(_RETRY_DELAYS[attempt])
                    continue
                raise LLMUnavailable(str(e)) from e
            except net_errors as e:
                if attempt < len(_RETRY_DELAYS):
                    time.sleep(_RETRY_DELAYS[attempt])
                    continue
                raise LLMUnavailable(str(e)) from e

        if resp is None:
            raise LLMUnavailable("No response from Gemini API")

        try:
            data = json.loads(resp.text or "")
            validated = schema.model_validate(data)
        except (ValueError, TypeError, ValidationError) as e:
            raise LLMUnavailable(f"Invalid LLM JSON response: {e}") from e
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_payload = {
            "model": self.model,
            "prompt_version": prompt_version,
            "response": data,
        }
        cache_file.write_text(json.dumps(cache_payload, indent=2), encoding="utf-8")
        return validated
