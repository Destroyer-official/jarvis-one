"""
Explicit STT language routing across fast specialist offline recognizers.

Routes audio without stalling on heavy models:
  - English (``en`` / ``en-*`` / `"english"`) -> ``stt_sherpa`` (Moonshine)
  - Indic (``bn``, ``hi``, etc. via ``language``, voice ``command``, or config)
    -> ``stt_indic`` (IndicConformer-600M CTC ONNX)
  - Other languages or auto language detection -> lazy ``stt_whisper`` fallback
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from jarvis_one.plugins.stt_indic.plugin import (
    INDIC_LANGUAGES,
    INDIC_LANGUAGE_ALIASES,
    normalize_indic_language,
)

_NON_INDIC_ALIASES: dict[str, str] = {
    "en": "en",
    "english": "en",
    "fr": "fr",
    "french": "fr",
    "de": "de",
    "german": "de",
    "es": "es",
    "spanish": "es",
    "ja": "ja",
    "japanese": "ja",
    "zh": "zh",
    "chinese": "zh",
    "mandarin": "zh",
    "ar": "ar",
    "arabic": "ar",
    "ru": "ru",
    "russian": "ru",
    "pt": "pt",
    "portuguese": "pt",
    "it": "it",
    "italian": "it",
    "ko": "ko",
    "korean": "ko",
}

_COMMAND_LANG_RE = re.compile(
    r"\b(?:in|to|using|use|speak|switch\s+to|transcribe(?:\s+in)?|listen(?:\s+in)?)\s+"
    r"([a-z]{2,15}(?:-[a-z]{2,4})?)\b",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class STTRoute:
    plugin: str
    tool: str
    language: Optional[str]
    reason: str


def normalize_language_code(value: Optional[str]) -> Optional[str]:
    """Normalize language code or English/Indic/world language name."""
    if not value:
        return None
    raw = str(value).strip().lower().replace("_", "-")
    if not raw or raw in {"auto", "detect", "auto-detect"}:
        return None
    indic = normalize_indic_language(raw)
    if indic:
        return indic
    if raw in _NON_INDIC_ALIASES:
        return _NON_INDIC_ALIASES[raw]
    primary = raw.split("-", 1)[0]
    if primary in _NON_INDIC_ALIASES:
        return _NON_INDIC_ALIASES[primary]
    if 2 <= len(primary) <= 3 and primary.isalpha():
        return primary
    return None


def parse_language_from_command(command: Optional[str]) -> Optional[str]:
    """Extract an explicit language hint from a voice command string."""
    if not command or not str(command).strip():
        return None
    text = str(command).strip().lower()
    for match in _COMMAND_LANG_RE.finditer(text):
        candidate = match.group(1).lower()
        if candidate in _NON_INDIC_ALIASES:
            return _NON_INDIC_ALIASES[candidate]
        indic = normalize_indic_language(candidate)
        if indic:
            return indic
        if len(candidate) in (2, 3) and candidate in INDIC_LANGUAGES:
            return candidate
    tokens = set(re.findall(r"[a-z]+", text))
    for alias in (*INDIC_LANGUAGE_ALIASES, "english", "french", "spanish", "german", "japanese"):
        if alias in tokens:
            return normalize_language_code(alias)
    return None


def resolve_stt_language(
    *,
    language: Optional[str] = None,
    command: Optional[str] = None,
    settings: Optional[Mapping[str, Any]] = None,
) -> tuple[Optional[str], str]:
    """Resolve effective target language and where it came from."""
    if language is not None:
        raw = str(language).strip().lower()
        if raw in {"auto", "detect", "auto-detect"}:
            return None, "explicit_auto_lid"
        norm = normalize_language_code(raw)
        if norm:
            return norm, "explicit_language"
        if raw:
            return raw, "explicit_language"

    cmd_lang = parse_language_from_command(command)
    if cmd_lang:
        return cmd_lang, "voice_command"

    if isinstance(settings, Mapping):
        voice_cfg = settings.get("voice") or {}
        if isinstance(voice_cfg, Mapping):
            cfg_val = (
                voice_cfg.get("stt_language")
                or voice_cfg.get("indic_language")
                or voice_cfg.get("language")
            )
            if cfg_val is not None:
                cfg_norm = normalize_language_code(str(cfg_val))
                if cfg_norm:
                    return cfg_norm, "config"
    return None, "auto_lid"


def select_stt_route(
    *,
    language: Optional[str] = None,
    command: Optional[str] = None,
    settings: Optional[Mapping[str, Any]] = None,
) -> STTRoute:
    """Choose the primary STT plugin & tool for ``language`` / ``command`` / ``settings``."""
    resolved, source = resolve_stt_language(
        language=language,
        command=command,
        settings=settings,
    )
    if resolved == "en":
        return STTRoute(
            plugin="stt_sherpa",
            tool="stt_sherpa.transcribe",
            language="en",
            reason=f"{source}:en->stt_sherpa",
        )
    if resolved in INDIC_LANGUAGES:
        return STTRoute(
            plugin="stt_indic",
            tool="stt_indic.transcribe",
            language=resolved,
            reason=f"{source}:{resolved}->stt_indic",
        )
    return STTRoute(
        plugin="stt_whisper",
        tool="stt.transcribe",
        language=resolved,
        reason=f"{source}:{resolved or 'auto'}->stt_whisper",
    )


async def transcribe_routed(
    registry: Any,
    *,
    audio_b64: str,
    language: Optional[str] = None,
    command: Optional[str] = None,
    settings: Optional[Mapping[str, Any]] = None,
    format: str = "auto",
    sample_rate: int = 16000,
    tool_resolver: Optional[Any] = None,
) -> Optional[dict[str, Any]]:
    """Route an STT transcription request to Moonshine, IndicConformer, or Whisper."""
    route = select_stt_route(language=language, command=command, settings=settings)

    async def _invoke(target: STTRoute) -> Optional[dict[str, Any]]:
        if tool_resolver is not None:
            tool = await tool_resolver(target.tool)
        elif registry is not None:
            tool = await registry.ensure_tool(target.tool)
        else:
            return None
        if tool is None:
            return None
        kwargs: dict[str, Any] = {"audio_b64": audio_b64}
        if target.language is not None:
            kwargs["language"] = target.language
        if target.plugin in {"stt_sherpa", "stt_indic"}:
            kwargs["format"] = format
            kwargs["sample_rate"] = sample_rate
        res = await tool.handler(**kwargs)
        if isinstance(res, dict):
            res.setdefault("routed_provider", target.plugin)
            res.setdefault("routed_tool", target.tool)
            res.setdefault("route_reason", target.reason)
        return res

    result = await _invoke(route)
    if result is not None and (result.get("available") is not False or route.plugin == "stt_whisper"):
        return result

    # Fall back to lazy Whisper when primary English/Indic recognizer is unavailable
    if route.plugin != "stt_whisper":
        fallback = STTRoute(
            plugin="stt_whisper",
            tool="stt.transcribe",
            language=route.language,
            reason=f"fallback({route.reason})->stt_whisper",
        )
        fb_res = await _invoke(fallback)
        if fb_res is not None:
            return fb_res

    return result
