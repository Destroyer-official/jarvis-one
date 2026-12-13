"""Static assets for the kernel-served web console."""

from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent / "static"

__all__ = ["WEB_DIR"]
