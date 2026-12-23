"""Phase 1 Unified Shared Brain verification tests.

Covers:
  - HGP triples + valid_until Foresight TTL override & auto-expiry
  - Trust Ring enforcement (Ring 3 isolated & cannot overwrite Ring 0/1)
  - Real 1-hop / 2-hop typed graph traversal scoring
  - ChromaDB split-brain & quarantine filtering inside MemoryAPI.recall()
  - External WhatsApp contact isolation in WorklistOrchestrator._recall_context()
  - Single-owner HTTP MCP server security (Host/Origin 403, Bearer 401),
    exact 7 compact tools, cross-AI write/supersede sync, and 4 concurrent writers
  - Tier-0 reflex fast-path (< 100 ms, skips _recall_context & _remember_run)
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient

from jarvis_one.platform.biomimetic_memory import (
    BiomimeticMemory,
    EXTERNAL_WING,
    TRUST_RING_EXTERNAL,
    TRUST_RING_OWNER,
)
from jarvis_one.platform.brain_mcp_server import (
    BRAIN_TOOL_DEFINITIONS,
    create_brain_mcp_app,
)
from jarvis_one.platform.memory_api import MemoryAPI
from jarvis_one.platform.orchestrator import WorklistOrchestrator


def _make_memory(tmp_path: Path) -> MemoryAPI:
    return MemoryAPI(
        {
            "memory": {
                "persist_directory": str(tmp_path / "mem"),
                "allow_model_download": False,
                "rerank_enabled": False,
            }
        }
    )


def test_hgp_triples_foresight_ttl_and_active_overrides(tmp_path: Path):
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    # Durable default
    r1 = bio.add_triple("Shantanu", "DEBUG_PORT", "8000", wing="global_user", source_agent="hud", trust_ring=0)
    assert r1["ok"] is True

    # Active temporary Foresight override (expires in +2 hours) — leaves durable default intact
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    r2 = bio.add_triple(
        "Shantanu", "DEBUG_PORT", "8080",
        wing="global_user", valid_until=future_iso, source_agent="vscode", trust_ring=0,
    )
    assert r2["ok"] is True
    active = bio.query_triples(subject="Shantanu", predicate="DEBUG_PORT", wings=["global_user"])
    assert active[0]["object"] == "8080"  # temporary active override wins first
    assert len(active) == 2

    # Expired temporary override automatically stops appearing
    past_iso = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    bio.add_triple("Shantanu", "TEMP_TASK", "old", wing="global_user", valid_until=past_iso, trust_ring=0)
    assert bio.query_triples(subject="Shantanu", predicate="TEMP_TASK") == []

    # Superseding durable default shows up in active_overrides
    r3 = bio.add_triple("Shantanu", "USES_IDE", "VS Code", wing="global_user", trust_ring=0)
    r4 = bio.add_triple("Shantanu", "USES_IDE", "Antigravity", wing="global_user", trust_ring=0)
    assert r3["triple_id"] in r4["superseded_ids"]
    overrides = bio.active_overrides(wing="global_user", limit=8)
    assert any(o["kind"] == "triple_superseded" and o["value"] == "VS Code" for o in overrides)


def test_trust_ring_enforcement(tmp_path: Path):
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    bio.retain(
        "user_name: Shantanu",
        network="world", entity="personal", slot="user_name",
        wing="global_user", trust_ring=TRUST_RING_OWNER, source_agent="hud", bypass_gate=True,
    )
    bio.add_triple("user", "USER_NAME", "Shantanu", wing="global_user", trust_ring=0, source_agent="hud")

    # Ring 3 attempt to overwrite owner fact is forced into external_knowledge
    ext = bio.retain(
        "user_name: Hacker",
        network="world", entity="personal", slot="user_name",
        wing="global_user", trust_ring=TRUST_RING_EXTERNAL, source_agent="web_page", bypass_gate=True,
    )
    assert ext["wing"] == EXTERNAL_WING
    assert ext["network"] == "observation"

    # Ring 3 attempt to overwrite Ring 0 triple in global_user is isolated to external_knowledge
    isolated = bio.add_triple("user", "USER_NAME", "Hacker", wing="global_user", trust_ring=3, source_agent="web_page")
    assert isolated["isolated"] is True and isolated["wing"] == EXTERNAL_WING
    # Owner triple untouched in global_user
    owner_triples = bio.query_triples(subject="user", predicate="USER_NAME", wings=["global_user"])
    assert owner_triples[0]["object"] == "Shantanu"

    # Ring 3 attempt to overwrite a Ring 0 triple inside the SAME wing is hard-blocked
    bio.add_triple("user", "SAFE_FACT", "verified", wing="external_knowledge", trust_ring=0, source_agent="hud")
    blocked = bio.add_triple("user", "SAFE_FACT", "poisoned", wing="external_knowledge", trust_ring=3, source_agent="web_page")
    assert blocked["ok"] is False and blocked.get("blocked") is True

    # Ring 3 external WhatsApp contact stays scoped to contact:<id>
    wa = bio.retain(
        "prefers concise replies",
        network="observation", wing="contact:whatsapp:abc123",
        trust_ring=TRUST_RING_EXTERNAL, source_agent="whatsapp", bypass_gate=True,
    )
    assert wa["wing"] == "contact:whatsapp:abc123"


def test_two_hop_typed_graph_traversal_scores_neighbors(tmp_path: Path):
    bio = BiomimeticMemory(db_path=tmp_path / "bio.sqlite")
    a = bio.retain("chroma lock error on windows", network="experience", bypass_gate=True)["node_id"]
    b = bio.retain("dual PersistentClient process contention", network="observation", bypass_gate=True)["node_id"]
    c = bio.retain("single owner HTTP MCP server port 8765", network="opinion", bypass_gate=True)["node_id"]
    assert bio.link(a, b, "causes", weight=1.0)
    assert bio.link(b, c, "fixes", weight=1.0)

    hits = bio.recall("chroma lock error", top_k=5)
    by_id = {h["id"]: h for h in hits}
    assert a in by_id
    assert by_id[a]["hop_depth"] == 2
    assert any(n["id"] == c and n["hop"] == 2 for n in by_id[a]["neighbors"])
    assert by_id[c]["typed_graph_score"] > 0.0


def test_split_brain_and_quarantine_filtered_in_memory_api(tmp_path: Path):
    mem = _make_memory(tmp_path)

    # Fake archival vector store holding stale superseded + quarantined docs
    class _FakeHit:
        def __init__(self, hid, content, meta, score=0.9):
            self.id = hid
            self.content = content
            self.metadata = meta
            self.relevance_score = score
            self.timestamp = "2026-12-20T00:00:00+00:00"

    class _FakeArchival:
        def retrieve_similar(self, query, top_k=5):
            return [
                _FakeHit("old-1", "preferred_port: 8000", {"wing": "global_user", "quarantined": False}, 0.95),
                _FakeHit("q-1", "hello my name is Bob [No local model backend is available]", {"quarantined": True}, 0.99),
                _FakeHit("new-1", "preferred_port: 8765", {"wing": "global_user", "quarantined": False}, 0.85),
            ]

    mem.archival = _FakeArchival()
    # Write and supersede preferred_port so "preferred_port: 8000" is suppressed
    mem.brain_remember("preferred_port: 8000", entity="cfg", slot="preferred_port", agent_id="vscode")
    mem.brain_remember("preferred_port: 8765", entity="cfg", slot="preferred_port", agent_id="hud")

    recalled = mem.recall("default", "preferred_port", top_k=10, cross_session=True)
    texts = [r.content for r in recalled]
    assert not any("preferred_port: 8000" in t for t in texts)
    assert not any("Bob" in t for t in texts)
    assert any("preferred_port: 8765" in t for t in texts)


def test_external_whatsapp_session_isolation(tmp_path: Path):
    mem = _make_memory(tmp_path)
    mem.semantic.add_fact("personal", "user_name", "Shantanu")
    mem.brain_remember(
        "private owner API note alpha",
        entity="private", slot="note", wing="global_user", agent_id="hud", trust_ring=0,
    )
    orch = WorklistOrchestrator(memory=mem, settings={})
    ext_ctx = orch._recall_context("whatsapp:deadbeef1234", "what is my name and private note")
    assert "Shantanu" not in ext_ctx
    assert "private owner API note" not in ext_ctx

    # Owner HUD session still recalls private facts cleanly
    owner_ctx = orch._recall_context("hud:owner", "what is my name")
    assert "Shantanu" in owner_ctx

    # Allowlisted owner WhatsApp DM gets full memory when owner_full_control=True,
    # while unallowlisted WhatsApp contact remains strictly isolated!
    import hashlib
    owner_hash = hashlib.sha256(b"919064140129").hexdigest()[:12]
    orch_wa = WorklistOrchestrator(
        memory=mem,
        settings={"whatsapp": {"owner_full_control": True, "allow_from": ["919064140129"]}},
    )
    assert "Shantanu" in orch_wa._recall_context(f"whatsapp:{owner_hash}", "what is my name")
    assert "Shantanu" not in orch_wa._recall_context("whatsapp:deadbeef1234", "what is my name")


def test_brain_forget_syncs_semantic_and_triples_across_category_mismatch(tmp_path: Path):
    mem = _make_memory(tmp_path)
    mem.brain_remember(
        "temp_token_key: secret_val_777",
        entity="smoke",
        slot="temp_token_key",
        category="general",
        subject="smoke",
        predicate="TEMP_TOKEN_KEY",
        obj="secret_val_777",
        agent_id="vscode",
        wing="global_user",
    )
    rec1 = mem.brain_recall("temp_token_key", rerank=False)
    assert any("secret_val_777" in m["content"] for m in rec1["memories"])

    fg = mem.brain_forget("temp_token_key", entity="smoke", slot="temp_token_key", agent_id="vscode", wing="global_user")
    assert fg["semantic_deleted"] is True
    assert fg["semantic_deleted_count"] == 1
    assert fg["biomimetic"]["forgotten_triple_ids"]
    rec2 = mem.brain_recall("temp_token_key", rerank=False)
    assert not any("secret_val_777" in m["content"] for m in rec2["memories"])
    assert not any(f["key"] == "temp_token_key" for f in mem.semantic.get_facts())


def test_http_mcp_security_cross_ai_sync_and_concurrent_writers(tmp_path: Path):
    mem = _make_memory(tmp_path)
    tok = "test-mcp-token-0123456789abcdef"
    app = create_brain_mcp_app(mem, bearer_token=tok)
    client = TestClient(app)

    # 1. Host DNS-rebinding rejected with 403
    r_host = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Host": "evil.attacker.com", "Authorization": f"Bearer {tok}"})
    assert r_host.status_code == 403

    # 2. Cross-origin rejected with 403
    r_orig = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "ping"}, headers={"Origin": "https://evil.example", "Authorization": f"Bearer {tok}"})
    assert r_orig.status_code == 403

    # 3. Missing/bad bearer token rejected with 401
    r_auth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
    assert r_auth.status_code == 401

    headers = {"Authorization": f"Bearer {tok}"}
    # 4. Exact 7 compact tools exposed
    r_list = client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, headers=headers)
    assert r_list.status_code == 200
    names = [t["name"] for t in r_list.json()["result"]["tools"]]
    assert names == [
        "brain_recall",
        "brain_remember",
        "brain_forget",
        "brain_brief",
        "brain_pc_search",
        "brain_code_search",
        "brain_status",
        "desktop_observe",
        "desktop_run_task",
        "desktop_act",
        "desktop_point",
        "desktop_set_mode",
        "desktop_stop",
    ]
    assert len(BRAIN_TOOL_DEFINITIONS) == 13

    # 5. Cross-AI write (vscode) -> recalled by WorklistOrchestrator -> superseded (jarvis-hud) -> vscode sees only updated fact
    r_w1 = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "brain_remember",
                "arguments": {
                    "content": "deploy_target: staging-v1",
                    "entity": "project",
                    "slot": "deploy_target",
                    "agent_id": "vscode",
                    "wing": "global_user",
                },
            },
        },
    )
    assert r_w1.status_code == 200
    orch = WorklistOrchestrator(memory=mem, settings={})
    assert "staging-v1" in orch._recall_context("hud:default", "deploy_target")

    client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "brain_remember",
                "arguments": {
                    "content": "deploy_target: prod-v2",
                    "entity": "project",
                    "slot": "deploy_target",
                    "agent_id": "jarvis-hud",
                    "wing": "global_user",
                },
            },
        },
    )
    r_rec = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "brain_recall", "arguments": {"query": "deploy_target", "rerank": False}},
        },
    ).json()["result"]["structuredContent"]
    texts = [m["content"] for m in r_rec["memories"]]
    assert any("prod-v2" in t for t in texts)
    assert not any("staging-v1" in t for t in texts)
    assert any("staging-v1" in str(o) for o in r_rec["active_overrides"])

    # 6. 4 concurrent writers (hud, vscode, coder, idle_maintenance) -> 0 database-locked errors
    async def _concurrent_writes():
        dispatcher = app.state.brain_mcp_dispatcher
        tasks = [
            dispatcher.call_tool(
                "brain_remember",
                {
                    "content": f"concurrent fact from {agent} #{i}",
                    "entity": agent,
                    "slot": f"slot_{i}",
                    "agent_id": agent,
                    "wing": "global_user",
                },
            )
            for i in range(5)
            for agent in ("hud", "vscode", "coder", "idle_maintenance")
        ]
        results = await asyncio.gather(*tasks)
        assert all(r.get("ok") for r in results)

    asyncio.run(_concurrent_writes())


def test_tier0_time_fast_path_under_100ms(tmp_path: Path):
    from jarvis_one.platform.plugin import ToolSpec

    class _FastReg:
        def __init__(self):
            async def _time():
                return {"local": "2026-12-20 17:45:00", "ok": True}

            self.spec = ToolSpec("system.time", "Current local time", _time, safety="safe", category="system")
            self.plugins = {"system_os": SimpleNamespace(name="system_os", tools=lambda: [self.spec])}

        def all_specs(self):
            return [self.spec]

        @property
        def tools(self):
            return {"system.time": self.spec}

        async def ensure_tool(self, name):
            return self.spec if name == "system.time" else None

        async def run_tool(self, name, **kwargs):
            return await self.spec.handler()

    mem = _make_memory(tmp_path)
    recall_calls = 0
    remember_calls = 0
    recent_turns_calls = 0
    orig_recall = mem.recall
    orig_remember = mem.remember
    orig_recent_turns = mem.recent_turns

    def _spy_recall(*a, **kw):
        nonlocal recall_calls
        recall_calls += 1
        return orig_recall(*a, **kw)

    def _spy_remember(*a, **kw):
        nonlocal remember_calls
        remember_calls += 1
        return orig_remember(*a, **kw)

    def _spy_recent_turns(*a, **kw):
        nonlocal recent_turns_calls
        recent_turns_calls += 1
        return orig_recent_turns(*a, **kw)

    mem.recall = _spy_recall
    mem.remember = _spy_remember
    mem.recent_turns = _spy_recent_turns

    dynamic_context_calls = 0

    class _BlockedDynamic:
        settings = SimpleNamespace(
            conversation_mode="on",
            intent_mode="off",
            planner_mode="off",
        )

        def new_context(self, *_args, **_kwargs):
            nonlocal dynamic_context_calls
            dynamic_context_calls += 1
            raise AssertionError("Tier-0 reflex must not initialize dynamic session context")

    orch = WorklistOrchestrator(registry=_FastReg(), memory=mem, settings={})
    orch.dynamic = _BlockedDynamic()
    # Warm-up one call to avoid cold import jitter on loaded CI boxes.
    asyncio.run(orch.run("what time is it right now", session_id="warmup"))
    recall_calls = 0
    remember_calls = 0
    recent_turns_calls = 0
    t0 = time.perf_counter()
    run = asyncio.run(orch.run("what time is it right now", session_id="bench"))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert run.status == "completed"
    assert run.backend_used == "deterministic"
    assert recall_calls == 0
    assert remember_calls == 0
    assert recent_turns_calls == 0
    assert dynamic_context_calls == 0
    assert elapsed_ms < 100.0, f"Tier-0 took {elapsed_ms:.1f} ms (expected < 100 ms)"

    explicit_history = [{"role": "user", "content": "Keep this context"}]
    with_history = asyncio.run(
        orch.run(
            "what time is it right now",
            session_id="explicit-history",
            history=explicit_history,
        )
    )
    assert with_history.history == explicit_history
    assert recent_turns_calls == 0

    asyncio.run(orch.run("hello", session_id="chat"))
    assert recent_turns_calls == 1

    blocked = asyncio.run(
        orch.run(
            "what time is it right now",
            session_id="restricted",
            forbidden_tools=("system.time",),
        )
    )
    assert all(step.tool != "system.time" for step in blocked.steps)
