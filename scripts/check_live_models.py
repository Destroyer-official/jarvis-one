"""Run the installed Windows model stack. Fails on missing prerequisites or warnings.

By default check both optional model round trips and the voice gateway.
With --full also exercise all unit and integration tests including live web search.
"""
import argparse
import os
from pathlib import Path
import sys

import pytest


class RequireCoverage:
    def __init__(self):
        self.incomplete = False

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.incomplete = True

    def pytest_collectreport(self, report):
        if report.skipped:
            self.incomplete = True

    def pytest_warning_recorded(self, warning_message):
        self.incomplete = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root / "src"))
    os.environ["PYTHONPATH"] = str(root / "src")
    os.environ.update(JARVIS_LIVE_VISION="1", JARVIS_QWEN3_TTS_REAL="1")
    targets = [
        "tests/unit/test_vision_vlm_plugin.py::test_live_swap_status_and_ocr",
        "tests/unit/test_tts_qwen3_plugin.py::test_real_synthesize_then_sherpa_transcribe_roundtrip",
        "tests/integration/test_gateway_contract.py::test_power_dry_run_and_voice_vision_honest_paths",
    ]
    if args.full:
        os.environ.update(JARVIS_LIVE_AGENT="1", JARVIS_LIVE_VOICE="1", JARVIS_LIVE_RESEARCH="1")
        targets = ["tests/unit", "tests/integration"]
    coverage = RequireCoverage()
    code = pytest.main(["-q", "-rs", *targets], plugins=[coverage])
    if coverage.incomplete:
        print("Live verification requires zero skips and warnings.", file=sys.stderr)
        return 1
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
