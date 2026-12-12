"""
Typed in-process event bus.

Plugins communicate through events instead of importing each other.

    await events.publish("vision.detection", {"count": 2}, source="vision_yolo")
    events.subscribe("vision.*", on_detection)
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

Handler = Callable[["Event"], Any | Awaitable[Any]]


@dataclass(frozen=True)
class Event:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    source: str = "unknown"
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "payload": self.payload,
            "source": self.source,
            "timestamp": self.timestamp,
        }


def _matches(pattern: str, event_type: str) -> bool:
    if pattern in {"*", "**"}:
        return True
    if pattern.endswith(".*"):
        return event_type.startswith(pattern[:-1])
    return pattern == event_type


class EventBus:
    """Minimal async pub/sub with isolated handler failures."""

    def __init__(self) -> None:
        self._subscribers: list[tuple[str, Handler]] = []
        self._history: list[Event] = []
        self._history_limit = 1000

    def subscribe(self, pattern: str, handler: Handler) -> None:
        self._subscribers.append((pattern, handler))
        logger.debug("Subscribed %s to %s", getattr(handler, "__name__", handler), pattern)

    def unsubscribe(self, pattern: str, handler: Handler) -> None:
        try:
            self._subscribers.remove((pattern, handler))
        except ValueError:
            pass

    @property
    def history(self) -> list[Event]:
        return list(self._history)

    async def publish(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        source: str = "unknown",
    ) -> Event:
        event = Event(type=event_type, payload=payload or {}, source=source)
        self._history.append(event)
        if len(self._history) > self._history_limit:
            del self._history[: len(self._history) - self._history_limit]

        handlers = [
            handler for pattern, handler in self._subscribers if _matches(pattern, event_type)
        ]
        if not handlers:
            return event

        results = await asyncio.gather(
            *(self._invoke(handler, event) for handler in handlers),
            return_exceptions=True,
        )
        for handler, result in zip(handlers, results):
            if isinstance(result, Exception):
                logger.exception(
                    "Event handler %s failed for %s",
                    getattr(handler, "__name__", handler),
                    event_type,
                    exc_info=result,
                )
        return event

    @staticmethod
    async def _invoke(handler: Handler, event: Event) -> Any:
        result = handler(event)
        if inspect.isawaitable(result):
            return await result
        return result
