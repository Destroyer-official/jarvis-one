"""Tests for ``jarvis_one.__main__.setup_logging`` wiring.

``setup_logging`` calls ``logging.basicConfig(force=True)``, which replaces
and closes over the root handlers. Every test here must therefore snapshot
the root handlers/level up front and restore them in ``finally`` so the
rest of the suite (and pytest's own capture) is unaffected.
"""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

import pytest

import jarvis_one.__main__ as main_module


@pytest.fixture()
def preserve_root_logging():
    saved_handlers = list(logging.root.handlers)
    saved_level = logging.root.level
    yield
    # Remove whatever setup_logging installed, then put the originals back.
    for handler in list(logging.root.handlers):
        if handler not in saved_handlers:
            logging.root.removeHandler(handler)
            handler.close()
    logging.root.handlers[:] = saved_handlers
    logging.root.setLevel(saved_level)


def _rotating_handlers() -> list[logging.handlers.RotatingFileHandler]:
    return [
        handler
        for handler in logging.root.handlers
        if isinstance(handler, logging.handlers.RotatingFileHandler)
    ]


def test_setup_logging_creates_log_dir_and_rotating_file_handler(
    tmp_path, preserve_root_logging
):
    settings = {"paths": {"data": str(tmp_path)}}
    main_module.setup_logging(settings)

    log_dir = tmp_path / "logs"
    assert log_dir.is_dir()
    assert (log_dir / "jarvis.log").is_file() or _rotating_handlers()

    handlers = _rotating_handlers()
    assert len(handlers) == 1
    handler = handlers[0]
    assert handler.maxBytes == 10 * 1024 * 1024
    assert handler.backupCount == 5
    assert Path(handler.baseFilename) == log_dir / "jarvis.log"
    # A console (stream) handler is installed alongside the file handler.
    assert any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, logging.handlers.RotatingFileHandler)
        for h in logging.root.handlers
    )
    assert logging.root.level == logging.INFO


def test_setup_logging_default_data_dir_is_relative_data(tmp_path, monkeypatch, preserve_root_logging):
    monkeypatch.chdir(tmp_path)
    main_module.setup_logging({})

    assert (tmp_path / "data" / "logs").is_dir()
    handlers = _rotating_handlers()
    assert len(handlers) == 1
    assert Path(handlers[0].baseFilename) == tmp_path / "data" / "logs" / "jarvis.log"


def test_setup_logging_emits_and_rotates(tmp_path, preserve_root_logging):
    main_module.setup_logging({"paths": {"data": str(tmp_path)}})
    handler = _rotating_handlers()[0]

    logger = logging.getLogger("jarvis_one.__main___test")
    logger.info("rotation smoke start")
    handler.flush()
    log_file = tmp_path / "logs" / "jarvis.log"
    assert "rotation smoke start" in log_file.read_text(encoding="utf-8")

    # Shrink the threshold on this instance only so rotation is exercised
    # without writing 10 MiB; the configured 10 MiB/backupCount=5 values
    # are asserted separately in the wiring test above.
    handler.maxBytes = 400
    for i in range(12):
        logger.warning("rotate-%02d-%s", i, "x" * 80)
    handler.flush()

    assert (tmp_path / "logs" / "jarvis.log.1").is_file()
    rotated = (tmp_path / "logs" / "jarvis.log.1").read_text(encoding="utf-8")
    assert "rotate-" in rotated
