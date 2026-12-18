#!/usr/bin/env bash
set -euo pipefail

# Codex Cloud / Linux setup helper for JARVIS ONE.
# Usage:
#   bash scripts/setup/setup_cloud.sh                 # Python deps only (offline tests)
#   bash scripts/setup/setup_cloud.sh --models minimal
#   bash scripts/setup/setup_cloud.sh --models standard

MODEL_PROFILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --models)
      MODEL_PROFILE="${2:-standard}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-python3}"
"$PYTHON_BIN" -m pip install --upgrade pip
"$PYTHON_BIN" -m pip install -e . -r requirements/core.txt -r requirements/dev.txt

if [[ -n "$MODEL_PROFILE" ]]; then
  "$PYTHON_BIN" -m pip install -r requirements/voice.txt -r requirements/vision.txt huggingface-hub
  "$PYTHON_BIN" scripts/setup/download_models.py --profile "$MODEL_PROFILE"
fi

echo "Setup complete. Run: PYTHONPATH=src pytest -q tests"
