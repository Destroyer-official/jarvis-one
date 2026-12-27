"""
Chat backend abstraction.

The kernel's default inference path (local GGUF / Ollama) stays in
`agents/provider_registry.py`. This module adds a small, explicit registry for
*selectable* backends, including the legacy apps' Hugging Face models.

Rules:
  * Backends are lazy: importing this module never loads a model.
  * Legacy models load from a local directory only (`local_files_only=True`).
    A missing directory reports `available: false`; nothing is downloaded.
  * Every backend reports its own status with a concrete reason.
"""

from __future__ import annotations

import asyncio
import gc
import importlib.util
import inspect
import logging
import os
import sys
import threading
import time
import weakref
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx

from .paths import REPO_ROOT

logger = logging.getLogger("jarvis_one.platform.chat_backends")


class ChatBackendError(RuntimeError):
    """A backend could not answer (unavailable, timeout or model error)."""


class _RemoteTransportError(ChatBackendError):
    """Transient HTTP/connect failure from a remote server (safe for local fallback)."""


class ChatBackend(ABC):
    """A selectable text-generation backend."""

    name: str = "backend"
    kind: str = "generic"

    @abstractmethod
    async def status(self) -> dict[str, Any]:
        """Return `{name, kind, available, reason, ...}` without raising."""

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        """Generate a completion or raise `ChatBackendError`."""


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else REPO_ROOT / path


def _extract_completion_text(output: Any) -> str:
    if isinstance(output, dict):
        choices = output.get("choices") or []
        if choices:
            return str(choices[0].get("text") or "").strip()
        return ""
    return str(output).strip()


def _extract_chat_text(output: Any) -> str:
    if isinstance(output, dict):
        choices = output.get("choices") or []
        if choices:
            message = choices[0].get("message") or {}
            return str(message.get("content") or choices[0].get("text") or "").strip()
        return ""
    return str(output).strip()


def _raise_if_truncated(output: Any, backend_name: str) -> None:
    if not isinstance(output, dict):
        return
    choices = output.get("choices") or []
    if choices and isinstance(choices[0], dict) and choices[0].get("finish_reason") == "length":
        raise ChatBackendError(
            f"{backend_name} response was truncated at the generation token limit"
        )


_NON_THINKING_BACKENDS = frozenset(
    {"gguf-local", "gguf-lfm", "gguf-coder", "gguf-fast"}
)
_LONG_OUTPUT_BACKENDS = frozenset({"gguf-coder"})


def _effective_max_tokens(backend_name: str, requested: int) -> int:
    name = str(backend_name or "").lower().replace("_", "-")
    if name in _LONG_OUTPUT_BACKENDS:
        return max(2048, int(requested or 512))
    return int(requested or 512)


def _strip_think(text: str) -> str:
    """Remove <think>...</think> blocks some models emit despite no-think mode.

    An unterminated block (token cap hit mid-thought) is dropped entirely —
    leaking raw reasoning is worse than returning the (empty) remainder;
    callers with larger budgets get the closed-block strip instead.
    """
    import re

    cleaned = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL)
    if "</think>" in cleaned:
        cleaned = cleaned.split("</think>", 1)[1].strip()
    if "<think>" in cleaned:
        cleaned = cleaned.split("<think>", 1)[0].strip()
    return cleaned.strip()


def _extract_json_block(text: str) -> str:
    """Extract a clean JSON object/array from raw or markdown-fenced model output."""
    cleaned = _strip_think(text).strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        start = cleaned.find(opener)
        end = cleaned.rfind(closer)
        if start != -1 and end > start:
            return cleaned[start : end + 1]
    return cleaned


def _grammar_for_schema(schema: dict[str, Any]) -> Any:
    """Build a llama.cpp GBNF grammar from a JSON Schema (structured output)."""
    import json as _json

    try:
        from llama_cpp.llama_grammar import LlamaGrammar
    except Exception as exc:  # noqa: BLE001
        raise ChatBackendError(
            f"json_schema structured output requires llama-cpp grammar support: {exc}"
        ) from exc
    try:
        return LlamaGrammar.from_json_schema(_json.dumps(schema))
    except Exception as exc:  # noqa: BLE001
        raise ChatBackendError(f"could not build grammar from json_schema: {exc}") from exc


def _json_type_ok(value: Any, type_name: str) -> bool:
    """Eval-style type check (see scripts/eval/run_eval.py)."""
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "null":
        return value is None
    return True  # unknown type keyword: ignore (server-side format is authoritative)


def _json_schema_errors(value: Any, schema: Any, path: str = "$") -> list[str]:
    """Light deterministic JSON-Schema subset validation.

    Supports: type, enum, required, properties, items (the same subset the
    eval harness uses). Anything outside the subset is ignored on purpose:
    Ollama's `format` constrained generation, this is the independent,
    human-readable assertion that the reply actually matches.
    """
    if not isinstance(schema, dict):
        return []
    errors: list[str] = []
    type_name = schema.get("type")
    if isinstance(type_name, str):
        if not _json_type_ok(value, type_name):
            return [f"{path}: expected type {type_name}, got {type(value).__name__}"]
    elif isinstance(type_name, (list, tuple)):
        if not any(_json_type_ok(value, str(name)) for name in type_name):
            joined = " or ".join(str(name) for name in type_name)
            return [f"{path}: expected type {joined}, got {type(value).__name__}"]
    enum_values = schema.get("enum")
    if isinstance(enum_values, (list, tuple)) and value not in enum_values:
        errors.append(f"{path}: {value!r} not in enum {list(enum_values)!r}")
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key, subschema in properties.items():
                if key in value:
                    errors.extend(_json_schema_errors(value[key], subschema, f"{path}.{key}"))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            errors.extend(_json_schema_errors(item, schema["items"], f"{path}[{index}]"))
    return errors


def _validate_json_content(content: str, schema: dict[str, Any]) -> Any:
    """Parse `content` as JSON and validate it against `schema`.

    Returns the parsed value; raises `ChatBackendError` with the concrete
    reason (unparseable JSON, or the schema mismatches) otherwise.
    """
    import json as _json

    if not isinstance(schema, dict):
        raise ChatBackendError(f"json_schema must be an object, got {type(schema).__name__}")
    try:
        parsed = _json.loads(content)
    except Exception as exc:  # noqa: BLE001
        raise ChatBackendError(
            f"structured output is not valid JSON: {exc} (content: {content[:200]!r})"
        ) from exc
    errors = _json_schema_errors(parsed, schema)
    if errors:
        raise ChatBackendError(
            "structured output does not match json_schema: "
            + "; ".join(errors)
            + f" (content: {content[:200]!r})"
        )
    return parsed


_KEEPALIVE_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, float], httpx.AsyncClient]]" = (
    weakref.WeakKeyDictionary()
)


def _get_keepalive_async_client(
    base_url: str,
    timeout: float,
    *,
    transport: Any = None,
) -> tuple[httpx.AsyncClient, bool]:
    """Return a reusable keep-alive AsyncClient per event loop (or ephemeral test client)."""
    if transport is not None:
        return httpx.AsyncClient(timeout=timeout, transport=transport), True
    loop = asyncio.get_running_loop()
    bucket = _KEEPALIVE_CLIENTS.get(loop)
    if bucket is None:
        bucket = {}
        _KEEPALIVE_CLIENTS[loop] = bucket
    key = (base_url.rstrip("/"), float(timeout))
    client = bucket.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=120.0),
        )
        bucket[key] = client
    return client, False


def _normalize_plan_dict(parsed: Any, json_schema: dict[str, Any]) -> Any:
    """Coerce common planner JSON variants into JARVIS Worklist schema when valid."""
    if isinstance(parsed, dict) and isinstance(json_schema.get("properties"), dict) and "steps" in json_schema["properties"]:
        parsed.setdefault("goal_summary", str(parsed.get("summary") or ""))
        if isinstance(parsed.get("steps"), list):
            for st in parsed["steps"]:
                if isinstance(st, dict):
                    st.setdefault("title", str(st.get("tool") or "step"))
                    if not isinstance(st.get("arguments"), dict):
                        st["arguments"] = {}
            if parsed["steps"]:
                parsed["intent"] = "action"
            else:
                parsed.setdefault("intent", "chat")
    return parsed


@dataclass
class OpenAICompatChatBackend(ChatBackend):
    """Persistent keep-alive OpenAI-compatible HTTP backend (llama-swap / llama-server)."""

    name: str = "openai_compat"
    kind: str = "openai_compat"
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = ""
    api_key: str = ""
    timeout: float = 240.0
    _last_check: float = 0.0
    _available: bool = False
    _last_error: Optional[str] = None
    _cache_seconds: float = 15.0
    _transport: Any = field(default=None, repr=False)

    def _headers(self) -> dict[str, str]:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        return {}

    async def _probe(self) -> bool:
        url = self.base_url.rstrip("/") + "/models"
        client, should_close = _get_keepalive_async_client(
            self.base_url, min(1.5, float(self.timeout)), transport=self._transport
        )
        try:
            response = await client.get(url, headers=self._headers(), timeout=min(1.5, float(self.timeout)))
            if response.status_code != 200:
                self._available = False
                self._last_error = f"HTTP {response.status_code}"
            else:
                payload = response.json()
                ids: set[str] = set()
                for item in (payload.get("data") or []):
                    if not isinstance(item, dict):
                        continue
                    mid = str(item.get("id") or "").strip()
                    if mid:
                        ids.add(mid)
                    aliases_raw = ((item.get("meta") or {}).get("llamaswap") or {}).get("aliases") or []
                    aliases_list = aliases_raw if isinstance(aliases_raw, (list, tuple)) else str(aliases_raw).split(",")
                    for al in aliases_list:
                        al_s = str(al or "").strip()
                        if al_s:
                            ids.add(al_s)
                target = self.model or self.name
                if not ids or target in ids:
                    self._available = True
                    self._last_error = None
                else:
                    self._available = False
                    self._last_error = f"{self.base_url} reachable but model {target!r} missing (models: {', '.join(sorted(ids)[:10])})"
        except Exception as exc:  # noqa: BLE001
            self._available = False
            detail = str(exc).strip()
            self._last_error = (
                f"{type(exc).__name__} connecting to {self.base_url}: {detail}"
                if detail
                else f"{type(exc).__name__} connecting to {self.base_url}"
            )
        finally:
            if should_close:
                await client.aclose()
        self._last_check = time.time()
        return self._available

    async def status(self) -> dict[str, Any]:
        if time.time() - self._last_check > self._cache_seconds:
            await self._probe()
        return {
            "name": self.name,
            "kind": self.kind,
            "available": self._available,
            "reason": f"OpenAI-compatible endpoint ready at {self.base_url}" if self._available else self._last_error,
            "base_url": self.base_url,
            "model": self.model or self.name,
            "local": True,
        }

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        json_schema: Optional[dict[str, Any]] = None,
        messages: Optional[list[dict[str, str]]] = None,
    ) -> dict[str, Any]:
        import json as _json  # noqa: PLC0415

        if json_schema is not None and not isinstance(json_schema, dict):
            raise ChatBackendError(f"json_schema must be an object, got {type(json_schema).__name__}")
        st = await self.status()
        if not st.get("available"):
            raise ChatBackendError(str(st.get("reason") or "llama-swap endpoint unavailable"))

        chat_messages: list[dict[str, str]] = []
        if system:
            sys_txt = system
            if json_schema is not None:
                sys_txt = f"{system}\n\nReply ONLY with valid JSON matching the schema."
            chat_messages.append({"role": "system", "content": sys_txt})
        elif json_schema is not None:
            chat_messages.append({"role": "system", "content": "Reply ONLY with valid JSON matching the schema."})

        if messages:
            for m in messages:
                role = str(m.get("role") or "user").lower()
                content = str(m.get("content") or "")
                if role != "system" and content:
                    chat_messages.append({"role": role, "content": content})
        else:
            chat_messages.append({"role": "user", "content": prompt})

        effective_max_tokens = _effective_max_tokens(self.name, max_tokens)
        if json_schema is None and (
            "thinker" in (self.name or "").lower()
            or (self.name or "").lower() in {"gguf-brain", "gguf_thinker"}
        ):
            effective_max_tokens = max(effective_max_tokens, 1024)
        payload: dict[str, Any] = {
            "model": self.model or self.name,
            "messages": chat_messages,
            "temperature": float(temperature),
            "max_tokens": effective_max_tokens,
            "stream": False,
            "cache_prompt": True,
        }
        if json_schema is None:
            payload["repeat_penalty"] = 1.1
        normalized_name = self.name.lower().replace("_", "-")
        if json_schema is not None or normalized_name in _NON_THINKING_BACKENDS:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        url = self.base_url.rstrip("/") + "/chat/completions"
        req_timeout_s = min(max(15.0, float(self.timeout)), 95.0)
        client, should_close = _get_keepalive_async_client(
            self.base_url, req_timeout_s, transport=self._transport
        )
        try:
            # Fast path for large-vocab models (e.g. Qwen3.5-4B 248K vocab):
            # prompt-guided JSON avoids ~10x CPU GBNF grammar overhead per token.
            # We strictly validate below and fall back to response_format=json_schema
            # ONLY if the unconstrained output is invalid JSON or misses the schema.
            # Explicit stall timeout prevents hanging silently past gateway deadlines.
            try:
                response = await asyncio.wait_for(
                    client.post(url, json=payload, headers=self._headers()),
                    timeout=req_timeout_s + 5.0,
                )
            except asyncio.TimeoutError as exc:
                raise ChatBackendError(
                    f"{self.name} stalled beyond {int(req_timeout_s)}s read timeout"
                ) from exc
            for delay_s in (0.8, 2.0):
                if response.status_code not in {500, 502, 503, 504}:
                    break
                await asyncio.sleep(delay_s)
                response = await client.post(url, json=payload, headers=self._headers())
            response.raise_for_status()
            data = response.json()
            timings = data.get("timings") if isinstance(data, dict) else None
            if isinstance(timings, dict) and timings:
                logger.info(
                    "llama-cpp %s timings: cache_n=%s prompt_n=%s prompt_ms=%s predicted_ms=%s",
                    self.name,
                    timings.get("cache_n"),
                    timings.get("prompt_n"),
                    timings.get("prompt_ms"),
                    timings.get("predicted_ms"),
                )
            _raise_if_truncated(data, self.name)
            raw_content = _extract_chat_text(data)
            content = _strip_think(raw_content)
            if not content:
                raise ChatBackendError(
                    f"{self.name} returned an empty response after the model consumed "
                    f"its {effective_max_tokens}-token generation budget"
                )

            if json_schema is not None:
                parsed_valid: Any = None
                candidate_valid = ""
                if content:
                    try:
                        candidate = _extract_json_block(content)
                        try:
                            parsed_obj = _normalize_plan_dict(_json.loads(candidate), json_schema)
                            candidate = _json.dumps(parsed_obj, ensure_ascii=False)
                        except Exception:  # noqa: BLE001
                            pass
                        parsed_valid = _validate_json_content(candidate, json_schema)
                        candidate_valid = candidate
                    except ChatBackendError:
                        parsed_valid = None

                if parsed_valid is None:
                    # Guaranteed GBNF grammar fallback when fast path produced invalid JSON
                    grammar_payload = dict(payload)
                    grammar_payload["response_format"] = {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "jarvis_response",
                            "strict": True,
                            "schema": json_schema,
                        },
                    }
                    response = await client.post(url, json=grammar_payload, headers=self._headers())
                    if response.status_code >= 400:
                        fallback_payload = dict(payload)
                        fallback_payload["response_format"] = {"type": "json_object"}
                        response = await client.post(url, json=fallback_payload, headers=self._headers())
                    response.raise_for_status()
                    data = response.json()
                    _raise_if_truncated(data, self.name)
                    raw_content = _extract_chat_text(data)
                    content = _strip_think(raw_content)
                    if not content:
                        raise ChatBackendError(f"{self.name} returned an empty response from {self.base_url}")
                    candidate = _extract_json_block(content)
                    try:
                        parsed_obj = _normalize_plan_dict(_json.loads(candidate), json_schema)
                        candidate = _json.dumps(parsed_obj, ensure_ascii=False)
                    except Exception:  # noqa: BLE001
                        pass
                    parsed_valid = _validate_json_content(candidate, json_schema)
                    candidate_valid = candidate

                return {
                    "backend": self.name,
                    "kind": self.kind,
                    "model": self.model or self.name,
                    "content": candidate_valid,
                    "parsed": parsed_valid,
                    "timings": timings if isinstance(timings, dict) else {},
                    "local": True,
                }

            if not content:
                raise ChatBackendError(f"{self.name} returned an empty response from {self.base_url}")
            return {
                "backend": self.name,
                "kind": self.kind,
                "model": self.model or self.name,
                "content": content,
                "timings": timings if isinstance(timings, dict) else {},
                "local": True,
            }
        except ChatBackendError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._last_check = 0.0
            detail = f"{type(exc).__name__}: {exc}".strip(": ")
            raise _RemoteTransportError(f"{self.name} HTTP request failed ({self.base_url}): {detail}") from exc
        finally:
            if should_close:
                await client.aclose()


@dataclass
class OllamaChatBackend(ChatBackend):
    """Local Ollama HTTP backend."""

    name: str = "ollama"
    kind: str = "ollama"
    host: str = "http://localhost:11434"
    model: str = "qwen2.5:3b"
    timeout: float = 240.0
    _last_check: float = 0.0
    _available: bool = False
    _last_error: Optional[str] = None
    _cache_seconds: float = 30.0
    _transport: Any = field(default=None, repr=False)

    def _http_kwargs(self, timeout: float) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"timeout": timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return kwargs

    def _model_present(self, payload: Any) -> bool:
        """True when the tags payload lists the configured model."""
        models = (payload or {}).get("models") if isinstance(payload, dict) else None
        for entry in models or []:
            if not isinstance(entry, dict):
                continue
            for key in ("name", "model"):
                candidate = str(entry.get(key) or "")
                if candidate == self.model or candidate.startswith(self.model + ":"):
                    return True
        return False

    async def _probe(self) -> bool:
        url = self.host.rstrip("/") + "/api/tags"
        try:
            async with httpx.AsyncClient(**self._http_kwargs(min(3.0, self.timeout))) as client:
                response = await client.get(url)
            if response.status_code != 200:
                self._available = False
                self._last_error = f"HTTP {response.status_code}"
            else:
                payload = None
                try:
                    payload = response.json()
                except Exception as exc:  # noqa: BLE001
                    self._available = False
                    self._last_error = f"Ollama tags response was not valid JSON: {exc}"
                if payload is not None and self._model_present(payload):
                    self._available = True
                    self._last_error = None
                elif payload is not None:
                    self._available = False
                    names = [
                        str(e.get("name") or e.get("model") or "")
                        for e in (payload.get("models") or [])
                        if isinstance(e, dict)
                    ]
                    names = [n for n in names if n]
                    if names:
                        self._last_error = (
                            f"Ollama reachable but model {self.model} is not pulled "
                            f"(available: {', '.join(names[:8])}; run: ollama pull {self.model})"
                        )
                    else:
                        self._last_error = (
                            f"Ollama reachable but no models pulled (run: ollama pull {self.model})"
                        )
        except Exception as exc:  # noqa: BLE001
            self._available = False
            detail = str(exc).strip()
            # httpx errors can carry an empty str() (e.g. ConnectTimeout on
            # Windows) — always name the exception type and the host tried.
            self._last_error = (
                f"{type(exc).__name__} connecting to {self.host}: {detail}"
                if detail
                else f"{type(exc).__name__} connecting to {self.host}"
            )
        self._last_check = time.time()
        return self._available

    async def status(self) -> dict[str, Any]:
        if time.time() - self._last_check > self._cache_seconds:
            await self._probe()
        return {
            "name": self.name,
            "kind": self.kind,
            "available": self._available,
            "reason": "Ollama reachable and model present" if self._available else self._last_error,
            "host": self.host,
            "model": self.model,
            "local": True,
        }

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        json_schema: Optional[dict[str, Any]] = None,
        messages: Optional[list[dict[str, str]]] = None,
    ) -> dict[str, Any]:
        if json_schema is not None and not isinstance(json_schema, dict):
            raise ChatBackendError(
                f"json_schema must be an object, got {type(json_schema).__name__}"
            )
        # Short-circuit a known-down backend instead of paying a POST attempt.
        st = await self.status()
        if not st.get("available"):
            raise ChatBackendError(str(st.get("reason") or "Ollama unavailable"))
        chat_messages: list[dict[str, str]] = []
        if system:
            chat_messages.append({"role": "system", "content": system})
        if messages:
            for m in messages:
                role = str(m.get("role") or "user").lower()
                content = str(m.get("content") or "")
                if role != "system" and content:
                    chat_messages.append({"role": role, "content": content})
        else:
            chat_messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": chat_messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if json_schema is not None:
            # Ollama structured outputs: `format` accepts a JSON Schema.
            payload["format"] = json_schema
        url = self.host.rstrip("/") + "/api/chat"
        try:
            async with httpx.AsyncClient(**self._http_kwargs(self.timeout)) as client:
                response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            content = (data.get("message") or {}).get("content", "")
            if not content:
                raise ChatBackendError("Ollama returned an empty response")
            result: dict[str, Any] = {
                "backend": self.name,
                "kind": self.kind,
                "model": self.model,
                "content": content,
                "local": True,
            }
            if json_schema is not None:
                result["parsed"] = _validate_json_content(content, json_schema)
            return result
        except ChatBackendError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ChatBackendError(f"Ollama generation failed: {exc}") from exc


@dataclass
class KernelChatBackend(ChatBackend):
    """Adapter for a model router attached to the plugin context."""

    models: Any = None
    name: str = "kernel"
    kind: str = "kernel"

    def _target(self) -> Optional[Any]:
        for attribute in ("generate", "chat"):
            method = getattr(self.models, attribute, None)
            if callable(method):
                return method
        return None

    async def status(self) -> dict[str, Any]:
        target = self._target()
        return {
            "name": self.name,
            "kind": self.kind,
            "available": target is not None,
            "reason": None if target is not None else "model router not attached to plugin context",
            "local": True,
        }

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        json_schema: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        target = self._target()
        if target is None:
            raise ChatBackendError("model router not attached to plugin context")
        kwargs: dict[str, Any] = {}
        signature = inspect.signature(target)
        accepts_kwargs = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        if "temperature" in signature.parameters:
            kwargs["temperature"] = temperature
        if "max_tokens" in signature.parameters:
            kwargs["max_tokens"] = max_tokens
        if json_schema is not None:
            if "json_schema" in signature.parameters or accepts_kwargs:
                kwargs["json_schema"] = json_schema
            else:
                raise ChatBackendError("model router does not support json_schema structured output")
        try:
            result = target(prompt, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            elif not isinstance(result, str):
                result = await asyncio.to_thread(lambda: result)
        except Exception as exc:  # noqa: BLE001
            raise ChatBackendError(f"kernel generation failed: {exc}") from exc
        content = result if isinstance(result, str) else str(result)
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": "kernel-default",
            "content": content,
            "local": True,
        }


@dataclass
class TransformersChatBackend(ChatBackend):
    """Offline Hugging Face text-generation backend for legacy models."""

    name: str = "transformers"
    kind: str = "transformers"
    model: str = ""
    path: str = ""
    max_new_tokens: int = 256
    device: int = -1
    _pipeline: Any = field(default=None, repr=False)

    def _model_path(self) -> Path:
        return _resolve(self.path) if self.path else Path()

    async def status(self) -> dict[str, Any]:
        has_transformers = importlib.util.find_spec("transformers") is not None
        model_path = self._model_path()
        path_exists = bool(self.path) and model_path.is_dir()
        available = has_transformers and path_exists
        if not has_transformers:
            reason = "transformers is not installed"
        elif not self.path:
            reason = "no local model path configured"
        elif not path_exists:
            reason = f"local model directory not found: {model_path} (offline-only; no downloads)"
        else:
            reason = "local model directory is present; loads lazily on first use"
        return {
            "name": self.name,
            "kind": self.kind,
            "available": available,
            "reason": reason,
            "model": self.model,
            "path": str(model_path) if self.path else None,
            "local": True,
        }

    def _load(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        from transformers import pipeline  # noqa: PLC0415

        model_path = self._model_path()
        logger.info("Loading legacy model %s from %s", self.name, model_path)
        self._pipeline = pipeline(
            "text-generation",
            model=str(model_path),
            tokenizer=str(model_path),
            device=self.device,
            local_files_only=True,
        )
        return self._pipeline

    def _generate_sync(
        self,
        prompt: str,
        system: Optional[str],
        temperature: float,
        max_tokens: int,
    ) -> str:
        generator = self._load()
        text = f"{system}\n\n{prompt}" if system else prompt
        outputs = generator(
            text,
            max_new_tokens=max_tokens or self.max_new_tokens,
            do_sample=temperature > 0,
            temperature=max(temperature, 0.01),
            num_return_sequences=1,
            pad_token_id=getattr(generator.tokenizer, "eos_token_id", None),
        )
        return outputs[0]["generated_text"]

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        status = await self.status()
        if not status["available"]:
            raise ChatBackendError(status["reason"] or "backend unavailable")
        try:
            content = await asyncio.to_thread(
                self._generate_sync, prompt, system, temperature, max_tokens
            )
        except Exception as exc:  # noqa: BLE001
            raise ChatBackendError(f"{self.name} generation failed: {exc}") from exc
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": self.model or self.name,
            "content": content,
            "local": True,
        }


_GGUF_POOL_LOCK = threading.RLock()
_LOADED_GGUF_POOL: list["GGUFChatBackend"] = []
_EXTERNAL_MODEL_HOLDERS: "weakref.WeakSet[Any]" = weakref.WeakSet()
_GGUF_LOOP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def register_external_model(holder: Any) -> None:
    """Register an external model holder (such as vision_vlm) with an ``unload()`` method."""
    with _GGUF_POOL_LOCK:
        _EXTERNAL_MODEL_HOLDERS.add(holder)


def release_loaded_ggufs() -> int:
    """Unload all resident GGUF backends to reclaim UMA/VRAM for heavy external models."""
    with _GGUF_POOL_LOCK:
        unloaded = 0
        for item in list(_LOADED_GGUF_POOL):
            if item.unload():
                unloaded += 1
        return unloaded


def release_external_models() -> int:
    """Unload registered external models (such as vision_vlm) when LLM slots need headroom."""
    with _GGUF_POOL_LOCK:
        unloaded = 0
        for holder in list(_EXTERNAL_MODEL_HOLDERS):
            unload_fn = getattr(holder, "unload", None)
            if callable(unload_fn):
                try:
                    if unload_fn():
                        unloaded += 1
                except Exception:  # noqa: BLE001
                    pass
        return unloaded


def _gguf_loop_semaphore() -> asyncio.Semaphore:
    """Serialize concurrent GGUF inference per event loop without blocking AnyIO worker threads."""
    loop = asyncio.get_running_loop()
    sem = _GGUF_LOOP_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(1)
        _GGUF_LOOP_SEMAPHORES[loop] = sem
    return sem


def _is_windows_session_zero() -> bool:
    """Return True when running inside non-interactive Windows Session 0 (services)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes  # noqa: PLC0415

        session_id = ctypes.c_uint(0)
        ok = ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id))
        return bool(ok) and session_id.value == 0
    except Exception:  # noqa: BLE001
        return False


def _gpu_offload_supported() -> bool:
    """Return True when the installed llama_cpp runtime supports GPU offload (Vulkan/CUDA/Metal)."""
    if _is_windows_session_zero():
        return False
    try:
        import llama_cpp  # noqa: PLC0415

        fn = getattr(llama_cpp, "llama_supports_gpu_offload", None)
        return bool(fn()) if callable(fn) else False
    except Exception:  # noqa: BLE001
        return False


def _available_ram_bytes() -> Optional[int]:
    """Return free system RAM in bytes cleanly across Windows/POSIX without heavy deps."""
    try:
        import psutil  # noqa: PLC0415

        return int(psutil.virtual_memory().available)
    except Exception:  # noqa: BLE001
        pass
    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullAvailPhys)
        except Exception:  # noqa: BLE001
            pass
    return None


def _default_max_loaded_ggufs() -> int:
    raw = os.environ.get("JARVIS_MAX_LOADED_GGUFS", "").strip()
    if raw and raw.lower() != "auto":
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    # Keep 2 small GGUFs (e.g. 0.8B/1.2B fast + 4B brain) hot across UMA/shared GPU
    # when >= 4 GiB RAM remains free; fall back to 1 under memory pressure.
    avail = _available_ram_bytes()
    if avail is not None and avail >= int(4.0 * (1024**3)):
        return 2
    return 1


@dataclass
class GGUFChatBackend(ChatBackend):
    """Local GGUF inference via llama-cpp-python (lazy load, offline only).

    `llama-cpp-python` is an optional extra (`requirements/models.txt`): it
    needs a C compiler toolchain to build. When the package is missing the
    backend reports `available: false` with that exact reason — status also
    distinguishes a present model file from a missing one so the failure is
    diagnosable without reading logs.

    Maintains a process-wide LRU pool (`max_loaded_ggufs`, default 1) so
    switching between specialist small GGUFs on low-RAM hosts evicts prior
    contexts cleanly instead of triggering native out-of-memory aborts.
    """

    name: str = "gguf"
    kind: str = "gguf"
    model: str = ""
    path: str = ""
    n_ctx: int = 4096
    n_threads: int = 0  # 0 = llama.cpp default
    n_gpu_layers: int = 0
    max_loaded: Optional[int] = None
    api_base: Optional[str] = None
    api_model: Optional[str] = None
    api_timeout: float = 240.0
    api_transport: Any = field(default=None, repr=False)
    _llama: Any = field(default=None, repr=False)
    _loader: Any = field(default=None, repr=False)
    _remote: Optional[OpenAICompatChatBackend] = field(default=None, repr=False)

    def _remote_backend(self) -> Optional[OpenAICompatChatBackend]:
        if self._loader is not None or not self.api_base:
            return None
        if self._remote is None:
            self._remote = OpenAICompatChatBackend(
                name=self.name,
                kind="openai_compat",
                base_url=str(self.api_base),
                model=str(self.api_model or self.name),
                timeout=float(self.api_timeout),
                _transport=self.api_transport,
            )
        return self._remote

    def _model_file(self) -> Optional[Path]:
        if not self.path:
            return None
        resolved = _resolve(self.path)
        if resolved.is_file() and resolved.suffix.lower() == ".gguf":
            return resolved
        if resolved.is_dir():
            candidates = sorted(resolved.glob("*.gguf"))
            return candidates[0] if candidates else None
        return None

    def _load_llama_class(self) -> Any:
        if self._loader is not None:
            return self._loader
        from llama_cpp import Llama  # noqa: PLC0415

        return Llama

    def unload(self) -> bool:
        """Release the loaded Llama instance from RAM/VRAM."""
        with _GGUF_POOL_LOCK:
            had_model = self._llama is not None
            old = self._llama
            self._llama = None
            if self in _LOADED_GGUF_POOL:
                _LOADED_GGUF_POOL.remove(self)
            still_shared = old is not None and any(item._llama is old for item in _LOADED_GGUF_POOL)
            if had_model and not still_shared:
                del old
                gc.collect()
                logger.info("Unloaded GGUF model %s to free memory", self.name)
            return had_model

    async def status(self) -> dict[str, Any]:
        remote = self._remote_backend()
        if remote is not None:
            rst = await remote.status()
            if rst.get("available"):
                return {
                    "name": self.name,
                    "kind": self.kind,
                    "available": True,
                    "reason": f"serving via llama-swap OpenAI endpoint ({remote.base_url})",
                    "model": remote.model,
                    "path": self.path,
                    "base_url": remote.base_url,
                    "server_mode": "llama-swap",
                    "loaded": True,
                    "local": True,
                }
        has_runtime = importlib.util.find_spec("llama_cpp") is not None or self._loader is not None
        model_file = self._model_file()
        available = has_runtime and model_file is not None
        if not self.path:
            reason = "no GGUF model path configured"
        elif model_file is None:
            reason = f"GGUF model not found: {_resolve(self.path)} (offline-only; no downloads)"
        elif not has_runtime:
            reason = (
                "GGUF file is present but llama-cpp-python is not installed; "
                "install requirements/models.txt (needs a C toolchain: MSVC on Windows)"
            )
        else:
            reason = "local GGUF model is present; loads lazily on first use"
        return {
            "name": self.name,
            "kind": self.kind,
            "available": available,
            "reason": reason,
            "model": self.model or (model_file.name if model_file else self.name),
            "path": str(model_file) if model_file is not None else (str(_resolve(self.path)) if self.path else None),
            "runtime_installed": has_runtime,
            "model_present": model_file is not None,
            "loaded": self._llama is not None,
            "n_gpu_layers": self.n_gpu_layers,
            "gpu_offload_supported": _gpu_offload_supported() if has_runtime else False,
            "local": True,
        }

    def _load(self) -> Any:
        with _GGUF_POOL_LOCK:
            if self._llama is not None:
                if self in _LOADED_GGUF_POOL:
                    _LOADED_GGUF_POOL.remove(self)
                _LOADED_GGUF_POOL.append(self)
                return self._llama
            model_file = self._model_file()
            if model_file is None:
                raise ChatBackendError(f"GGUF model not found: {self.path}")
            if self._loader is None:
                try:
                    resolved_target = model_file.resolve()
                except OSError:
                    resolved_target = model_file
                for existing in list(_LOADED_GGUF_POOL):
                    if existing is self or existing._llama is None or existing._loader is not None:
                        continue
                    ex_file = existing._model_file()
                    if ex_file is None:
                        continue
                    try:
                        ex_resolved = ex_file.resolve()
                    except OSError:
                        ex_resolved = ex_file
                    if ex_resolved == resolved_target and int(existing.n_ctx) == int(self.n_ctx):
                        self._llama = existing._llama
                        _LOADED_GGUF_POOL.append(self)
                        return self._llama
            limit = self.max_loaded if self.max_loaded is not None else _default_max_loaded_ggufs()
            limit = max(1, int(limit))
            def _distinct_loaded_count() -> int:
                return len({id(item._llama) for item in _LOADED_GGUF_POOL if item._llama is not None}) or len(_LOADED_GGUF_POOL)
            while _distinct_loaded_count() >= limit and _LOADED_GGUF_POOL:
                victim = _LOADED_GGUF_POOL.pop(0)
                if victim is not self:
                    victim.unload()
            if self._loader is None:
                # Never co-load distinct models whose combined weights exceed ~3.4 GiB on UMA/iGPU
                # (prevents Vulkan ErrorOutOfDeviceMemory when swapping larger models).
                max_bytes = int(3.4 * (1024**3))
                try:
                    new_bytes = int(model_file.stat().st_size)
                except OSError:
                    new_bytes = 0
                def _loaded_bytes() -> int:
                    total = 0
                    seen_ids: set[int] = set()
                    for item in _LOADED_GGUF_POOL:
                        if item._llama is not None:
                            lid = id(item._llama)
                            if lid in seen_ids:
                                continue
                            seen_ids.add(lid)
                        mf = item._model_file()
                        if mf is not None:
                            try:
                                total += int(mf.stat().st_size)
                            except OSError:
                                pass
                    return total
                while _LOADED_GGUF_POOL and (_loaded_bytes() + new_bytes) > max_bytes:
                    victim = _LOADED_GGUF_POOL.pop(0)
                    if victim is not self:
                        victim.unload()
                # Reclaim external models (e.g. LFM3-VL-2B) when loading mid/large GGUFs or under <4 GiB free RAM.
                avail_ram = _available_ram_bytes()
                if new_bytes >= int(1.4 * (1024**3)) or (avail_ram is not None and avail_ram < int(4.0 * (1024**3))):
                    release_external_models()
            llama_cls = self._load_llama_class()
            logger.info("Loading GGUF model %s from %s", self.name, model_file)
            kwargs: dict[str, Any] = {
                "model_path": str(model_file),
                "n_ctx": int(self.n_ctx),
                "verbose": False,
            }
            if self._loader is None:
                kwargs["n_batch"] = 512
                kwargs["flash_attn"] = True
            if self.n_threads:
                kwargs["n_threads"] = int(self.n_threads)
            if self.n_gpu_layers and (self._loader is not None or _gpu_offload_supported()):
                kwargs["n_gpu_layers"] = int(self.n_gpu_layers)
            elif self.n_gpu_layers:
                logger.info("GPU offload unavailable in llama_cpp; loading %s on CPU", self.name)
            try:
                self._llama = llama_cls(**kwargs)
            except TypeError:
                kwargs.pop("flash_attn", None)
                kwargs.pop("n_batch", None)
                self._llama = llama_cls(**kwargs)
            _LOADED_GGUF_POOL.append(self)
            return self._llama

    @staticmethod
    def _configure_thinking_template(llama: Any, enable_thinking: bool = False) -> None:
        """Apply explicit Jinja ``enable_thinking`` on real llama-cpp-python models."""
        try:
            meta = getattr(llama, "metadata", None)
            model_obj = getattr(llama, "_model", None)
            if not isinstance(meta, dict) or model_obj is None:
                return
            orig_tmpl = getattr(llama, "_jarvis_orig_chat_template", None)
            if orig_tmpl is None:
                orig_tmpl = meta.get("tokenizer.chat_template")
                if not isinstance(orig_tmpl, str) or "enable_thinking" not in orig_tmpl:
                    setattr(llama, "_jarvis_orig_chat_template", "")
                    return
                setattr(llama, "_jarvis_orig_chat_template", orig_tmpl)
            if not orig_tmpl:
                return
            want = bool(enable_thinking)
            if getattr(llama, "_jarvis_thinking_mode", None) is want:
                return
            from llama_cpp.llama_chat_format import Jinja2ChatFormatter  # noqa: PLC0415

            eos_id = int(llama.token_eos())
            bos_id = int(llama.token_bos())
            eos = model_obj.token_get_text(eos_id) if eos_id != -1 else ""
            bos = model_obj.token_get_text(bos_id) if bos_id != -1 else ""
            prefix = "{% set enable_thinking = " + ("true" if want else "false") + " %}"
            fmt = Jinja2ChatFormatter(
                template=prefix + orig_tmpl,
                eos_token=eos,
                bos_token=bos,
                add_generation_prompt=True,
                stop_token_ids=[eos_id] if eos_id != -1 else None,
            )
            llama.chat_handler = fmt.to_chat_handler()
            setattr(llama, "_jarvis_thinking_mode", want)
        except Exception:  # noqa: BLE001
            pass

    def _generate_sync(
        self,
        prompt: str,
        system: Optional[str],
        temperature: float,
        max_tokens: int,
        json_schema: Optional[dict[str, Any]] = None,
        chat_messages: Optional[list[dict[str, str]]] = None,
    ) -> str:
        with _GGUF_POOL_LOCK:
            llama = self._load()
            if self._loader is None:
                self._configure_thinking_template(llama, enable_thinking=False)
            if json_schema is not None:
                create_chat = getattr(llama, "create_chat_completion", None)
                if self._loader is None and callable(create_chat):
                    import json as _json

                    schema_hint = (
                        "Reply ONLY with raw valid JSON matching the schema (no markdown, no explanation)."
                    )
                    sys_msg = f"{system}\n\n{schema_hint}" if system else schema_hint
                    model_hint = f"{self.name} {self.model or ''} {self.path or ''}".lower()
                    user_msg = prompt
                    if ("qwen3" in model_hint or "qwen35" in model_hint) and "/no_think" not in user_msg:
                        user_msg = user_msg.rstrip() + " /no_think"
                    fast_messages = [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": user_msg},
                    ]
                    fast_kwargs: dict[str, Any] = {
                        "max_tokens": int(max_tokens or 320),
                        "temperature": float(temperature),
                    }
                    try:
                        try:
                            fast_out = create_chat(
                                fast_messages,
                                chat_template_kwargs={"enable_thinking": False},
                                **fast_kwargs,
                            )
                        except TypeError:
                            fast_out = create_chat(fast_messages, **fast_kwargs)
                        _raise_if_truncated(fast_out, self.name)
                        candidate = _extract_json_block(_extract_chat_text(fast_out))
                        parsed = _normalize_plan_dict(_json.loads(candidate), json_schema)
                        if not _json_schema_errors(parsed, json_schema):
                            return _json.dumps(parsed, ensure_ascii=False)
                    except Exception:  # noqa: BLE001
                        logger.debug("Fast chat-JSON fallback to GBNF grammar for %s", self.name)

                # Grammar-constrained raw completion fallback: schema-valid JSON by construction.
                output = llama(
                    f"{system}\n\n{prompt}" if system else prompt,
                    max_tokens=int(max_tokens or 512),
                    temperature=float(temperature),
                    echo=False,
                    grammar=_grammar_for_schema(json_schema),
                )
                _raise_if_truncated(output, self.name)
                return _extract_completion_text(output)
            # Plain path: prefer the model's chat template (raw completion makes
            # Qwen3-class models loop without EOS). Fall back to raw completion
            # for runtimes without create_chat_completion.
            create_chat = getattr(llama, "create_chat_completion", None)
            if callable(create_chat):
                messages: list[dict[str, Any]] = []
                if system:
                    messages.append({"role": "system", "content": system})
                model_hint = f"{self.name} {self.model or ''} {self.path or ''}".lower()
                if chat_messages:
                    for idx, m in enumerate(chat_messages):
                        role = str(m.get("role") or "user").lower()
                        content = str(m.get("content") or "")
                        if not content or role == "system":
                            continue
                        if (
                            ("qwen3" in model_hint or "qwen35" in model_hint)
                            and role == "user"
                            and idx == len(chat_messages) - 1
                            and "/no_think" not in content
                        ):
                            content = content.rstrip() + " /no_think"
                        messages.append({"role": role, "content": content})
                else:
                    user_content = prompt
                    if ("qwen3" in model_hint or "qwen35" in model_hint) and "/no_think" not in user_content:
                        user_content = user_content.rstrip() + " /no_think"
                    messages.append({"role": "user", "content": user_content})
                is_non_qwen_specialist = any(k in model_hint for k in ("phi", "ministral", "lfm", "minicpm"))
                chat_kwargs: dict[str, Any] = {
                    "max_tokens": int(max_tokens or 512),
                    "temperature": float(temperature),
                    "presence_penalty": 0.0 if is_non_qwen_specialist else 1.5,
                }
                try:
                    output = create_chat(
                        messages, chat_template_kwargs={"enable_thinking": False}, **chat_kwargs
                    )
                except TypeError:
                    output = create_chat(messages, **chat_kwargs)
                _raise_if_truncated(output, self.name)
                content = _strip_think(_extract_chat_text(output))
                if not content:
                    raise ChatBackendError(
                        f"{self.name} returned an empty response after consuming its "
                        f"{int(max_tokens or 512)}-token generation budget"
                    )
                return content
            text = f"{system}\n\n{prompt}" if system else prompt
            output = llama(
                text,
                max_tokens=int(max_tokens or 512),
                temperature=float(temperature),
                echo=False,
            )
            _raise_if_truncated(output, self.name)
            return _strip_think(_extract_completion_text(output))

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        json_schema: Optional[dict[str, Any]] = None,
        messages: Optional[list[dict[str, str]]] = None,
    ) -> dict[str, Any]:
        remote = self._remote_backend()
        max_tokens = _effective_max_tokens(self.name, max_tokens)
        if remote is not None:
            rst = await remote.status()
            if rst.get("available"):
                # Release any prior in-process Llama so subprocess server holds UMA/VRAM cleanly
                if self._llama is not None:
                    self.unload()
                try:
                    res = await remote.generate(
                        prompt,
                        system=system,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        json_schema=json_schema,
                        messages=messages,
                    )
                    res["kind"] = self.kind
                    res["server_mode"] = "llama-swap"
                    return res
                except _RemoteTransportError as exc:
                    err_txt = str(exc)
                    if any(tok in err_txt for tok in ("ReadTimeout", "stalled beyond", "timed out")):
                        raise ChatBackendError(
                            f"llama-swap {self.name} timed out ({err_txt}); skipped duplicate in-process GGUF fallback"
                        ) from exc
                    if "502" in err_txt or "503" in err_txt:
                        free_gib = _free_ram_gib()
                        file_bytes = self._resolved_path().stat().st_size if self._resolved_path().is_file() else 0
                        if file_bytes >= 1_500_000_000 and free_gib is not None and free_gib < 3.5:
                            raise ChatBackendError(
                                f"llama-swap {self.name} failed ({err_txt}); skipped large in-process GGUF fallback at {free_gib:.2f} GiB free RAM"
                            ) from exc
                    logger.warning("llama-swap %s unreachable (%s); falling back to local GGUF", self.name, exc)

        status = await self.status()
        if not status["available"]:
            raise ChatBackendError(status["reason"] or "backend unavailable")
        try:
            async with _gguf_loop_semaphore():
                content = await asyncio.to_thread(
                    self._generate_sync, prompt, system, temperature, max_tokens, json_schema, messages
                )
        except ChatBackendError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ChatBackendError(f"{self.name} generation failed: {exc}") from exc
        return {
            "backend": self.name,
            "kind": self.kind,
            "model": status["model"],
            "content": content,
            "local": True,
        }


class ChatBackendRegistry:
    """Ordered collection of selectable chat backends."""

    def __init__(self) -> None:
        self._backends: dict[str, ChatBackend] = {}

    def register(self, backend: ChatBackend) -> None:
        self._backends[backend.name] = backend

    def get(self, name: str) -> Optional[ChatBackend]:
        return self._backends.get(name)

    @property
    def names(self) -> list[str]:
        return list(self._backends)

    async def status(self) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            *(backend.status() for backend in self._backends.values()),
            return_exceptions=True,
        )
        statuses: list[dict[str, Any]] = []
        for backend, result in zip(self._backends.values(), results):
            if isinstance(result, Exception):
                statuses.append(
                    {
                        "name": backend.name,
                        "kind": backend.kind,
                        "available": False,
                        "reason": f"status check failed: {result}",
                    }
                )
            else:
                statuses.append(result)
        return statuses

    async def generate(
        self,
        name: str,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        json_schema: Optional[dict[str, Any]] = None,
        messages: Optional[list[dict[str, str]]] = None,
    ) -> dict[str, Any]:
        backend = self.get(name)
        if backend is None:
            raise ChatBackendError(f"unknown backend {name!r}; available: {', '.join(self.names)}")
        # Only forward json_schema / messages to backends that accept them:
        # backends without structured-output support must fail honestly rather
        # than silently dropping the schema.
        extra: dict[str, Any] = {}
        try:
            parameters = inspect.signature(backend.generate).parameters
        except (TypeError, ValueError):
            parameters = {}
        has_var_kw = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        if json_schema is not None:
            if "json_schema" not in parameters and not has_var_kw:
                raise ChatBackendError(
                    f"backend {name!r} does not support json_schema structured output"
                )
            extra["json_schema"] = json_schema
        if messages is not None and ("messages" in parameters or has_var_kw):
            extra["messages"] = messages
        return await backend.generate(
            prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            **extra,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Mapping[str, Any],
        models: Any = None,
        *,
        include_kernel: bool = True,
    ) -> "ChatBackendRegistry":
        registry = cls()
        cfg = dict(settings.get("model_backends") or {})

        ollama_cfg = dict(cfg.get("ollama") or {})
        providers = settings.get("providers") or {}
        ollama_host = str(ollama_cfg.get("host") or providers.get("ollama_host") or "").strip()
        env_ollama = os.environ.get("JARVIS_ENABLE_OLLAMA", "").strip().lower() in {"1", "true", "yes", "on"}
        if (bool(ollama_cfg) or bool(providers.get("ollama_host")) or env_ollama) and ollama_cfg.get("enabled") is not False:
            registry.register(
                OllamaChatBackend(
                    host=ollama_host or "http://localhost:11434",
                    model=str(ollama_cfg.get("model") or "qwen2.5:3b"),
                    timeout=float(ollama_cfg.get("timeout", 120.0)),
                )
            )

        if include_kernel:
            registry.register(KernelChatBackend(models=models))

        llama_swap = dict(cfg.get("llama_swap") or {})
        env_swap_url = os.environ.get("JARVIS_LLAMA_SWAP_URL", "").strip()
        swap_enabled = bool(llama_swap.get("enabled", False)) or bool(env_swap_url)
        swap_base_url = (
            env_swap_url
            or str(llama_swap.get("base_url") or "http://127.0.0.1:8080/v1")
        ) if swap_enabled else None

        max_loaded = cfg.get("max_loaded_ggufs")
        if max_loaded is None or str(max_loaded).strip().lower() in {"", "auto"}:
            max_loaded_int = None
        else:
            max_loaded_int = max(1, int(max_loaded))
        for entry in cfg.get("legacy") or []:
            if not isinstance(entry, Mapping):
                continue
            name = str(entry.get("name") or entry.get("model") or "legacy")
            entry_kind = str(entry.get("kind") or "").lower()
            entry_path = str(entry.get("path") or "")
            if entry_kind in {"openai_compat", "llama_swap", "llama-swap"}:
                registry.register(
                    OpenAICompatChatBackend(
                        name=name,
                        kind="openai_compat",
                        base_url=str(entry.get("base_url") or swap_base_url or "http://127.0.0.1:8080/v1"),
                        model=str(entry.get("model") or name),
                        api_key=str(entry.get("api_key") or ""),
                        timeout=float(entry.get("timeout", 240.0)),
                    )
                )
                continue
            wants_gguf = entry_kind == "gguf" or entry_path.lower().endswith(".gguf")
            if wants_gguf:
                slot_api_base = entry.get("base_url") or swap_base_url
                registry.register(
                    GGUFChatBackend(
                        name=name,
                        model=str(entry.get("model") or Path(entry_path).name or name),
                        path=entry_path,
                        n_ctx=int(entry.get("n_ctx", 4096)),
                        n_threads=int(entry.get("n_threads", 0)),
                        n_gpu_layers=int(entry.get("n_gpu_layers", cfg.get("n_gpu_layers", 0)) or 0),
                        max_loaded=max_loaded_int,
                        api_base=str(slot_api_base) if slot_api_base else None,
                        api_model=str(entry.get("api_model") or name),
                        api_timeout=float(entry.get("timeout", 240.0)),
                    )
                )
                continue
            registry.register(
                TransformersChatBackend(
                    name=name,
                    model=str(entry.get("model") or name),
                    path=str(entry.get("path") or ""),
                    max_new_tokens=int(entry.get("max_new_tokens", 256)),
                    device=int(entry.get("device", -1)),
                )
            )
        return registry
