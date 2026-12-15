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
import importlib.util
import inspect
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx

from .paths import REPO_ROOT

logger = logging.getLogger("jarvis_one.platform.chat_backends")


class ChatBackendError(RuntimeError):
    """A backend could not answer (unavailable, timeout or model error)."""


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


def _strip_think(text: str) -> str:
    """Remove <think>...</think> blocks some models emit despite no-think mode.

    An unterminated block (token cap hit mid-thought) is dropped entirely —
    leaking raw reasoning is worse than returning the (empty) remainder;
    callers with larger budgets get the closed-block strip instead.
    """
    import re

    cleaned = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL)
    if "<think>" in cleaned:
        cleaned = cleaned.split("<think>", 1)[0].strip()
    return cleaned.strip()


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


@dataclass
class OllamaChatBackend(ChatBackend):
    """Local Ollama HTTP backend."""

    name: str = "ollama"
    kind: str = "ollama"
    host: str = "http://localhost:11434"
    model: str = "qwen2.5:3b"
    timeout: float = 120.0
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
    ) -> dict[str, Any]:
        if json_schema is not None and not isinstance(json_schema, dict):
            raise ChatBackendError(
                f"json_schema must be an object, got {type(json_schema).__name__}"
            )
        # Short-circuit a known-down backend instead of paying a POST attempt.
        st = await self.status()
        if not st.get("available"):
            raise ChatBackendError(str(st.get("reason") or "Ollama unavailable"))
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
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


@dataclass
class GGUFChatBackend(ChatBackend):
    """Local GGUF inference via llama-cpp-python (lazy load, offline only).

    `llama-cpp-python` is an optional extra (`requirements/models.txt`): it
    needs a C compiler toolchain to build. When the package is missing the
    backend reports `available: false` with that exact reason — status also
    distinguishes a present model file from a missing one so the failure is
    diagnosable without reading logs.
    """

    name: str = "gguf"
    kind: str = "gguf"
    model: str = ""
    path: str = ""
    n_ctx: int = 4096
    n_threads: int = 0  # 0 = llama.cpp default
    _llama: Any = field(default=None, repr=False)
    _loader: Any = field(default=None, repr=False)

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

    async def status(self) -> dict[str, Any]:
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
            "local": True,
        }

    def _load(self) -> Any:
        if self._llama is not None:
            return self._llama
        model_file = self._model_file()
        if model_file is None:
            raise ChatBackendError(f"GGUF model not found: {self.path}")
        llama_cls = self._load_llama_class()
        logger.info("Loading GGUF model %s from %s", self.name, model_file)
        kwargs: dict[str, Any] = {"model_path": str(model_file), "n_ctx": int(self.n_ctx), "verbose": False}
        if self.n_threads:
            kwargs["n_threads"] = int(self.n_threads)
        self._llama = llama_cls(**kwargs)
        return self._llama

    def _generate_sync(
        self,
        prompt: str,
        system: Optional[str],
        temperature: float,
        max_tokens: int,
        json_schema: Optional[dict[str, Any]] = None,
    ) -> str:
        llama = self._load()
        if json_schema is not None:
            # Grammar-constrained raw completion (proven path for both
            # qwen2.5 and qwen3): schema-valid JSON by construction.
            output = llama(
                f"{system}\n\n{prompt}" if system else prompt,
                max_tokens=int(max_tokens or 512),
                temperature=float(temperature),
                echo=False,
                grammar=_grammar_for_schema(json_schema),
            )
            return _extract_completion_text(output)
        # Plain path: prefer the model's chat template (raw completion makes
        # Qwen3-class models loop without EOS). Fall back to raw completion
        # for runtimes without create_chat_completion.
        create_chat = getattr(llama, "create_chat_completion", None)
        if callable(create_chat):
            messages: list[dict[str, Any]] = []
            if system:
                messages.append({"role": "system", "content": system})
            user_content = prompt
            # Qwen3 hybrid-thinking models: ask for no-think mode explicitly
            # (the chat_template_kwargs path is ignored by some runtimes).
            model_hint = f"{self.name} {self.model or ''} {self.path or ''}".lower()
            if "qwen3" in model_hint and "/no_think" not in user_content:
                user_content = user_content.rstrip() + " /no_think"
            messages.append({"role": "user", "content": user_content})
            chat_kwargs: dict[str, Any] = {
                "max_tokens": int(max_tokens or 512),
                "temperature": float(temperature),
                "presence_penalty": 1.5,
            }
            try:
                output = create_chat(
                    messages, chat_template_kwargs={"enable_thinking": False}, **chat_kwargs
                )
            except TypeError:
                output = create_chat(messages, **chat_kwargs)
            return _strip_think(_extract_chat_text(output))
        text = f"{system}\n\n{prompt}" if system else prompt
        output = llama(
            text,
            max_tokens=int(max_tokens or 512),
            temperature=float(temperature),
            echo=False,
        )
        return _strip_think(_extract_completion_text(output))

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        json_schema: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        status = await self.status()
        if not status["available"]:
            raise ChatBackendError(status["reason"] or "backend unavailable")
        try:
            content = await asyncio.to_thread(
                self._generate_sync, prompt, system, temperature, max_tokens, json_schema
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
    ) -> dict[str, Any]:
        backend = self.get(name)
        if backend is None:
            raise ChatBackendError(f"unknown backend {name!r}; available: {', '.join(self.names)}")
        # Only forward json_schema to backends that accept it: backends
        # without structured-output support must fail honestly rather than
        # silently dropping the schema. No schema -> no kwarg (back-compat).
        extra: dict[str, Any] = {}
        if json_schema is not None:
            try:
                parameters = inspect.signature(backend.generate).parameters
            except (TypeError, ValueError):
                parameters = {}
            accepts = "json_schema" in parameters or any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
            if not accepts:
                raise ChatBackendError(
                    f"backend {name!r} does not support json_schema structured output"
                )
            extra["json_schema"] = json_schema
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
        registry.register(
            OllamaChatBackend(
                host=str(ollama_cfg.get("host") or providers.get("ollama_host") or "http://localhost:11434"),
                model=str(ollama_cfg.get("model") or "qwen2.5:3b"),
                timeout=float(ollama_cfg.get("timeout", 120.0)),
            )
        )

        if include_kernel:
            registry.register(KernelChatBackend(models=models))

        for entry in cfg.get("legacy") or []:
            if not isinstance(entry, Mapping):
                continue
            name = str(entry.get("name") or entry.get("model") or "legacy")
            entry_path = str(entry.get("path") or "")
            wants_gguf = str(entry.get("kind") or "").lower() == "gguf" or entry_path.lower().endswith(".gguf")
            if wants_gguf:
                registry.register(
                    GGUFChatBackend(
                        name=name,
                        model=str(entry.get("model") or Path(entry_path).name or name),
                        path=entry_path,
                        n_ctx=int(entry.get("n_ctx", 4096)),
                        n_threads=int(entry.get("n_threads", 0)),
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
