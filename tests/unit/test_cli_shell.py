"""Unit tests for the interactive shell formatters (`cli/shell.py`).

The shell is constructed via ``object.__new__`` with a stubbed memory API
and a stubbed integration status, so no kernel/settings/filesystem boot is
required. Every ``do_*`` formatter is fed happy-path, missing-key,
``None``-valued, and drifted (``available: False`` / dict-shaped) payloads:
the REPL must never crash on shape drift, only degrade gracefully.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jarvis_one.cli.shell import JarvisShell


class StubMemory:
    """Configurable stand-in for MemoryAPI; records calls."""

    def __init__(
        self,
        *,
        health_payload=None,
        profile_payload=None,
        consolidate_payload=None,
        recall_results=None,
        remembered_id="mem-1",
    ):
        self.health_payload = health_payload
        self.profile_payload = profile_payload
        self.consolidate_payload = consolidate_payload
        self.recall_results = recall_results
        self.remembered_id = remembered_id
        self.calls: list[tuple[str, dict]] = []

    def health(self):
        self.calls.append(("health", {}))
        return self.health_payload

    def profile(self, user_id="default_user"):
        self.calls.append(("profile", {"user_id": user_id}))
        return self.profile_payload

    def consolidate(self, session_id):
        self.calls.append(("consolidate", {"session_id": session_id}))
        return self.consolidate_payload

    def recall(self, session_id, query, top_k=5):
        self.calls.append(
            ("recall", {"session_id": session_id, "query": query, "top_k": top_k})
        )
        return self.recall_results

    def remember(self, **kwargs):
        self.calls.append(("remember", kwargs))
        return self.remembered_id


def make_shell(memory: StubMemory, status=None) -> JarvisShell:
    """Build a JarvisShell without running its kernel-booting __init__."""
    shell = object.__new__(JarvisShell)
    shell.memory = memory
    shell.session_id = "cli_session"
    shell.status = status
    return shell


def full_status(**overrides):
    payload = {
        "is_integrated": True,
        "integrated_modules": 2,
        "total_modules": 3,
        "failed_modules": ["mod_a"],
        "import_failures": {"jarvis_one.x": "archived: missing"},
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


FULL_HEALTH = {
    "working": "ok",
    "episodic_sqlite": True,
    "semantic_sqlite": True,
    "archival_vector": False,
    "graph": True,
}

UNAVAILABLE_HEALTH = {
    "working": "ok",
    "episodic_sqlite": {"available": False, "reason": "missing db"},
    "semantic_sqlite": {"available": False, "reason": "no store"},
    "archival_vector": {"available": False},
    "graph": {"available": False, "reason": "disabled"},
}


# ── do_status ──────────────────────────────────────────────────────────────


def test_do_status_happy_path(capsys):
    shell = make_shell(StubMemory(health_payload=FULL_HEALTH), status=full_status())
    shell.do_status("")
    out = capsys.readouterr().out
    assert "Integrated : yes" in out
    assert "Modules    : 2/3" in out
    assert "Failed     : mod_a" in out
    assert "Import issues: 1" in out
    assert "working=ok" in out
    assert "episodic=True" in out
    assert "archival=False" in out


def test_do_status_none_fields_and_empty_health(capsys):
    # Regression: failed_modules=None used to crash with a TypeError from
    # ', '.join(...), and a health dict missing tier keys raised KeyError.
    shell = make_shell(
        StubMemory(health_payload={}),
        status=full_status(
            is_integrated=False,
            integrated_modules=None,
            total_modules=None,
            failed_modules=None,
            import_failures=None,
        ),
    )
    shell.do_status("")
    out = capsys.readouterr().out
    assert "Integrated : partial" in out
    assert "Modules    : 0/0" in out
    assert "Failed     : none" in out
    assert "Import issues: 0" in out
    assert "working=unknown" in out
    assert "graph=unknown" in out


@pytest.mark.parametrize(
    "status,health_payload",
    [
        (None, FULL_HEALTH),
        ({}, FULL_HEALTH),
        (full_status(), None),
        (None, None),
        ({}, {}),
    ],
    ids=["status-none", "status-empty-dict", "health-none", "both-none", "both-empty"],
)
def test_do_status_shape_drift_never_crashes(capsys, status, health_payload):
    shell = make_shell(StubMemory(health_payload=health_payload), status=status)
    shell.do_status("")
    out = capsys.readouterr().out
    assert "Integrated :" in out
    assert "Memory tiers:" in out


def test_do_status_unavailable_tiers_do_not_crash(capsys):
    shell = make_shell(
        StubMemory(health_payload=UNAVAILABLE_HEALTH), status=full_status()
    )
    shell.do_status("")
    out = capsys.readouterr().out
    assert "missing db" in out
    assert "available" in out


def test_do_status_string_failed_module(capsys):
    shell = make_shell(
        StubMemory(health_payload=FULL_HEALTH),
        status=full_status(failed_modules="solo_mod"),
    )
    shell.do_status("")
    assert "Failed     : solo_mod" in capsys.readouterr().out


# ── do_health ──────────────────────────────────────────────────────────────


def test_do_health_happy_path(capsys):
    shell = make_shell(StubMemory(health_payload=FULL_HEALTH))
    shell.do_health("")
    out = capsys.readouterr().out
    assert "working: ok" in out
    assert "episodic_sqlite: True" in out
    assert "archival_vector: False" in out


def test_do_health_unavailable_values_printed(capsys):
    shell = make_shell(StubMemory(health_payload=UNAVAILABLE_HEALTH))
    shell.do_health("")
    out = capsys.readouterr().out
    assert "False" in out
    assert "missing db" in out


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({}, "(no health data)"),
        (None, "(health unavailable)"),
        (["working"], "(health unavailable)"),
        ("ok", "(health unavailable)"),
    ],
    ids=["empty", "none", "list", "str"],
)
def test_do_health_drifted_payloads(capsys, payload, expected):
    shell = make_shell(StubMemory(health_payload=payload))
    shell.do_health("")
    assert expected in capsys.readouterr().out


# ── do_profile ─────────────────────────────────────────────────────────────


def test_do_profile_happy_path(capsys):
    memory = StubMemory(
        profile_payload={
            "user_id": "alice",
            "core": {"name": "Alice", "city": "Paris"},
            "facts": [{"key": "pref"}],
            "entities": [{"name": "e1"}, {"name": "e2"}],
            "stats": {"stored": 3},
        }
    )
    shell = make_shell(memory)
    shell.do_profile("alice")
    out = capsys.readouterr().out
    assert "Profile: alice" in out
    assert "Core facts: 2" in out
    assert "name: Alice" in out
    assert "Semantic facts: 1" in out
    assert "Graph entities: 2" in out
    assert "Stats: {'stored': 3}" in out
    assert memory.calls == [("profile", {"user_id": "alice"})]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        None,
        {"user_id": None, "core": None, "facts": None, "entities": None, "stats": None},
        {"core": ["a", "b"]},  # core drifted from mapping to list
        {"facts": {"available": False}, "stats": {"available": False}},
    ],
    ids=["empty", "none", "none-fields", "core-list", "available-false"],
)
def test_do_profile_drifted_payloads_never_crash(capsys, payload):
    shell = make_shell(StubMemory(profile_payload=payload))
    shell.do_profile("")
    out = capsys.readouterr().out
    # Falls back to the requested (default) user id when the payload omits it.
    assert "Profile: default_user" in out
    assert "Core facts:" in out
    assert "Semantic facts:" in out
    assert "Graph entities:" in out
    assert "Stats:" in out


def test_do_profile_passes_requested_user_and_falls_back_to_it(capsys):
    memory = StubMemory(profile_payload={"core": {}})
    shell = make_shell(memory)
    shell.do_profile("bob")
    assert "Profile: bob" in capsys.readouterr().out
    assert memory.calls == [("profile", {"user_id": "bob"})]


# ── do_consolidate ─────────────────────────────────────────────────────────


def test_do_consolidate_happy_path_with_errors(capsys):
    memory = StubMemory(
        consolidate_payload={
            "session_id": "s1",
            "turns_processed": 4,
            "facts_extracted": 2,
            "errors": ["episodic read: boom"],
        }
    )
    shell = make_shell(memory)
    shell.do_consolidate("s1")
    out = capsys.readouterr().out
    assert "Consolidated: s1" in out
    assert "Turns: 4" in out
    assert "Facts extracted: 2" in out
    assert "episodic read: boom" in out


@pytest.mark.parametrize(
    "payload,arg,expected_sid",
    [
        ({}, "", "cli_session"),
        (None, "other", "other"),
        ({}, "other", "other"),
        ({"errors": []}, "", "cli_session"),
    ],
    ids=["empty-default-sid", "none-explicit-sid", "empty-explicit-sid", "no-errors-key"],
)
def test_do_consolidate_drifted_payloads_never_crash(capsys, payload, arg, expected_sid):
    shell = make_shell(StubMemory(consolidate_payload=payload))
    shell.do_consolidate(arg)
    out = capsys.readouterr().out
    assert f"Consolidated: {expected_sid}" in out
    assert "Turns: 0" in out
    assert "Facts extracted: 0" in out
    assert "Errors:" not in out


# ── do_recall ──────────────────────────────────────────────────────────────


def test_do_recall_happy_path_objects(capsys):
    memory = StubMemory(
        recall_results=[
            SimpleNamespace(tier="episodic", summary="hello there", relevance=0.85),
            SimpleNamespace(tier="semantic", summary="fact", relevance=1),
        ]
    )
    shell = make_shell(memory)
    shell.do_recall("hello")
    out = capsys.readouterr().out
    assert "2 memory/ies:" in out
    assert "[episodic] hello there  (relevance=0.85)" in out
    assert "[semantic] fact  (relevance=1.00)" in out


@pytest.mark.parametrize(
    "item,expected",
    [
        (
            {"tier": "episodic", "summary": "dict item"},
            "[episodic] dict item  (relevance=?)",
        ),
        (
            {"tier": "working", "summary": "s", "relevance": "high"},
            "[working] s  (relevance=?)",
        ),
        (
            {"summary": "no tier", "relevance": None},
            "[unknown] no tier  (relevance=?)",
        ),
        ({}, "[unknown]   (relevance=?)"),
        (
            SimpleNamespace(tier=None, summary=None, relevance=None),
            "[unknown]   (relevance=?)",
        ),
    ],
    ids=["dict-no-relevance", "str-relevance", "no-tier", "empty-dict", "none-fields"],
)
def test_do_recall_drifted_items_never_crash(capsys, item, expected):
    shell = make_shell(StubMemory(recall_results=[item]))
    shell.do_recall("query")
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize("results", [[], None], ids=["empty-list", "none"])
def test_do_recall_no_results(capsys, results):
    shell = make_shell(StubMemory(recall_results=results))
    shell.do_recall("anything")
    assert "No memories found." in capsys.readouterr().out


def test_do_recall_blank_query_shows_usage_without_calling_memory(capsys):
    memory = StubMemory(recall_results=[])
    shell = make_shell(memory)
    shell.do_recall("   ")
    assert "Usage: recall <query>" in capsys.readouterr().out
    assert memory.calls == []


# ── do_remember / default / exit ───────────────────────────────────────────


def test_do_remember_without_pipe_shows_usage(capsys):
    memory = StubMemory()
    shell = make_shell(memory)
    shell.do_remember("no separator here")
    assert "Usage: remember" in capsys.readouterr().out
    assert memory.calls == []


def test_do_remember_stores_turn(capsys):
    memory = StubMemory(remembered_id="abc123")
    shell = make_shell(memory)
    shell.do_remember(" hi jarvis | hello human ")
    assert "Stored: abc123" in capsys.readouterr().out
    assert memory.calls == [
        (
            "remember",
            {
                "session_id": "cli_session",
                "user_input": "hi jarvis",
                "assistant_response": "hello human",
            },
        )
    ]


def test_default_echoes_line_with_dict_shaped_context(capsys):
    memory = StubMemory(
        recall_results=[{"summary": "earlier context"}, {"summary": "more context"}]
    )
    shell = make_shell(memory)
    shell.default("what is up")
    out = capsys.readouterr().out
    assert "You said: what is up" in out
    assert "Context: earlier context" in out
    assert "more context" in out
    remember_calls = [kwargs for name, kwargs in memory.calls if name == "remember"]
    assert remember_calls and remember_calls[0]["user_input"] == "what is up"


@pytest.mark.parametrize("results", [[], None], ids=["empty-list", "none"])
def test_default_with_no_context_still_responds(capsys, results):
    memory = StubMemory(recall_results=results)
    shell = make_shell(memory)
    shell.default("hello")
    out = capsys.readouterr().out
    assert "You said: hello" in out
    assert "Context: \n" in out


def test_default_blank_line_is_noop(capsys):
    memory = StubMemory(recall_results=[])
    shell = make_shell(memory)
    shell.default("   ")
    assert capsys.readouterr().out == ""
    assert memory.calls == []


def test_do_exit_and_quit_return_true(capsys):
    shell = make_shell(StubMemory())
    assert shell.do_exit("") is True
    assert "Shutting down JARVIS ONE shell..." in capsys.readouterr().out
    assert shell.do_quit("") is True
    assert "Shutting down JARVIS ONE shell..." in capsys.readouterr().out
