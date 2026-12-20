"""
Failure-injection tests for MemoryAPI (honest-stats hardening).

These cover the branches the happy-path suite in test_memory_api.py does
not: per-tier exceptions inside ``remember()`` (primary episodic SQLite
failure must not be counted/reported as stored, best-effort tier failures
must be surfaced in ``last_remember_result["errors"]``), malformed
``fact:`` ids in ``forget()``, and the consolidate/profile error paths.

A module-scoped MemoryAPI is reused (construction loads local embedders);
function-scoped ``monkeypatch`` restores every stubbed tier afterwards,
stats are asserted by *delta*, and every test uses a unique session id,
so tests stay independent of order.
"""

from __future__ import annotations

import tempfile
import uuid

import pytest

from jarvis_one.memory.memory_decision_engine import ExtractedFact
from jarvis_one.platform.memory_api import MemoryAPI


# ── fixtures / stubs ────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def api() -> MemoryAPI:
    tmp = tempfile.mkdtemp(prefix="jarvis_mem_fail_test_")
    return MemoryAPI({"memory": {"persist_directory": tmp}})


def _session(tag: str) -> str:
    return f"{tag}-{uuid.uuid4().hex[:8]}"


class _OkEpisodicVec:
    def __init__(self) -> None:
        self.stored: list[str] = []

    def store_episode(self, episode_id, text, metadata, importance=0.5):
        self.stored.append(episode_id)
        return True


class _BoomEpisodicVec:
    def store_episode(self, **kwargs):
        raise RuntimeError("vec boom")


class _OkArchival:
    def store_conversation(self, user_msg, assistant_msg, metadata):
        return True


class _BoomArchival:
    def store_conversation(self, **kwargs):
        raise RuntimeError("archival boom")


class _BoomSemantic:
    def add_fact(self, **kwargs):
        raise RuntimeError("semantic boom")


class _FalseSemantic:
    """SemanticStore reports DB failures by returning False, not raising."""

    def add_fact(self, **kwargs):
        return False


class _RecordingSemantic:
    def __init__(self) -> None:
        self.delete_calls: list[tuple[str, str]] = []

    def delete_fact(self, category, key):
        self.delete_calls.append((category, key))
        return True

    def get_facts(self, category=None):
        return []


class _ExplodingItems(dict):
    def __setitem__(self, key, value):
        raise RuntimeError("working boom")


def _stats(api: MemoryAPI) -> dict:
    return dict(api.health()["stats"])


# ── remember(): success path ────────────────────────────────────────────────


def test_remember_success_counts_stored_and_no_errors(api, monkeypatch):
    vec, archival = _OkEpisodicVec(), _OkArchival()
    monkeypatch.setattr(api, "episodic_vec", vec)
    monkeypatch.setattr(api, "archival", archival)
    before = _stats(api)

    mid = api.remember(_session("ok"), "hello there", "hi back")

    # Backwards-compatible return shape: plain str (gateway/CLI/tests).
    assert isinstance(mid, str) and len(mid) > 0
    res = api.last_remember_result
    assert res["memory_id"] == mid
    assert res["stored"] is True
    assert res["primary_tier"] == "episodic"
    assert res["errors"] == {}
    assert {"working", "episodic", "episodic_vector", "archival"} <= set(
        res["tiers_succeeded"]
    )
    after = _stats(api)
    assert after["stored"] == before["stored"] + 1
    assert after["remember_failed"] == before["remember_failed"]


# ── remember(): primary episodic failure must be honest ────────────────────


def test_remember_primary_episodic_failure_not_counted_and_surfaced(api, monkeypatch, tmp_path):
    # Failure injection: point the episodic DB at a directory so
    # sqlite3.connect() raises "unable to open database file".
    monkeypatch.setattr(api, "episodic_vec", _OkEpisodicVec())
    monkeypatch.setattr(api, "archival", _OkArchival())
    monkeypatch.setattr(api, "episodic_db", tmp_path)
    before = _stats(api)

    mid = api.remember(_session("primaryfail"), "must not count", "ack")

    # Still returns the id string (BC) — but must NOT report success.
    assert isinstance(mid, str) and len(mid) > 0
    res = api.last_remember_result
    assert res["memory_id"] == mid
    assert res["stored"] is False
    assert "episodic" in res["errors"]
    assert "unable to open" in res["errors"]["episodic"]
    assert "episodic" not in res["tiers_succeeded"]
    after = _stats(api)
    assert after["stored"] == before["stored"]  # NOT incremented
    assert after["remember_failed"] == before["remember_failed"] + 1

    # health() mirrors the outcome as a snapshot copy.
    snap = api.health()["last_remember"]
    assert snap["stored"] is False
    assert snap["errors"]["episodic"] == res["errors"]["episodic"]
    snap["errors"]["episodic"] = "mutated"
    assert api.last_remember_result["errors"]["episodic"] != "mutated"


# ── remember(): best-effort tier failures surfaced, primary still counts ────


def test_remember_optional_tier_failures_recorded_but_primary_stored(api, monkeypatch):
    monkeypatch.setattr(api.working, "_items", _ExplodingItems())
    monkeypatch.setattr(api, "episodic_vec", _BoomEpisodicVec())
    monkeypatch.setattr(api, "archival", _BoomArchival())
    before = _stats(api)

    mid = api.remember(_session("optfail"), "primary only", "ack")

    assert isinstance(mid, str)
    res = api.last_remember_result
    assert res["stored"] is True  # primary episodic persisted
    assert set(res["errors"]) == {"working", "episodic_vector", "archival"}
    assert "working boom" in res["errors"]["working"]
    assert "vec boom" in res["errors"]["episodic_vector"]
    assert "archival boom" in res["errors"]["archival"]
    assert res["tiers_succeeded"] == ["episodic"]
    after = _stats(api)
    assert after["stored"] == before["stored"] + 1
    assert after["remember_failed"] == before["remember_failed"]


# ── remember(): semantic fact failures ──────────────────────────────────────


def test_remember_semantic_raising_fact_recorded_not_fatal(api, monkeypatch):
    monkeypatch.setattr(api, "semantic", _BoomSemantic())
    monkeypatch.setattr(api, "episodic_vec", _OkEpisodicVec())
    monkeypatch.setattr(api, "archival", _OkArchival())
    before = _stats(api)

    api.remember(
        _session("semfail"),
        "u",
        "a",
        facts=[{"key": "k1", "value": "v1", "category": "general"}],
    )

    res = api.last_remember_result
    assert res["stored"] is True
    assert "semantic boom" in res["errors"]["semantic"]
    assert res["facts_stored"] == 0
    assert res["facts_failed"] == 1
    assert _stats(api)["stored"] == before["stored"] + 1


def test_remember_semantic_false_and_malformed_facts_counted(api, monkeypatch):
    monkeypatch.setattr(api, "semantic", _FalseSemantic())
    monkeypatch.setattr(api, "episodic_vec", _OkEpisodicVec())
    monkeypatch.setattr(api, "archival", _OkArchival())

    api.remember(
        _session("semfalse"),
        "u",
        "a",
        facts=[
            {"key": "k_false", "value": "v"},  # add_fact -> False
            {"key": "only_key"},               # malformed: no value
            "not-a-dict",                      # malformed type
            {"nope": 1},                       # malformed: no key/value
        ],
    )

    res = api.last_remember_result
    assert res["stored"] is True
    assert res["facts_stored"] == 0
    assert res["facts_failed"] == 4
    assert "rejected" in res["errors"]["semantic"]  # False-return surfaced
    assert "malformed fact" in res["errors"]["semantic"]


def test_remember_semantic_partial_success(api, monkeypatch):
    class _HalfSemantic:
        def add_fact(self, category, key, value, confidence=1.0):
            if key == "bad":
                raise RuntimeError("half boom")
            return True

    monkeypatch.setattr(api, "semantic", _HalfSemantic())
    monkeypatch.setattr(api, "episodic_vec", _OkEpisodicVec())
    monkeypatch.setattr(api, "archival", _OkArchival())

    api.remember(
        _session("semhalf"),
        "u",
        "a",
        facts=[
            {"key": "good", "value": "v"},
            {"key": "bad", "value": "v"},
        ],
    )

    res = api.last_remember_result
    assert res["facts_stored"] == 1
    assert res["facts_failed"] == 1
    assert "half boom" in res["errors"]["semantic"]
    # Tier only listed as succeeded when every fact persisted.
    assert "semantic" not in res["tiers_succeeded"]


# ── forget(): fact: parsing hardening ───────────────────────────────────────


@pytest.mark.parametrize(
    "memory_id,expected",
    [
        ("fact:preference:fav_color", ("preference", "fav_color")),
        ("fact:prefs:a:b:c", ("prefs", "a:b:c")),  # colon in key preserved
        ("fact:cat:key:with:colons", ("cat", "key:with:colons")),
        ("fact:", None),
        ("fact:onlycat", None),
        ("fact::key", None),
        ("fact:cat:", None),
        ("fact: :key", None),
        ("fact:cat:   ", None),
        ("fact", None),
        ("facts:cat:key", None),
        ("factcat:key", None),
        ("", None),
        ("0" * 32, None),  # ordinary episodic id
        (None, None),
        (123, None),
    ],
)
def test_parse_fact_id(memory_id, expected):
    assert MemoryAPI._parse_fact_id(memory_id) == expected


@pytest.mark.parametrize(
    "bad_id",
    ["fact:", "fact:onlycat", "fact::key", "fact:cat:", "fact:  :key", "fact:cat:  "],
)
def test_forget_malformed_fact_ids_never_delete_and_return_false(api, monkeypatch, bad_id):
    recording = _RecordingSemantic()
    monkeypatch.setattr(api, "semantic", recording)
    monkeypatch.setattr(api, "episodic_vec", None)  # isolate semantic tier
    before = _stats(api)

    assert api.forget(_session("forgetbad"), bad_id) is False
    assert recording.delete_calls == []  # delete_fact never called
    assert _stats(api)["forgotten"] == before["forgotten"]


@pytest.mark.parametrize("bad_id", [None, 123, "", "   ", b"fact:a:b"])
def test_forget_non_string_and_blank_ids_rejected(api, monkeypatch, bad_id):
    recording = _RecordingSemantic()
    monkeypatch.setattr(api, "semantic", recording)
    monkeypatch.setattr(api, "episodic_vec", None)

    assert api.forget(_session("forgettype"), bad_id) is False
    assert recording.delete_calls == []


def test_forget_valid_fact_id_and_colon_key(api, monkeypatch):
    recording = _RecordingSemantic()
    monkeypatch.setattr(api, "semantic", recording)
    monkeypatch.setattr(api, "episodic_vec", None)

    assert api.forget(_session("forgetok"), "fact:prefs:a:b:c") is True
    assert recording.delete_calls == [("prefs", "a:b:c")]


def test_forget_real_fact_roundtrip_with_colon_in_key(api, monkeypatch):
    monkeypatch.setattr(api, "episodic_vec", None)
    # Real SemanticStore from fixture construction.
    assert api.semantic.add_fact("failtest_colon", "a:b", "colon-value") is True
    try:
        assert api.forget(_session("forgetreal"), "fact:failtest_colon:a:b") is True
        remaining = api.semantic.get_facts("failtest_colon")
        assert all(f["key"] != "a:b" for f in remaining)
    finally:
        api.semantic.delete_fact("failtest_colon", "a:b")


# ── consolidate(): error paths ──────────────────────────────────────────────


def test_consolidate_episodic_read_failure(api, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "episodic_db", tmp_path)  # sqlite connect fails
    before = _stats(api)

    summary = api.consolidate(_session("consolfail"))

    assert summary["turns_processed"] == 0
    assert summary["facts_extracted"] == 0
    assert any("episodic read" in e for e in summary["errors"])
    assert _stats(api)["consolidated"] == before["consolidated"]


def test_consolidate_fact_persist_and_archival_failures(api, monkeypatch):
    session = _session("consolpersist")
    api.remember(session, "some turn worth consolidating", "ack")

    class _OneFactEngine:
        def extract_facts(self, text):
            return [ExtractedFact(key="k_bad", value="v", category="general")]

    class _BoomArchivalAdd:
        def add_memory(self, **kwargs):
            raise RuntimeError("archival boom")

    monkeypatch.setattr(api, "decision_engine", _OneFactEngine())
    monkeypatch.setattr(api, "semantic", _BoomSemantic())
    monkeypatch.setattr(api, "archival", _BoomArchivalAdd())

    summary = api.consolidate(session)

    assert summary["turns_processed"] >= 1
    assert summary["facts_extracted"] == 0
    assert any("fact persist k_bad: semantic boom" in e for e in summary["errors"])
    assert any("archival: archival boom" in e for e in summary["errors"])


def test_consolidate_semantic_false_return_not_counted(api, monkeypatch):
    session = _session("consolfalse")
    api.remember(session, "another consolidation turn", "ack")

    class _OneFactEngine:
        def extract_facts(self, text):
            return [ExtractedFact(key="k_false", value="v", category="general")]

    monkeypatch.setattr(api, "decision_engine", _OneFactEngine())
    monkeypatch.setattr(api, "semantic", _FalseSemantic())
    monkeypatch.setattr(api, "archival", None)

    summary = api.consolidate(session)

    assert summary["facts_extracted"] == 0
    assert any("fact persist k_false" in e for e in summary["errors"])
    assert any("rejected" in e for e in summary["errors"])


def test_consolidate_extraction_failure_falls_back_and_surfaces(api, monkeypatch):
    session = _session("consolheuristic")
    api.remember(session, "my name is Adaeze", "Hello Adaeze!")

    class _BoomEngine:
        def extract_facts(self, text):
            raise RuntimeError("engine boom")

    monkeypatch.setattr(api, "decision_engine", _BoomEngine())
    monkeypatch.setattr(api, "archival", None)
    try:
        summary = api.consolidate(session)
        assert summary["facts_extracted"] >= 1  # heuristic fallback ran
        assert any(
            "fact extraction fallback: engine boom" in e for e in summary["errors"]
        )
        facts = api.semantic.get_facts("personal")
        assert any(
            f["key"] == "user_name" and f["value"] == "Adaeze" for f in facts
        )
    finally:
        api.semantic.delete_fact("personal", "user_name")


# ── profile(): error paths ──────────────────────────────────────────────────


def test_profile_tier_failures_sentinels_and_errors(api, monkeypatch):
    class _BadCore:
        @property
        def core_memory(self):
            raise RuntimeError("core boom")

    class _BoomSemanticGet:
        def get_facts(self, category=None):
            raise RuntimeError("semantic boom")

    class _BoomGraph:
        def query(self, *args, **kwargs):
            raise RuntimeError("graph boom")

    monkeypatch.setattr(api, "core", _BadCore())
    monkeypatch.setattr(api, "semantic", _BoomSemanticGet())
    monkeypatch.setattr(api, "graph", _BoomGraph())

    prof = api.profile("someone")

    assert prof["user_id"] == "someone"
    # Legacy sentinel shapes preserved for existing consumers.
    assert prof["core"] == {"_error": "core boom"}
    assert prof["facts"] == [{"_error": "semantic boom"}]
    assert prof["entities"] == [{"_error": "graph boom"}]
    # New structured errors surface alongside them; nothing raised.
    assert prof["errors"] == {
        "core": "core boom",
        "semantic": "semantic boom",
        "graph": "graph boom",
    }
    assert "stats" in prof


def test_profile_graph_unavailable_is_empty_not_attribute_error(api, monkeypatch):
    monkeypatch.setattr(api, "graph", None)

    prof = api.profile("someone2")

    assert prof["entities"] == []
    assert prof["errors"]["graph"] == "graph tier unavailable"
    assert "core" in prof["errors"] or prof["core"] is not None  # other tiers ran
    assert isinstance(prof["facts"], list)


def test_profile_success_has_empty_errors(api, monkeypatch):
    class _EmptyGraph:
        def query(self, *args, **kwargs):
            return []

    monkeypatch.setattr(api, "graph", _EmptyGraph())

    prof = api.profile("someone3")

    assert prof["errors"] == {}
    assert prof["entities"] == []
    assert "_error" not in prof["core"]


def test_transient_reading_keeps_chat_without_vector_work(api, monkeypatch):
    monkeypatch.setattr(api, "episodic_vec", _BoomEpisodicVec())
    monkeypatch.setattr(api, "archival", _BoomArchival())
    sid = _session("transient")
    api.remember(sid, "Internet speed", "Download: 12 Mbps",
                 metadata={"source": "orchestrator", "skip_vector_index": True})
    assert api.last_remember_result["errors"] == {}
    assert set(api.last_remember_result["tiers_succeeded"]) == {"working", "episodic"}
    assert api.recent_turns(sid)[-1]["assistant_response"] == "Download: 12 Mbps"
    assert not api.recent_turns(sid + "-other")
