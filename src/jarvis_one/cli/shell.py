"""
JARVIS ONE CLI shell — interactive terminal interface.

Shares the same kernel, memory, and integration as the web gateway.
"""

from __future__ import annotations

import asyncio
import cmd
import shutil
import sys
from collections.abc import Mapping
from typing import Any, Optional

from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs, LOG_DIR
from jarvis_one.core.final_integration import FinalSystemIntegration


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    """Return `value` if it is a mapping, else an empty mapping."""
    return value if isinstance(value, Mapping) else {}


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read `name` from a mapping or an object's attribute, else `default`."""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _safe_len(value: Any) -> int:
    try:
        return len(value)
    except TypeError:
        return 0


def _as_list(value: Any) -> list[Any]:
    """Coerce recall results to a list; a lone mapping counts as one item."""
    if value is None:
        return []
    if isinstance(value, Mapping):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _relevance_text(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return "?"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "?"


class JarvisShell(cmd.Cmd):
    """Interactive JARVIS ONE shell."""

    intro = (
        "\n"
        "  ██╗ █████╗ ██████╗ ██╗   ██╗██╗███████╗\n"
        "  ██║██╔══██╗██╔══██╗██║   ██║██║██╔════╝\n"
        "  ██║███████║██████╔╝██║   ██║██║██████╗\n"
        "  ██    ██║██╔══██║██╔══██╗╚██╗ ██╔╝██║╚════██║\n"
        "  ███████║██║  ██║██║  ██║ ╚███╔╝ ██║███████║\n"
        "      ╚═╝╚═╝  ╚═╝╚═══╝ ╚═╝  ╚══╝ ╚═╝╚══════╝\n"
        "  =========================================\n"
        "   JARVIS ONE — Interactive Terminal Shell\n"
        "  =========================================\n"
    )
    prompt = "jarvis> "

    def __init__(self) -> None:
        super().__init__()
        settings = load_settings()
        ensure_runtime_dirs()
        self.memory = MemoryAPI(settings)
        self.integration = FinalSystemIntegration()
        self.status = self.integration.integrate_all_components()
        self.session_id = "cli_session"

    # ── commands ───────────────────────────────────────────────────────────

    def do_status(self, arg: str) -> None:
        """Show system integration status."""
        s = getattr(self, "status", None)
        print(f"Integrated : {'yes' if _field(s, 'is_integrated') else 'partial'}")
        integrated = _field(s, "integrated_modules") or 0
        total = _field(s, "total_modules") or 0
        print(f"Modules    : {integrated}/{total}")
        failed = _field(s, "failed_modules") or []
        if isinstance(failed, str):
            failed = [failed]
        else:
            try:
                failed = [str(item) for item in failed]
            except TypeError:
                failed = []
        print(f"Failed     : {', '.join(failed) or 'none'}")
        print(f"Import issues: {_safe_len(_field(s, 'import_failures'))}")
        h = _mapping_or_empty(self.memory.health())
        print(f"Memory tiers: working={h.get('working', 'unknown')}, episodic={h.get('episodic_sqlite', 'unknown')}, "
              f"semantic={h.get('semantic_sqlite', 'unknown')}, archival={h.get('archival_vector', 'unknown')}, graph={h.get('graph', 'unknown')}")

    def do_remember(self, arg: str) -> None:
        """remember <user_input> | <assistant_response>
        Store a conversation turn in memory."""
        if "|" not in arg:
            print("Usage: remember <user_input> | <assistant_response>")
            return
        user_input, assistant_response = [x.strip() for x in arg.split("|", 1)]
        mid = self.memory.remember(
            session_id=self.session_id,
            user_input=user_input,
            assistant_response=assistant_response,
        )
        print(f"Stored: {mid}")

    def do_recall(self, arg: str) -> None:
        """recall <query>
        Retrieve relevant memories."""
        if not arg.strip():
            print("Usage: recall <query>")
            return
        results = _as_list(self.memory.recall(self.session_id, arg.strip(), top_k=5))
        if not results:
            print("No memories found.")
            return
        print(f"\n{len(results)} memory/ies:")
        for m in results:
            tier = _field(m, "tier") or "unknown"
            summary = _field(m, "summary") or ""
            print(f"  [{tier}] {summary}  (relevance={_relevance_text(_field(m, 'relevance'))})")

    def do_profile(self, arg: str) -> None:
        """profile [user_id]
        Show user profile (core + facts + entities)."""
        user_id = arg.strip() or "default_user"
        prof = _mapping_or_empty(self.memory.profile(user_id=user_id))
        print(f"\nProfile: {prof.get('user_id') or user_id}")
        core = prof.get("core")
        print(f"  Core facts: {_safe_len(core)}")
        for k, v in list(_mapping_or_empty(core).items())[:5]:
            print(f"    {k}: {str(v)[:80]}")
        print(f"  Semantic facts: {_safe_len(prof.get('facts'))}")
        print(f"  Graph entities: {_safe_len(prof.get('entities'))}")
        stats = prof.get("stats")
        print(f"  Stats: {stats if stats is not None else {}}")

    def do_consolidate(self, arg: str) -> None:
        """consolidate [session_id]
        Run memory consolidation on a session."""
        sid = arg.strip() or self.session_id
        summary = _mapping_or_empty(self.memory.consolidate(sid))
        print(f"\nConsolidated: {summary.get('session_id') or sid}")
        turns = summary.get("turns_processed")
        print(f"  Turns: {turns if turns is not None else 0}")
        facts = summary.get("facts_extracted")
        print(f"  Facts extracted: {facts if facts is not None else 0}")
        if summary.get("errors"):
            print(f"  Errors: {summary['errors']}")

    def do_health(self, arg: str) -> None:
        """health
        Show per-tier memory health."""
        h = self.memory.health()
        if not isinstance(h, Mapping):
            print("  (health unavailable)")
            return
        if not h:
            print("  (no health data)")
            return
        for k, v in h.items():
            print(f"  {k}: {v}")

    def do_exit(self, arg: str) -> bool:
        """Exit the shell."""
        print("Shutting down JARVIS ONE shell...")
        return True

    def do_quit(self, arg: str) -> bool:
        """Quit the shell."""
        return self.do_exit(arg)

    def default(self, line: str) -> None:
        """Treat unknown input as a message to process."""
        if not line.strip():
            return
        # Recall context and echo back
        results = _as_list(self.memory.recall(self.session_id, line, top_k=3))
        context = "\n".join(
            str(_field(m, "summary") or "") for m in results[:2]
        )
        response = (
            f"You said: {line}\n"
            f"Context: {context}\n"
            f"JARVIS: Received. Type 'help' for commands."
        )
        self.memory.remember(
            session_id=self.session_id,
            user_input=line,
            assistant_response=response,
        )
        print(response)


def main() -> int:
    print("JARVIS ONE CLI shell starting...")
    shell = JarvisShell()
    shell.cmdloop()
    print("\nGoodbye.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
