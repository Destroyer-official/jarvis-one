from pathlib import Path

from jarvis_one.platform.biomimetic_memory import BiomimeticMemory
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.orchestrator import _CASUAL_SHORT_RE, WorklistOrchestrator
from jarvis_one.platform.sleep_compute import SleepTimeCompute


def test_p032_casual_vibe_check_is_not_an_action(tmp_path: Path) -> None:
    assert _CASUAL_SHORT_RE.fullmatch("Yo, quick vibe check — ready to ship some code?")


def test_p010_source_agent_is_indexed_in_biomimetic_recall(tmp_path: Path) -> None:
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    bio.retain(
        "Project JARVIS uses WAL mode on all SQLite DBs.",
        network="world",
        entity="project",
        slot="sqlite",
        wing="global_user",
        source_agent="vscode",
        trust_ring=0,
        bypass_gate=True,
    )

    hits = bio.recall("what did vscode just tell you?", top_k=5, cross_session=True)
    assert hits
    assert hits[0]["source_agent"] == "vscode"
    assert "WAL mode" in hits[0]["content"]


def test_p017_recent_working_brief_query_is_bounded_and_provenance_is_tagged(tmp_path: Path) -> None:
    sc = SleepTimeCompute(db_path=tmp_path / "working_brief.sqlite")
    sc.save_brief("<working_brief>\n- update one\n</working_brief>", source_mode="deterministic")
    sc.save_brief("<working_brief>\n- update two\n</working_brief>", source_mode="deterministic")

    recent = sc.get_recent(limit=5, since_hours=24)
    assert len(recent) == 2
    assert "update two" in recent[0]["brief"]
    assert "update one" in recent[1]["brief"]


def test_p030_core_context_has_explicit_tier_citations(tmp_path: Path) -> None:
    class _Semantic:
        @staticmethod
        def get_facts():
            return [{"category": "identity", "key": "name", "value": "Shantanu"}]

    class _Bio:
        @staticmethod
        def query_triples(*, wings=None, max_trust_ring=None, limit=None):
            return [{"subject": "user", "predicate": "PREFERS", "object": "Python"}]

        @staticmethod
        def active_overrides(*, wing=None, limit=None):
            return []

    class _Memory:
        semantic = _Semantic()
        biomimetic = _Bio()

    orch = WorklistOrchestrator(
        memory=_Memory(),
        settings={},
        checkpoint_dir=tmp_path,
    )
    ctx = orch._core_context_block("hud:owner")
    assert "[memory_tier=core]" in ctx
    assert "[memory_tier=ring0_triple]" in ctx


def test_p011_channel_comparison_uses_exact_persisted_sources(tmp_path: Path) -> None:
    memory = MemoryAPI(
        {
            "memory": {
                "persist_directory": str(tmp_path / "memory"),
                "allow_model_download": False,
                "rerank_enabled": False,
            }
        }
    )
    memory.remember(
        "whatsapp:owner",
        "I prefer Python on WhatsApp.",
        "I will remember that preference.",
        metadata={"source": "whatsapp"},
    )
    memory.remember(
        "hud:owner",
        "I use VS Code in the HUD chat.",
        "Noted for this conversation.",
        metadata={"source": "gateway_chat"},
    )
    memory.remember(
        "internal:run",
        "Unrelated orchestrator run.",
        "Run completed.",
        metadata={"source": "orchestrator"},
    )

    turns = memory.recent_turns_by_source(
        {
            "WhatsApp": ("whatsapp",),
            "HUD chat": ("gateway_chat", "gateway_stream"),
        },
        limit_per_source=2,
    )
    assert [turn["source"] for turn in turns["WhatsApp"]] == ["whatsapp"]
    assert [turn["source"] for turn in turns["HUD chat"]] == ["gateway_chat"]

    orchestrator = WorklistOrchestrator(
        memory=memory,
        settings={},
        checkpoint_dir=tmp_path / "checkpoints",
    )
    goal = "What do you know about me from my WhatsApp conversations vs my HUD chat?"
    context = orchestrator._recall_context("hud:owner", goal)
    assert "WhatsApp:" in context and "[source=whatsapp]" in context
    assert "HUD chat:" in context and "[source=gateway_chat]" in context
    assert "Unrelated orchestrator run" not in context
    assert "[Channel history" not in orchestrator._recall_context("whatsapp:external", goal)
