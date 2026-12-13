"""
Vision provider base class.

Every object-detection / image-understanding plugin subclasses
`VisionProvider`. Plugins are discovered by PluginRegistry and exposed through
the gateway and CLI.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional, Sequence

from jarvis_one.platform.plugin import JarvisPlugin
from jarvis_one.platform.vision import DetectionResult


class VisionProvider(JarvisPlugin, ABC):
    """Object detection / image understanding provider."""

    capabilities = ("vision",)

    @abstractmethod
    async def detect(
        self,
        image: Any,
        confidence: Optional[float] = None,
        iou: Optional[float] = None,
    ) -> DetectionResult:
        """Run detection on a single BGR image (numpy array, HxWx3)."""

    async def detect_many(
        self,
        images: Sequence[Any],
        confidence: Optional[float] = None,
        iou: Optional[float] = None,
    ) -> list[DetectionResult]:
        """Run detection on several images. Override for batch backends."""
        return [
            await self.detect(image, confidence=confidence, iou=iou)
            for image in images
        ]

    @abstractmethod
    def model_status(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot of the loaded model state."""
