"""Characterization tests for the in-process EventBus.

These pin the current wildcard semantics of ``_matches`` (only a bare
``*``/``**`` or a trailing ``.*`` is special, and the ``.*`` form keeps
the dot in the prefix) plus publish/subscribe/history behaviour.
"""

from __future__ import annotations

import asyncio

import pytest

from jarvis_one.platform.events import Event, EventBus, _matches


# ── _matches semantics ────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("pattern", "event_type", "expected"),
    [
        # Exact matches are case-sensitive.
        ("vision.detection", "vision.detection", True),
        ("vision.detection", "vision.other", False),
        ("vision.detection", "vision.detection.more", False),
        ("Vision.*", "vision.detection", False),
        # Bare wildcards match everything, including the empty type.
        ("*", "anything.at.all", True),
        ("*", "", True),
        ("**", "a.b.c", True),
        ("**", "", True),
        # Trailing ".*" is a prefix wildcard and the prefix kept is
        # pattern[:-1], i.e. it still ends with the dot.
        ("vision.*", "vision.detection", True),
        ("vision.*", "vision.detection.deep", True),
        ("vision.*", "vision.", True),  # trailing-dot edge: empty suffix
        ("vision.*", "vision", False),  # bare prefix without dot: no match
        ("vision.*", "visionary.detection", False),  # dot boundary respected
        ("vision.*", "visionary", False),
        ("x.*", "xyz.foo", False),
        ("x.*", "x.", True),
        ("x.*", "x", False),
        (".*", ".foo", True),
        (".*", "foo", False),
        ("vision.*", "vision.*", True),
        # A wildcard anywhere other than the trailing ".*" is literal.
        ("vision.*.extra", "vision.foo.extra", False),
        ("vision.*.extra", "vision.*.extra", True),
        ("*.detection", "vision.detection", False),
        ("*.detection", "*.detection", True),
        # Empty pattern only matches the empty event type.
        ("", "", True),
        ("", "x", False),
    ],
)
def test_matches_semantics(pattern, event_type, expected):
    assert _matches(pattern, event_type) is expected


# ── publish / subscribe ───────────────────────────────────────────────────

def test_publish_returns_event_and_records_history():
    bus = EventBus()
    event = asyncio.run(bus.publish("vision.detection", {"count": 2}, source="vision_yolo"))

    assert event.type == "vision.detection"
    assert event.payload == {"count": 2}
    assert event.source == "vision_yolo"
    assert event.timestamp
    assert bus.history == [event]


def test_publish_defaults_payload_and_source():
    bus = EventBus()
    event = asyncio.run(bus.publish("system.boot"))

    assert event.payload == {}
    assert event.source == "unknown"


def test_sync_and_async_handlers_both_invoked():
    bus = EventBus()
    seen: list[tuple[str, str]] = []

    def sync_handler(event: Event) -> None:
        seen.append(("sync", event.type))

    async def async_handler(event: Event) -> None:
        seen.append(("async", event.type))

    bus.subscribe("vision.*", sync_handler)
    bus.subscribe("vision.*", async_handler)
    asyncio.run(bus.publish("vision.detection"))

    assert sorted(seen) == [("async", "vision.detection"), ("sync", "vision.detection")]


def test_only_matching_handlers_are_invoked():
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("vision.*", lambda event: seen.append("prefix"))
    bus.subscribe("vision.detection", lambda event: seen.append("exact"))
    bus.subscribe("*", lambda event: seen.append("star"))
    bus.subscribe("audio.*", lambda event: seen.append("other"))

    asyncio.run(bus.publish("vision.detection"))
    assert sorted(seen) == ["exact", "prefix", "star"]

    seen.clear()
    asyncio.run(bus.publish("vision"))  # no dot: prefix wildcard must not fire
    assert seen == ["star"]


def test_handler_failure_is_isolated():
    bus = EventBus()
    seen: list[str] = []

    def bad(event: Event) -> None:
        raise RuntimeError("handler boom")

    def good(event: Event) -> None:
        seen.append(event.type)

    bus.subscribe("vision.*", bad)
    bus.subscribe("vision.*", good)
    event = asyncio.run(bus.publish("vision.detection"))

    assert event.type == "vision.detection"
    assert seen == ["vision.detection"]


def test_unsubscribe_stops_delivery_and_tolerates_missing():
    bus = EventBus()
    seen: list[str] = []

    def handler(event: Event) -> None:
        seen.append(event.type)

    bus.subscribe("vision.*", handler)
    bus.unsubscribe("vision.*", handler)
    bus.unsubscribe("vision.*", handler)  # already gone: must not raise
    bus.unsubscribe("never.subscribed", handler)
    asyncio.run(bus.publish("vision.detection"))

    assert seen == []


def test_unsubscribe_removes_only_one_duplicate_subscription():
    bus = EventBus()
    seen: list[str] = []

    def handler(event: Event) -> None:
        seen.append(event.type)

    bus.subscribe("vision.*", handler)
    bus.subscribe("vision.*", handler)
    bus.unsubscribe("vision.*", handler)
    asyncio.run(bus.publish("vision.detection"))

    assert seen == ["vision.detection"]


def test_handler_subscribed_to_two_matching_patterns_is_called_twice():
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("vision.*", lambda event: seen.append("a"))
    bus.subscribe("*", lambda event: seen.append("b"))

    handler_seen: list[str] = []

    def handler(event: Event) -> None:
        handler_seen.append(event.type)

    bus.subscribe("vision.*", handler)
    bus.subscribe("vision.detection", handler)
    asyncio.run(bus.publish("vision.detection"))

    assert handler_seen == ["vision.detection", "vision.detection"]
    assert sorted(seen) == ["a", "b"]


# ── history ───────────────────────────────────────────────────────────────

def test_history_returns_a_copy():
    bus = EventBus()
    asyncio.run(bus.publish("a.b"))
    snapshot = bus.history
    snapshot.clear()
    snapshot.append(Event(type="forged.event"))

    assert [event.type for event in bus.history] == ["a.b"]


def test_history_trimming_keeps_newest_events():
    bus = EventBus()
    bus._history_limit = 3
    for i in range(5):
        asyncio.run(bus.publish("tick", {"i": i}))

    assert [event.payload["i"] for event in bus.history] == [2, 3, 4]


def test_history_default_cap_is_1000_and_trims_oldest():
    bus = EventBus()

    async def publish_many() -> None:
        for i in range(1001):
            await bus.publish("tick", {"i": i})

    asyncio.run(publish_many())

    history = bus.history
    assert len(history) == 1000
    assert history[0].payload["i"] == 1
    assert history[-1].payload["i"] == 1000


def test_event_defaults_are_unique_and_serializable():
    first = Event(type="a.b")
    second = Event(type="a.b")

    assert first.id != second.id
    assert first.payload == {} and second.payload == {}
    assert first.payload is not second.payload

    as_dict = first.to_dict()
    assert as_dict["type"] == "a.b"
    assert as_dict["id"] == first.id
    assert as_dict["payload"] == {}
    assert as_dict["source"] == "unknown"
    assert as_dict["timestamp"] == first.timestamp
