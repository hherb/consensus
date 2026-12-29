"""OpenAI-compatible API client using httpx."""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

import httpx

from .ai_response import (  # re-exported: this is the client's
    AIResponseFormatError,  # public error type for its callers
    MODELS_ENDPOINT,
    _malformed_body_detail,
    _parse_completion_body,
    model_ids,
)
from .dsml import _parse_dsml_tool_calls
from .http_retry import get_with_retry
from .models import ConfigurationError
from .visitor_urls import public_hosts_only, visitor_client_kwargs

logger = logging.getLogger(__name__)


# Default timeout for API requests (seconds)
DEFAULT_API_TIMEOUT = 120.0

# Retry configuration
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0  # seconds — doubles each retry
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
# Pages of 100 read from Anthropic's model listing before giving up on a
# server that keeps answering ``has_more`` (issue #194).
MODEL_LIST_MAX_PAGES = 20

# Optional sampling parameters some models reject outright — e.g. Kimi
# K2.5's "invalid temperature: only 1 is allowed" or Anthropic's
# "`temperature` is deprecated for this model".  When a 400 names one
# that the payload carries, it is dropped and the request retried with
# the provider's default.  max_tokens is deliberately absent: it bounds
# cost, and providers that require a different spelling get it from
# _max_tokens_param instead.
DROPPABLE_PARAMS = ("temperature", "top_p", "frequency_penalty",
                    "presence_penalty")

# What a header value may hold: printable ASCII with no space at either end.
_SENDABLE_KEY_RE = re.compile(r"[!-~]([ -~]*[!-~])?")
UNSENDABLE_KEY = (
    "The provider's API key cannot be sent: it holds a line break, a space at "
    "the start or end, or a character that is not plain ASCII. Set the key again."
)

def _normalize_content(raw: object) -> str:
    """Ensure content is a plain string.

    Some APIs return content as a list of content blocks
    (e.g. [{"type": "text", "text": "..."}]) instead of a string.
    """
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts = []
        for item in raw:
            if isinstance(item, dict):
                parts.append(item.get("text", str(item)))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    if raw is None:
        return ""
    return str(raw)


@dataclass
class AIResponse:
    """Response from an AI completion, including usage metadata."""
    content: str
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: int = 0
    tool_calls: list = field(default_factory=list)  # list[ToolCallRecord]
    warning: str = ""
    structured_output: Optional[dict] = None  # forced-tool-call payload (issue #23)
    #: Provider finish reason ("stop", "length", ...) — "length" means the
    #: completion budget ran out, which for reasoning models can leave the
    #: visible content empty.
    finish_reason: str = ""


class AIClient:
    """Async client for OpenAI-compatible chat completion APIs.

    Reuses an httpx.AsyncClient for connection pooling. Callers should
    call ``close()`` when done, or use the client as an async context
    manager.
    """

    # Hosts that require max_completion_tokens instead of max_tokens
    _MAX_COMPLETION_TOKENS_HOSTS = ("api.openai.com",)

    def __init__(self, base_url: str, api_key: str = "",
                 timeout: float = DEFAULT_API_TIMEOUT) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        # Read now, not per request: the moderator caches clients (#185).
        self._public_only = public_hosts_only.get()
        self._client: Optional[httpx.AsyncClient] = None

    def _max_tokens_param(self, max_tokens: int) -> dict:
        """Return the appropriate max-tokens payload key for this API."""
        from urllib.parse import urlparse
        host = urlparse(self.base_url).hostname or ""
        if any(h in host for h in self._MAX_COMPLETION_TOKENS_HOSTS):
            return {"max_completion_tokens": max_tokens}
        return {"max_tokens": max_tokens}

    async def _post_with_retry(
        self, url: str, payload: dict, model: str,
    ) -> httpx.Response:
        """POST with exponential backoff for retryable errors."""
        client = self._get_client()

        # Manual attempt counter so a one-shot temperature drop does not
        # consume a retry slot (which would otherwise return the 400 when the
        # rejection happens on the final attempt).
        attempt = 0
        while True:
            try:
                response = await client.post(url, json=payload)
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                if attempt < MAX_RETRIES - 1:
                    delay = RETRY_BASE_DELAY * (2 ** attempt)
                    logger.warning(
                        "Request to %s failed (attempt %d/%d): %s. "
                        "Retrying in %.1fs...",
                        model, attempt + 1, MAX_RETRIES, exc, delay,
                    )
                    attempt += 1
                    await asyncio.sleep(delay)
                    continue
                raise

            # Some models reject optional sampling parameters outright
            # (see DROPPABLE_PARAMS).  Drop every parameter the error
            # body names from the payload and retry with the provider's
            # defaults.  This is a one-shot fix per parameter (the
            # payload no longer carries it afterwards) so it does not
            # increment ``attempt`` and cannot exhaust the retry budget.
            if response.status_code == 400:
                body = response.text.lower()
                rejected = [p for p in DROPPABLE_PARAMS
                            if p in payload and p in body]
                if rejected:
                    logger.info(
                        "Model %s rejected parameter(s) %s; retrying "
                        "with provider defaults",
                        model, ", ".join(rejected),
                    )
                    for param in rejected:
                        payload.pop(param, None)
                    continue

            # Some models reject a tool_choice naming a specific function
            # while accepting the broader "required" mode (e.g. Moonshot
            # thinking models: "tool_choice 'specified' is incompatible
            # with thinking enabled").  Callers forcing a tool only ever
            # offer that single tool, so "required" is an equivalent
            # forcing.  One-shot for the same reason as the temperature
            # drop above: tool_choice is no longer a dict afterwards.
            if (response.status_code == 400
                    and isinstance(payload.get("tool_choice"), dict)
                    and "tool_choice" in response.text.lower()):
                logger.info(
                    "Model %s rejected forced tool_choice; "
                    "retrying with 'required'", model,
                )
                payload["tool_choice"] = "required"
                continue

            if (response.status_code in RETRYABLE_STATUS_CODES
                    and attempt < MAX_RETRIES - 1):
                delay = RETRY_BASE_DELAY * (2 ** attempt)
                # Respect Retry-After header if present
                retry_after = response.headers.get("retry-after")
                if retry_after:
                    try:
                        delay = max(delay, float(retry_after))
                    except ValueError:
                        pass
                logger.warning(
                    "API returned %d for model %s (attempt %d/%d). "
                    "Retrying in %.1fs...",
                    response.status_code, model,
                    attempt + 1, MAX_RETRIES, delay,
                )
                attempt += 1
                await asyncio.sleep(delay)
                continue

            if response.status_code >= 400:
                logger.error(
                    "API error %s for model %s: %s",
                    response.status_code, model, response.text,
                )
            return response

    def _check_api_key(self) -> None:
        """Refuse a key no header can carry, before httpx quotes it (#195).

        The error h11 raises holds the whole header, and callers log errors
        with a traceback.

        Raises:
            ConfigurationError: The key holds such a character.
        """
        if self.api_key and not _SENDABLE_KEY_RE.fullmatch(self.api_key):
            raise ConfigurationError(UNSENDABLE_KEY)

    def _get_client(self) -> httpx.AsyncClient:
        """Return the shared AsyncClient, creating it lazily."""
        if self._client is None or self._client.is_closed:
            self._check_api_key()
            headers: dict[str, str] = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            self._client = httpx.AsyncClient(
                timeout=self.timeout, headers=headers,
                **visitor_client_kwargs(self._public_only),
            )
        return self._client

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "AIClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    def _is_anthropic(self) -> bool:
        return "api.anthropic.com" in self.base_url

    async def list_models(self) -> list[str]:
        """Fetch available model IDs from the provider's models endpoint.

        A failure is raised, never returned as an empty list (#187): the
        caller words it for the user. A transient one is retried first; no
        retry starts past `GET_RETRY_BUDGET` (`get_with_retry`, #190).

        Raises:
            httpx.HTTPError: The request failed, or the status was an error.
            httpx.InvalidURL: The base URL cannot be parsed.
            AIResponseFormatError: A success status without a model list,
                or an Anthropic listing that never ends.
            ConfigurationError: The API key cannot be sent (#195) or, in
                ``--multi-user``, the host is not public.
        """
        if self._is_anthropic():
            return await self._list_models_anthropic()
        response = await get_with_retry(
            self._get_client(), f"{self.base_url}/models")
        response.raise_for_status()
        return sorted(model_ids(
            _parse_completion_body(response, MODELS_ENDPOINT)))

    async def _list_models_anthropic(self) -> list[str]:
        """Fetch models from Anthropic's API (uses x-api-key auth)."""
        self._check_api_key()
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        async with httpx.AsyncClient(
            timeout=self.timeout, headers=headers,
            **visitor_client_kwargs(self._public_only),
        ) as client:
            models: list[str] = []
            url = f"{self.base_url}/models?limit=100"
            for _ in range(MODEL_LIST_MAX_PAGES):
                response = await get_with_retry(client, url)
                response.raise_for_status()
                data = _parse_completion_body(response, MODELS_ENDPOINT)
                models.extend(model_ids(data))
                if not data.get("has_more"):
                    return sorted(models)
                last = data.get("last_id", "")
                url = f"{self.base_url}/models?limit=100&after_id={last}"
            raise AIResponseFormatError(
                f"{MODELS_ENDPOINT} still reported more models after "
                f"{MODEL_LIST_MAX_PAGES} pages")

    async def complete(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> AIResponse:
        """Send a chat completion request and return response with metadata."""
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            **self._max_tokens_param(max_tokens),
        }

        start = time.monotonic()
        response = await self._post_with_retry(
            f"{self.base_url}/chat/completions", payload, model,
        )
        response.raise_for_status()
        elapsed = int((time.monotonic() - start) * 1000)
        data = _parse_completion_body(response, model)

        usage = data.get("usage", {})
        try:
            choice = data["choices"][0]
            content = _normalize_content(choice["message"]["content"])
        except (KeyError, IndexError, TypeError) as e:
            raise AIResponseFormatError(
                _malformed_body_detail(model, data, e),
            ) from e
        return AIResponse(
            content=content,
            model=data.get("model", model),
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            latency_ms=elapsed,
            finish_reason=choice.get("finish_reason", ""),
        )

    async def complete_with_tools(
        self,
        messages: list[dict],
        model: str,
        tools: Optional[list[dict]] = None,
        tool_choice: Optional[dict] = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> dict:
        """Send a chat completion with tools and return the full message dict.

        Unlike complete(), this returns the raw choices[0].message dict
        which may contain tool_calls in addition to content.

        ``tool_choice`` forces the model to call a specific tool, in
        OpenAI format: ``{"type": "function", "function": {"name": ...}}``.
        """
        payload: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            **self._max_tokens_param(max_tokens),
        }
        if tools:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

        start = time.monotonic()
        response = await self._post_with_retry(
            f"{self.base_url}/chat/completions", payload, model,
        )
        response.raise_for_status()
        elapsed = int((time.monotonic() - start) * 1000)
        data = _parse_completion_body(response, model)

        try:
            choice = data["choices"][0]
            message = choice.get("message", {})
        except (KeyError, IndexError, TypeError) as e:
            raise AIResponseFormatError(
                _malformed_body_detail(model, data, e),
            ) from e
        message["content"] = _normalize_content(message.get("content"))
        usage = data.get("usage", {})

        # Some models (e.g. deepseek-reasoner) emit tool calls as DSML
        # markup in content instead of structured tool_calls.  Parse
        # these and promote them so the caller's tool-execution loop works.
        if not message.get("tool_calls") and message.get("content"):
            dsml_calls, remaining = _parse_dsml_tool_calls(message["content"])
            if dsml_calls:
                message["tool_calls"] = dsml_calls
                message["_dsml_tool_calls"] = True  # flag for caller
                message["content"] = remaining

        return {
            "message": message,
            "finish_reason": choice.get("finish_reason", "stop"),
            "model": data.get("model", model),
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "latency_ms": elapsed,
        }

    async def stream(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        """Stream a chat completion response, yielding content chunks."""
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
            **self._max_tokens_param(max_tokens),
        }

        client = self._get_client()
        async with client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data = line[6:]
                if data.strip() == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                    content = chunk["choices"][0].get("delta", {}).get("content", "")
                    if content:
                        yield content
                except (json.JSONDecodeError, KeyError, IndexError):
                    logger.debug("Failed to parse SSE chunk: %s", data)
                    continue
