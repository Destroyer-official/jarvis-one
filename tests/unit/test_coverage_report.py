"""Coverage helper math (no test run required)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_script():
    path = ROOT / "scripts" / "dev" / "coverage_report.py"
    spec = importlib.util.spec_from_file_location("coverage_report", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


helper = _load_script()


def test_groups_sum_statements_and_branches():
    payload = {
        "files": {
            "src\\jarvis_one\\platform\\a.py": {
                "summary": {
                    "num_statements": 10,
                    "covered_lines": 8,
                    "num_branches": 4,
                    "covered_branches": 2,
                }
            },
            "src\\jarvis_one\\platform\\b.py": {
                "summary": {
                    "num_statements": 5,
                    "covered_lines": 5,
                    "num_branches": 0,
                    "covered_branches": 0,
                }
            },
        }
    }
    stats = helper.group_stats(payload)
    assert stats["platform"] == (19, 15)


def test_percent_handles_empty_groups():
    assert helper.percent(0, 0) == 100.0
    assert helper.percent(3, 4) == 75.0
