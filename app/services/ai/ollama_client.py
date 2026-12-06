"""Local Ollama HTTP client with strict JSON-schema validation, retry, and 4GB RAM controls."""

import asyncio
import json
from typing import TypeVar

import httpx
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)

# Enforce LLM concurrency = 1 across the process for 4 GB RAM safety
_LLM_SEMAPHORE = asyncio.Semaphore(1)


class OllamaClient:
    """Client for local Ollama API (/api/chat) enforcing structured JSON output."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: int | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.model = model or settings.model_main or settings.ollama_model
        self.timeout_seconds = timeout_seconds or settings.ollama_timeout_seconds
        self.keep_alive = settings.ollama_keep_alive
        self.num_ctx = settings.ollama_num_ctx
        self._http_client = http_client

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        max_retries: int = 2,
        temperature: float = 0.2,
        max_prompt_chars: int = 6000,
    ) -> T:
        """Call Ollama with JSON mode, validate against Pydantic schema, and retry on failure."""
        schema_json = json.dumps(response_model.model_json_schema(), indent=2)
        full_system = (
            f"{system_prompt}\n\n"
            f"Respond ONLY with valid JSON matching this JSON Schema:\n{schema_json}"
        )
        bounded_user_prompt = user_prompt[:max_prompt_chars]

        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self.timeout_seconds)
        last_error: Exception | None = None

        try:
            async with _LLM_SEMAPHORE:
                for attempt in range(max_retries + 1):
                    try:
                        resp = await client.post(
                            f"{self.base_url}/api/chat",
                            json={
                                "model": self.model,
                                "stream": False,
                                "format": "json",
                                "keep_alive": self.keep_alive,
                                "options": {
                                    "temperature": temperature,
                                    "num_ctx": self.num_ctx,
                                },
                                "messages": [
                                    {"role": "system", "content": full_system},
                                    {"role": "user", "content": bounded_user_prompt},
                                ],
                            },
                        )
                        resp.raise_for_status()
                        data = resp.json()
                        content = data.get("message", {}).get("content", "") or data.get("response", "")
                        return response_model.model_validate_json(content)
                    except Exception as exc:
                        last_error = exc
                        logger.warning(
                            "Ollama structured generation attempt failed",
                            extra={"extra_fields": {"attempt": attempt + 1, "error": str(exc)}},
                        )
            raise RuntimeError(f"Ollama structured output failed after {max_retries + 1} attempts: {last_error}")
        finally:
            if owns_client:
                await client.aclose()
