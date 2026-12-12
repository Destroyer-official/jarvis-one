"""
JARVIS ONE CLI shell — interactive terminal interface.

Shares the same kernel, memory, and integration as the web gateway.
"""

from __future__ import annotations

import asyncio
import cmd
import shutil
import sys
from typing import Optional

from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.settings import load_settings
from jarvis_one.platform.paths import ensure_runtime_dirs, LOG_DIR
from jarvis_one.core.final_integration import FinalSystemIntegration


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
        s = self.status
        print(f"Integrated : {'yes' if s.is_integrated else 'partial'}")
        print(f"Modules    : {s.integrated_modules}/{s.total_modules}")
        print(f"Failed     : {', '.join(s.failed_modules) or 'none'}")
        print(f"Import issues: {len(s.import_failures)}")
        h = self.memory.health()
        print(f"Memory tiers: working={h['working']}, episodic={h['episodic_sqlite']}, "
              f"semantic={h['semantic_sqlite']}, archival={h['archival_vector']}, graph={h['graph']}")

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
        results = self.memory.recall(self.session_id, arg.strip(), top_k=5)
        if not results:
            print("No memories found.")
            return
        print(f"\n{len(results)} memory/ies:")
        for m in results:
            print(f"  [{m.tier}] {m.summary}  (relevance={m.relevance:.2f})")

    def do_profile(self, arg: str) -> None:
        """profile [user_id]
        Show user profile (core + facts + entities)."""
        user_id = arg.strip() or "default_user"
        prof = self.memory.profile(user_id=user_id)
        print(f"\nProfile: {prof['user_id']}")
        print(f"  Core facts: {len(prof['core'])}")
        for k, v in list(prof["core"].items())[:5]:
            print(f"    {k}: {str(v)[:80]}")
        print(f"  Semantic facts: {len(prof['facts'])}")
        print(f"  Graph entities: {len(prof['entities'])}")
        print(f"  Stats: {prof['stats']}")

    def do_consolidate(self, arg: str) -> None:
        """consolidate [session_id]
        Run memory consolidation on a session."""
        sid = arg.strip() or self.session_id
        summary = self.memory.consolidate(sid)
        print(f"\nConsolidated: {summary['session_id']}")
        print(f"  Turns: {summary['turns_processed']}")
        print(f"  Facts extracted: {summary['facts_extracted']}")
        if summary["errors"]:
            print(f"  Errors: {summary['errors']}")

    def do_health(self, arg: str) -> None:
        """health
        Show per-tier memory health."""
        h = self.memory.health()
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
        results = self.memory.recall(self.session_id, line, top_k=3)
        context = "\n".join(m.summary for m in results[:2])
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
