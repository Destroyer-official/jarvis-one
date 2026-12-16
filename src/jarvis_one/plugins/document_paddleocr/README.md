# PaddleOCR-VL document parsing (isolated subprocess)

Local document-structure extraction with **PaddleOCR-VL-0.9B** (pipeline
`v1`: PP-DocLayoutV2 layout analysis + the 0.9B VLM) on Windows / Python 3.12
/ CPU. The plugin never imports `paddleocr` in the main JARVIS process and
never installs into the main venv: parsing runs in a subprocess
(`worker.py`) with `python -S`, `PYTHONPATH=artifacts/paddle-env` and
`PADDLE_PDX_CACHE_HOME=artifacts/paddle-cache`.

## Verified live (2026-12-15, this machine)

- `paddlepaddle==3.3.1` cp312/win_amd64 wheel installs and
  `paddle.utils.run_check()` passes on CPU, from an isolated `--target` dir.
- `paddleocr[doc-parser]>=3.8.0,<3.9.0` (3.8.0) installs into the same target;
  `from paddleocr import PaddleOCRVL` works **only** with `-S` isolation —
  without `-S`, the main venv's torch leaks in through `modelscope` and its
  DLLs fail (`WinError 127` loading `shm.dll`). That is why the worker is
  launched with `-S`.
- Model download (HuggingFace, `PaddlePaddle/PaddleOCR-VL`):
  `model.safetensors` 1,917,255,968 bytes; whole VL dir 2,144,170,607 bytes;
  `PP-DocLayoutV2` 213,775,557 bytes.
- Cold start incl. download: ~775 s. Warm CPU inference on a generated
  1200x800 text+table document: **190.3 s**, producing correct Markdown
  (heading, paragraphs, full HTML table, closing line).
- CPU is slow (upstream: CPU is for "running through", ~26x a datacenter GPU
  per page). Default subprocess timeout is therefore 1800 s.

Full logs: `artifacts/paddleocrvl-eval/`.

## Install into the isolated target (do NOT use the main venv)

There is **no** `paddleocr-vl` / `paddleocrvl` distribution on PyPI
(`pip index versions` → "No matching distribution found"). The official
package is `paddleocr[doc-parser]`:

```powershell
artifacts\venv\Scripts\python.exe -m pip install --target artifacts\paddle-env "paddlepaddle==3.3.1"
artifacts\venv\Scripts\python.exe -m pip install --target artifacts\paddle-env "paddleocr[doc-parser]>=3.8.0,<3.9.0"
```

Official docs prescribe `paddlepaddle==3.2.1` from
`https://www.paddlepaddle.org.cn/packages/stable/cpu/` (a cp312/win_amd64
wheel exists there too: 101.7 MB). That CDN measured ~74 kB/s here
(ETA ~20 min for the wheel alone), so the identical PyPI-hosted 3.3.1 wheel
(104.8 MB, satisfies "3.2.1 or later") was used. First parse then downloads
the weights into `artifacts/paddle-cache` via HuggingFace.

Note on Windows support: older PaddleX docs said "Windows users, use WSL or
Docker", but the current PaddleOCR 3.8 PaddleOCR-VL guide lists native x64
CPU + PaddlePaddle as supported — and the run above proves it on Windows.

## Configuration (`document_paddleocr` settings)

| Key | Default |
|---|---|
| `python_path` | `artifacts/venv/Scripts/python.exe` (Windows) |
| `paddle_env` | `artifacts/paddle-env` |
| `cache_home` | `artifacts/paddle-cache` |
| `pipeline_version` | `v1` (PaddleOCR-VL-0.9B) |
| `device` | `cpu` |
| `timeout_s` | `1800` |

## Tools

- `document_paddleocr.status` — isolated env + weights presence, honest reason.
- `document_paddleocr.parse` — `{image_b64}` or `{image_path}` →
  `{markdown, text, blocks[] (label/content/bbox), predict_seconds, ...}`.
  All failure modes (missing env/weights, invalid image, worker exit,
  timeout) return `available: false` with the concrete error.
