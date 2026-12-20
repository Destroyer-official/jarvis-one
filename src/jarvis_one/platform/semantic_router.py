"""Layer 0 sub-10 ms semantic intent & skill router for JARVIS ONE.

Sits ahead of the LLM planner and tool menu:
  * Tier 0 deterministic keyword/regex rules (0 ms).
  * Fast embedding cosine similarity (reuses an already-loaded dense embedder
    when available, otherwise uses a zero-RAM hashed token/char-trigram vector
    space running in <1 ms on CPU).
  * Progressive-disclosure skill summaries (`SKILL.md` 1-liners) share the
    exact same router index without bloating LLM prompts.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_DIM = 256


@dataclass(frozen=True)
class RouteEntry:
    name: str
    description: str
    kind: str = "tool"  # tool | skill | category
    category: str = "general"
    examples: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def searchable_text(self) -> str:
        return " ".join([self.name.replace(".", " ").replace("_", " "), self.description, *self.examples]).strip()


@dataclass(frozen=True)
class RouteMatch:
    name: str
    kind: str
    category: str
    score: float
    source: str  # dense | lexical
    description: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "category": self.category,
            "score": round(float(self.score), 4),
            "source": self.source,
            "description": self.description,
            "metadata": dict(self.metadata),
        }


def _hashed_vector(text: str, dim: int = _DIM) -> list[float]:
    """Zero-dependency hashed token + char-trigram TF vector normalized to L2=1."""
    vec = [0.0] * dim
    raw = str(text or "").lower().strip()
    if not raw:
        return vec
    tokens = _TOKEN_RE.findall(raw)
    for tok in tokens:
        h = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).hexdigest(), 16)
        vec[h % dim] += 2.0 if (h & 1) else -2.0
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                tri = tok[i : i + 3]
                ht = int(hashlib.blake2b(tri.encode("utf-8"), digest_size=4).hexdigest(), 16)
                vec[ht % dim] += 0.6 if (ht & 1) else -0.6
    # Bigrams capture intent phrases like "disk space", "send file", "git status"
    for i in range(len(tokens) - 1):
        bg = f"{tokens[i]}_{tokens[i + 1]}"
        hb = int(hashlib.blake2b(bg.encode("utf-8"), digest_size=4).hexdigest(), 16)
        vec[hb % dim] += 1.4 if (hb & 1) else -1.4
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    dot = sum(a[i] * b[i] for i in range(n))
    na = math.sqrt(sum(a[i] * a[i] for i in range(n)))
    nb = math.sqrt(sum(b[i] * b[i] for i in range(n)))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class SemanticRouter:
    """Sub-10 ms semantic router over tools, categories, and learned skills."""

    DEFAULT_DENSE_THRESHOLD = 0.56
    DEFAULT_LEXICAL_THRESHOLD = 0.34

    def __init__(
        self,
        *,
        embed_fn: Optional[Callable[[list[str]], list[list[float]]]] = None,
        dense_threshold: float = DEFAULT_DENSE_THRESHOLD,
        lexical_threshold: float = DEFAULT_LEXICAL_THRESHOLD,
    ) -> None:
        self._embed_fn = embed_fn
        self.dense_threshold = float(dense_threshold)
        self.lexical_threshold = float(lexical_threshold)
        self._entries: dict[str, RouteEntry] = {}
        self._lexical_vecs: dict[str, list[float]] = {}
        self._dense_vecs: dict[str, list[float]] = {}
        self._preact_store: Any = None

    def sync_preact_fsms(self, fsm_dir: Any = None) -> int:
        """Index compiled PreAct state machines (`skills/gui_fsm/*.json`) into Layer 0."""
        try:
            from jarvis_one.desktop.preact_fsm import PreActStore  # noqa: PLC0415

            store = PreActStore(fsm_dir=fsm_dir)
            self._preact_store = store
            count = 0
            for fsm in store.list_fsms():
                self.register(
                    RouteEntry(
                        name=fsm.slug,
                        description=f"PreAct compiled GUI FSM: {fsm.name} ({fsm.goal_pattern})",
                        kind="preact_fsm",
                        category="automation",
                        examples=tuple(fsm.examples or [fsm.goal_pattern]),
                        metadata={"goal_pattern": fsm.goal_pattern, "slot_names": list(fsm.slot_names), "llm_calls": 0},
                    )
                )
                count += 1
            return count
        except Exception:  # noqa: BLE001
            return 0

    def match_preact_fsm(self, query: str) -> Optional[dict[str, Any]]:
        """Layer 0 zero-LLM PreAct FSM match returning `{fsm, slots, llm_calls: 0}` or None."""
        store = self._preact_store
        if store is None:
            try:
                from jarvis_one.desktop.preact_fsm import PreActStore  # noqa: PLC0415

                store = PreActStore()
                self._preact_store = store
            except Exception:  # noqa: BLE001
                return None
        hit = store.match_goal(query)
        if hit is None:
            return None
        fsm, slots = hit
        return {"fsm": fsm, "slots": slots, "slug": fsm.slug, "llm_calls": 0}

    def register(self, entry: RouteEntry) -> None:
        key = f"{entry.kind}:{entry.name}"
        self._entries[key] = entry
        self._lexical_vecs[key] = _hashed_vector(entry.searchable_text())
        self._dense_vecs.pop(key, None)

    def register_many(self, entries: Sequence[RouteEntry]) -> int:
        for e in entries:
            self.register(e)
        return len(entries)

    def remove(self, name: str, kind: str = "skill") -> bool:
        key = f"{kind}:{name}"
        removed = self._entries.pop(key, None) is not None
        self._lexical_vecs.pop(key, None)
        self._dense_vecs.pop(key, None)
        return removed

    def _ensure_dense(self) -> bool:
        if self._embed_fn is None:
            return False
        missing = [k for k in self._entries if k not in self._dense_vecs]
        if not missing:
            return bool(self._dense_vecs)
        try:
            texts = [self._entries[k].searchable_text() for k in missing]
            vectors = self._embed_fn(texts)
            if len(vectors) != len(missing):
                return False
            for k, v in zip(missing, vectors):
                self._dense_vecs[k] = [float(x) for x in v]
            return True
        except Exception:  # noqa: BLE001
            return False

    def route(
        self,
        query: str,
        *,
        top_k: int = 5,
        kind: Optional[str] = None,
    ) -> dict[str, Any]:
        """Rank registered entries in <10 ms and report whether top hit is confident."""
        t0 = time.perf_counter()
        raw = str(query or "").strip()
        if not raw or not self._entries:
            return {
                "query": raw,
                "source": "none",
                "confident": False,
                "matches": [],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        keys = [
            k for k, entry in self._entries.items()
            if kind is None or entry.kind == kind
        ]
        if not keys:
            return {
                "query": raw,
                "source": "none",
                "confident": False,
                "matches": [],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        source = "lexical"
        threshold = self.lexical_threshold
        q_dense: Optional[list[float]] = None
        if self._ensure_dense() and self._embed_fn is not None:
            try:
                vecs = self._embed_fn([raw])
                if vecs and vecs[0]:
                    q_dense = [float(x) for x in vecs[0]]
                    source = "dense"
                    threshold = self.dense_threshold
            except Exception:  # noqa: BLE001
                q_dense = None

        q_lex = _hashed_vector(raw)
        scored: list[RouteMatch] = []
        q_tokens = set(_TOKEN_RE.findall(raw.lower()))
        for k in keys:
            entry = self._entries[k]
            if q_dense is not None and k in self._dense_vecs:
                score = _cosine(q_dense, self._dense_vecs[k])
            else:
                score = _cosine(q_lex, self._lexical_vecs[k])
                # Small exact-token boost improves precision on short queries like "git diff"
                e_tokens = set(_TOKEN_RE.findall(entry.searchable_text().lower()))
                if q_tokens and e_tokens:
                    overlap = len(q_tokens & e_tokens) / max(1, len(q_tokens))
                    score = max(0.0, min(1.0, 0.55 * max(0.0, score) + 0.45 * overlap))
            scored.append(
                RouteMatch(
                    name=entry.name,
                    kind=entry.kind,
                    category=entry.category,
                    score=score,
                    source=source,
                    description=entry.description,
                    metadata=entry.metadata,
                )
            )
        scored.sort(key=lambda m: m.score, reverse=True)
        top = scored[: max(1, int(top_k or 5))]
        return {
            "query": raw,
            "source": source,
            "confident": bool(top and top[0].score >= threshold),
            "threshold": threshold,
            "top": top[0].to_dict() if top else None,
            "matches": [m.to_dict() for m in top],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def sync_tools(self, tool_specs: Sequence[Mapping[str, Any]]) -> int:
        count = 0
        for spec in tool_specs:
            name = str(spec.get("name") or "").strip()
            if not name:
                continue
            self.register(
                RouteEntry(
                    name=name,
                    description=str(spec.get("description") or ""),
                    kind="tool",
                    category=str(spec.get("category") or "general"),
                    metadata={"safety": str(spec.get("safety") or "safe")},
                )
            )
            count += 1
        return count


def build_default_router(
    *,
    embed_fn: Optional[Callable[[list[str]], list[list[float]]]] = None,
) -> SemanticRouter:
    """Create a SemanticRouter pre-populated with canonical JARVIS ONE intents."""
    router = SemanticRouter(embed_fn=embed_fn)
    router.register_many(
        [
            RouteEntry(
                "pc_search",
                "Fast whole-PC file search, directory listing, folder creation, and code symbol lookup across drives",
                "category",
                "files",
                ("find file", "where is", "list files", "create folder", "mkdir", "new folder on desktop", "search disk", "search D drive", "locate function", "find symbol", "find class"),
            ),
            RouteEntry("pc_read_chunk", "Read exact file lines or AST function/class body snippet", "category", "files", ("read lines", "show function", "get snippet", "inspect code")),
            RouteEntry("memory_recall", "Search long-term memory, facts, past conversations, and working brief", "category", "memory", ("what do you remember", "recall fact", "previous chat", "my preference")),
            RouteEntry("memory_write", "Remember a new personal fact, preference, or project note", "category", "memory", ("remember that", "save fact", "note that", "store this", "remember my", "preferred language")),
            RouteEntry(
                "exec_shell",
                "Run PowerShell, Windows CLI, Git, system commands, time, volume, power, sleep, lock, or inspect PC",
                "category",
                "system",
                ("powershell", "run command", "terminal", "check processes", "git status", "disk usage", "what time", "current time", "sleep my pc", "hibernate", "lock pc", "mute volume", "unmute", "set volume", "shutdown", "restart pc"),
            ),
            RouteEntry("exec_python", "Execute Python code, pytest unit tests, data processing, calculations, or automation scripts", "category", "coding", ("run python", "run pytest", "unit tests", "calculate", "parse json", "write script", "debug code")),
            RouteEntry("browser_control", "Navigate websites, click, fill forms, scrape dynamic web pages with Playwright", "category", "web", ("open website", "browse url", "playwright", "web form", "scrape page")),
            RouteEntry("ui_control", "Interact with native Windows GUI apps, buttons, windows, menus, and screenshots via UIA", "category", "automation", ("click button", "click the", "focus window", "type into app", "ui automation", "take a screenshot", "toggle checkbox")),
            RouteEntry("vision_control", "Capture screenshot, read screen OCR, and describe visible desktop UI", "category", "vision", ("screenshot", "what is on my screen", "read screen", "ocr image", "describe screen")),
            RouteEntry("research", "Search the live web, verify facts, and summarize online documentation", "category", "research", ("search internet", "search the internet", "web research", "latest news", "release notes", "look up online")),
            RouteEntry("whatsapp", "Check WhatsApp status, chats, or send messages/files via WhatsApp", "category", "messaging", ("send via whatsapp", "via whatsapp", "whatsapp message", "check whatsapp")),
        ]
    )
    return router
