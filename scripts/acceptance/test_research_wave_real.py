"""
Real research-wave acceptance test (explicit opt-in, local machine).

One gated end-to-end live proof of the new stack, in sequence. Each step
is isolated: a failure is recorded and the remaining steps still run;
the process exits 1 if any check failed.

  1. GGUF Qwen3 structured JSON via `chat_backends` (llama.cpp grammar):
     the reply must parse as JSON matching the schema.
  2. Ollama structured output via `OllamaChatBackend` (`format` schema):
     a NOTE skip only when the Ollama server itself is down.
  3. Memory rerank: facts stored through `MemoryAPI` in a temp dir,
     recalled with `memory.rerank_enabled` — PASS requires real results
     plus `rerank_applied`, or an honestly recorded dense fallback reason.
  4. `rfdetr.detect` on a generated scene: PASS if `available: true` and
     the response is well-formed (0 boxes is acceptable on synthetic art).
  5. `vlm.describe` on a generated image: the real Qwen3-VL text must
     mention a colour/shape word (CPU-slow is expected).
  6. `stt_sherpa.transcribe` of a Windows SAPI wav (generated via
     PowerShell System.Speech when missing): word overlap >= 6/9.
  7. `tts_qwen3.synthesize` of a short phrase: real llama-server
     spawn/teardown, WAV bytes > 10 KB.
  8. MCP stdio round-trip: tool count, `mcp.sampling.complete`, and
     `system.info` with `structuredContent` present.

    $env:JARVIS_ACCEPT_WAVE='1'
    $env:PYTHONPATH='src'
    artifacts\\venv\\Scripts\\python.exe scripts\\acceptance\\test_research_wave_real.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

OPT_IN = "JARVIS_ACCEPT_WAVE"
FAILURES: list[str] = []

# ── shared fixtures ───────────────────────────────────────────────────────────

CITY_SCHEMA = {
    "type": "object",
    "properties": {
        "city": {"type": "string"},
        "country": {"type": "string"},
    },
    "required": ["city", "country"],
}

KNOWN_PHRASE = "the quick brown fox jumps over the lazy dog"  # 9 words


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def _scene_b64() -> str:
    """Generated 640x480 scene for RF-DETR: sky, ground, rectangles, ellipse."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 480), color=(135, 180, 220))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 320, 640, 480], fill=(90, 160, 80))  # ground
    draw.rectangle([80, 140, 220, 320], fill=(180, 90, 60), outline=(40, 20, 10), width=4)
    draw.rectangle([380, 200, 560, 330], fill=(60, 80, 140), outline=(10, 10, 40), width=4)
    draw.ellipse([300, 80, 360, 140], fill=(250, 230, 120), outline=(200, 170, 40))
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _vlm_image_b64() -> str:
    """Generated 640x420 image: text 'HELLO VLM 42', a red circle, a blue square."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (640, 420), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([60, 150, 240, 330], fill=(220, 30, 30))          # red circle
    draw.rectangle([400, 150, 580, 330], fill=(30, 60, 220))       # blue square
    font = None
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(candidate).exists():
            try:
                font = ImageFont.truetype(candidate, 56)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    draw.text((70, 60), "HELLO VLM 42", fill=(0, 0, 0), font=font)
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _schema_shape_ok(parsed: object) -> bool:
    """Independent parse/shape check matching CITY_SCHEMA (object of strings)."""
    return (
        isinstance(parsed, dict)
        and isinstance(parsed.get("city"), str)
        and bool(parsed["city"].strip())
        and isinstance(parsed.get("country"), str)
        and bool(parsed["country"].strip())
    )


def _ensure_sapi_wav(out_path: Path, text: str) -> bool:
    """Reuse the SAPI wav when present; otherwise synthesize it via PowerShell."""
    if out_path.is_file() and out_path.stat().st_size > 1000:
        print(f"       sapi wav reused: {out_path} ({out_path.stat().st_size} bytes)")
        return True
    if sys.platform != "win32":
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile({str(out_path)!r}); "
        f"$s.Speak({text!r}); $s.Dispose()"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps],
        capture_output=True, text=True, timeout=120,
    )
    ok = proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1000
    print(
        f"       sapi wav {'generated' if ok else 'FAILED'}: {out_path} "
        f"(rc={proc.returncode}, {(proc.stdout + proc.stderr).strip()[:200]!r})"
    )
    return ok


# ── (1) GGUF Qwen3 structured JSON (grammar) ──────────────────────────────────

async def _step_gguf() -> None:
    from jarvis_one.platform.chat_backends import GGUFChatBackend

    backend = GGUFChatBackend(
        name="gguf-local",
        model="qwen3-1.7b-q4_k_m.gguf",
        path="models/jarvis/research/qwen3-1.7b-q4_k_m.gguf",
        n_ctx=4096,
    )
    status = await backend.status()
    print(f"       gguf status: {status}")
    if not status.get("available"):
        check("gguf_qwen3.structured_json", False, str(status.get("reason") or "backend unavailable"))
        return
    result = await backend.generate(
        "What is the capital city of France, and which country is it in?",
        system="Answer with a JSON object only.",
        temperature=0.0,
        max_tokens=128,
        json_schema=CITY_SCHEMA,
    )
    content = result.get("content") or ""
    print(f"       gguf content: {content!r}")
    print(f"       gguf backend/model: {result.get('backend')} / {result.get('model')}")
    try:
        parsed = json.loads(content)
    except Exception as exc:  # noqa: BLE001
        check("gguf_qwen3.structured_json", False, f"JSON parse failed: {exc} (content={content[:200]!r})")
        return
    print(f"       gguf parsed: {parsed!r}")
    check("gguf_qwen3.structured_json", _schema_shape_ok(parsed),
          f"parsed={parsed!r} does not match schema {CITY_SCHEMA}")


# ── (2) Ollama structured JSON ────────────────────────────────────────────────

async def _step_ollama() -> None:
    from jarvis_one.platform.chat_backends import OllamaChatBackend

    backend = OllamaChatBackend(host="http://localhost:11434", model="qwen2.5:3b", timeout=120.0)
    status = await backend.status()
    print(f"       ollama status: {status}")
    reason = str(status.get("reason") or "")
    server_down = "connecting to" in reason
    if not status.get("available"):
        if server_down:
            print(f"NOTE: Ollama server down, structured step skipped ({reason})")
            return
        check("ollama.structured_json", False, reason)
        return
    try:
        result = await backend.generate(
            "What is the capital city of France, and which country is it in?",
            temperature=0.0,
            max_tokens=128,
            json_schema=CITY_SCHEMA,
        )
    except Exception as exc:  # noqa: BLE001
        text = f"{type(exc).__name__}: {exc}"
        # A server that died between probe and POST is still "server down".
        if "connecting to" in text or "ConnectError" in text or "ConnectTimeout" in text:
            print(f"NOTE: Ollama server down mid-step, structured step skipped ({text})")
            return
        check("ollama.structured_json", False, text)
        return
    content = result.get("content") or ""
    parsed = result.get("parsed")
    print(f"       ollama content: {content!r}")
    print(f"       ollama parsed: {parsed!r}")
    ok = _schema_shape_ok(parsed) and parsed == json.loads(content)
    check("ollama.structured_json", ok, f"parsed={parsed!r} content={content[:200]!r}")


# ── (3) memory rerank ─────────────────────────────────────────────────────────

def _step_memory() -> None:
    from jarvis_one.platform.memory_api import MemoryAPI

    tmp_dir = Path(tempfile.mkdtemp(prefix="jarvis-wave-memory-"))
    print(f"       memory temp dir: {tmp_dir}")
    try:
        api = MemoryAPI(settings={"memory": {
            "persist_directory": str(tmp_dir),
            "rerank_enabled": True,
        }})
        session = "wave-accept"
        turns = [
            (
                "capital France: what is the capital of France?",
                "The capital France answer is Paris, which is in France.",
                [{"category": "geo", "key": "capital_france",
                  "value": "Paris is the capital of France"}],
            ),
            (
                "python programming: how do I print text in python?",
                "Use the print() function to write text in Python.",
                [{"category": "code", "key": "python_print",
                  "value": "Python text output uses the print() function"}],
            ),
            (
                "cooking: how do I boil pasta?",
                "Boil pasta in salted water until tender.",
                [{"category": "food", "key": "pasta_water",
                  "value": "Pasta boils in salted water"}],
            ),
        ]
        for user_input, assistant_response, facts in turns:
            memory_id = api.remember(session, user_input, assistant_response, facts=facts)
            print(f"       remembered {memory_id}: {api.last_remember_result}")

        items = api.recall(session, "capital France", top_k=3)
        last = dict(api.last_recall_result or {})
        health = api.health() if callable(getattr(api, "health", None)) else {}
        health_last = health.get("last_recall") if isinstance(health, dict) else None
        print(f"       recall rerank_enabled={api.rerank_enabled} returned={len(items)}")
        print(f"       last_recall_result: {last}")
        print(f"       health[last_recall]: {health_last}")
        for item in items:
            print(
                f"       item id={item.id} tier={item.tier} rerank_score={item.rerank_score} "
                f"bm25_score={item.bm25_score} content={item.content[:160]!r}"
            )
        mentions_paris = any(
            "paris" in (item.content or "").lower() or "capital" in (item.content or "").lower()
            for item in items
        )
        honest_fallback = (
            last.get("rerank_applied") is False and bool(str(last.get("reason") or "").strip())
        )
        # The fallback must be recorded where callers actually look: last_recall_result
        # is mirrored by health()["last_recall"] (same honest outcome, copy-snapped).
        fallback_recorded = honest_fallback and (
            health_last is None or bool(str((health_last or {}).get("reason") or "").strip())
            or health_last == last
        )
        ok = bool(items) and api.rerank_enabled and mentions_paris and (
            last.get("rerank_applied") is True or fallback_recorded
        )
        check(
            "memory_rerank.recall_honest",
            ok,
            f"items={len(items)} rerank_applied={last.get('rerank_applied')} "
            f"reason={last.get('reason')!r} mentions_paris={mentions_paris}",
        )
        if last.get("rerank_applied") is True:
            print("       rerank applied for real (cross-encoder scores above)")
        elif honest_fallback:
            print(f"       honest dense fallback recorded: {last.get('reason')}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ── (4) RF-DETR detect ────────────────────────────────────────────────────────

async def _step_rfdetr() -> None:
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.vision_rfdetr.plugin import RFDETRVisionPlugin

    plugin = RFDETRVisionPlugin()
    await plugin.setup(
        PluginContext(settings={"vision_rfdetr": {"enabled": True}}, events=EventBus())
    )
    try:
        status = await plugin._tool_status()
        print(f"       rfdetr status: {status}")
        result = await plugin._tool_detect(image_b64=_scene_b64(), confidence=0.3)
        detections = result.get("detections")
        print(
            f"       rfdetr.detect: available={result.get('available')} "
            f"count={result.get('count')} model={result.get('model')} "
            f"image={result.get('image_width')}x{result.get('image_height')} "
            f"inference_ms={result.get('inference_ms')}"
        )
        for det in (detections or [])[:10]:
            print(f"       det: {det}")
        well_formed = (
            isinstance(detections, list)
            and result.get("count") == len(detections)
            and isinstance(result.get("image_width"), int)
            and isinstance(result.get("image_height"), int)
            and isinstance(result.get("inference_ms"), (int, float))
        )
        check(
            "rfdetr.detect_real",
            result.get("available") is True and well_formed,
            f"available={result.get('available')} error={result.get('error')!r} keys={sorted(result)}",
        )
    finally:
        await plugin.teardown()


# ── (5) VLM describe ──────────────────────────────────────────────────────────

async def _step_vlm() -> None:
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.vision_vlm.plugin import VLMVisionPlugin

    plugin = VLMVisionPlugin()
    await plugin.setup(
        PluginContext(settings={"vision_vlm": {"enabled": True}}, events=EventBus())
    )
    try:
        status = await plugin._tool_status()
        print(
            f"       vlm status: available={status.get('available')} "
            f"loaded={status.get('loaded')} model={status.get('model')} reason={status.get('reason')}"
        )
        result = await plugin._tool_describe(
            _vlm_image_b64(),
            prompt="Describe this image, including any text and the shapes/colours you see.",
            max_tokens=256,
            temperature=0.0,
        )
        text = result.get("text") or result.get("description") or ""
        print(f"       vlm.describe available={result.get('available')} error={result.get('error')}")
        print(f"       vlm text: {text!r}")
        lowered = text.lower()
        colour_shape_words = (
            "red", "blue", "green", "yellow", "white", "black", "circle",
            "square", "rectangle", "ellipse", "oval", "triangle",
        )
        hits = [w for w in colour_shape_words if w in lowered]
        print(f"       colour/shape words hit: {hits}")
        check(
            "vlm.describe_real",
            result.get("available") is True and bool(text.strip()) and bool(hits),
            f"available={result.get('available')} error={result.get('error')!r} text={text[:200]!r}",
        )
    finally:
        try:
            await plugin.teardown()
        except Exception as exc:  # noqa: BLE001
            print(f"NOTE: vlm teardown reported {exc}")


# ── (6) sherpa STT on SAPI speech ─────────────────────────────────────────────

async def _step_sherpa() -> None:
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.stt_sherpa.plugin import SherpaSTTPlugin

    wav_path = ROOT / "artifacts" / "tmp-wave-accept" / "sapi_phrase.wav"
    if not _ensure_sapi_wav(wav_path, KNOWN_PHRASE):
        raise RuntimeError(f"SAPI speech generation failed for {wav_path} (Windows/System.Speech required)")

    plugin = SherpaSTTPlugin()
    await plugin.setup(PluginContext(settings={"voice": {}}, events=EventBus()))
    try:
        status = await plugin._tool_status()
        print(f"       sherpa status: available={status.get('available')} model_type={status.get('model_type')} reason={status.get('reason')}")
        audio_b64 = base64.b64encode(wav_path.read_bytes()).decode("ascii")
        result = await plugin._tool_transcribe(audio_b64, format="wav")
        transcript = result.get("text") or ""
        print(f"       sherpa result: available={result.get('available')} success={result.get('success')} model_type={result.get('model_type')}")
        print(f"       expected phrase: {KNOWN_PHRASE!r}")
        print(f"       transcript: {transcript!r}")
        cleaned = (
            transcript.lower()
            .replace(".", " ").replace(",", " ").replace("!", " ")
            .replace("?", " ").replace(";", " ").replace(":", " ")
        )
        heard = set(cleaned.split())
        expected_words = KNOWN_PHRASE.split()  # 9 words, 'the' counted twice
        overlap = sum(1 for w in expected_words if w in heard)
        missing = sorted(set(expected_words) - heard)
        print(f"       word overlap: {overlap}/9 (missing: {missing})")
        check(
            "stt_sherpa.transcribe_sapi",
            result.get("available") is True and overlap >= 6,
            f"overlap={overlap}/9 missing={missing} transcript={transcript!r} reason={result.get('reason')!r}",
        )
    finally:
        await plugin.teardown()


# ── (7) Qwen3-TTS synthesize (llama-server spawn/teardown) ────────────────────

async def _step_tts() -> None:
    from jarvis_one.platform.events import EventBus
    from jarvis_one.platform.plugin import PluginContext
    from jarvis_one.plugins.tts_qwen3.plugin import Qwen3TTSPlugin

    plugin = Qwen3TTSPlugin()
    # Cold Vulkan llama-server model load measured ~220s on this machine,
    # above the plugin's 180s default startup timeout: use its own
    # documented setting rather than touching src defaults.
    await plugin.setup(
        PluginContext(
            settings={"tts_qwen3": {"enabled": True, "startup_timeout_seconds": 600}},
            events=EventBus(),
        )
    )
    result: dict = {}
    raw = b""
    try:
        status = await plugin._tool_status()
        print(
            f"       tts status: available={status.get('available')} running={status.get('running')} "
            f"port={status.get('port')} server_exe={status.get('server_exe')} "
            f"startup_timeout_seconds={plugin.startup_timeout_seconds} reason={status.get('reason')}"
        )
        result = await plugin._tool_synthesize("Hello from Jarvis.")
        audio_b64 = result.get("audio_b64") or ""
        raw = base64.b64decode(audio_b64) if audio_b64 else b""
        print(
            f"       tts synthesize: success={result.get('success')} wav_bytes={len(raw)} "
            f"duration_seconds={result.get('duration_seconds')} sample_rate={result.get('sample_rate')} "
            f"elapsed_seconds={result.get('elapsed_seconds')} model={result.get('model')} reason={result.get('reason')!r}"
        )
    finally:
        try:
            await plugin.teardown()  # stops the llama-server subprocess
        except Exception as exc:  # noqa: BLE001
            print(f"NOTE: tts teardown reported {exc}")
    after = await plugin._tool_status()
    print(f"       tts after teardown: running={after.get('running')}")
    check(
        "tts_qwen3.synthesize_wav",
        result.get("success") is True and len(raw) > 10000
        and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE",
        f"success={result.get('success')} bytes={len(raw)} reason={result.get('reason')!r}",
    )


# ── (8) MCP stdio ─────────────────────────────────────────────────────────────

async def _mcp_exercise() -> dict:
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jarvis_one.cli.main", "mcp"],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": "src"},
    )

    def _payload(result) -> tuple[object, dict, bool]:
        structured = getattr(result, "structured_content", None)
        text_payload: dict = {}
        content = getattr(result, "content", None) or []
        if content:
            text = getattr(content[0], "text", None)
            if isinstance(text, str):
                try:
                    text_payload = json.loads(text)
                except Exception:  # noqa: BLE001
                    text_payload = {"_text": text}
        return structured, text_payload, bool(getattr(result, "is_error", False))

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=180)
            listed = await asyncio.wait_for(session.list_tools(), timeout=60)
            names = [t.name for t in listed.tools]

            sampling = await asyncio.wait_for(
                session.call_tool(
                    "mcp.sampling.complete",
                    {"prompt": "Reply with exactly: pong", "max_tokens": 64},
                ),
                timeout=300,
            )
            sampling_structured, sampling_text, sampling_is_error = _payload(sampling)

            info = await asyncio.wait_for(session.call_tool("system.info", {}), timeout=120)
            info_structured, info_text, info_is_error = _payload(info)

            return {
                "names": names,
                "sampling_structured": sampling_structured,
                "sampling_text": sampling_text,
                "sampling_is_error": sampling_is_error,
                "info_structured": info_structured,
                "info_text": info_text,
                "info_is_error": info_is_error,
            }


async def _step_mcp() -> None:
    mcp_result = await _mcp_exercise()
    names = mcp_result["names"]
    sampling_structured = mcp_result["sampling_structured"]
    sampling_text = mcp_result["sampling_text"] or {}
    info_structured = mcp_result["info_structured"]

    print(f"       mcp tools count: {len(names)}")
    print(f"       mcp tools include mcp.sampling.complete={'mcp.sampling.complete' in names} "
          f"system.info={'system.info' in names}")
    print(f"       mcp.sampling.complete structured: {str(sampling_structured)[:500]!r}")
    print(f"       mcp.sampling.complete text payload: {str(sampling_text)[:300]!r} "
          f"is_error={mcp_result['sampling_is_error']}")
    print(f"       system.info structuredContent: {str(info_structured)[:500]!r}")
    print(f"       system.info text payload keys: {sorted((mcp_result['info_text'] or {}).keys())} "
          f"is_error={mcp_result['info_is_error']}")

    check(
        "mcp.list_tools_count",
        len(names) > 0
        and "mcp.sampling.complete" in names
        and "system.info" in names,
        f"count={len(names)} sample={names[:10]}",
    )
    sampling_content = ""
    if isinstance(sampling_structured, dict):
        sampling_content = str(sampling_structured.get("content") or "")
    if not sampling_content:
        sampling_content = str(sampling_text.get("content") or sampling_text.get("text") or "")
    check(
        "mcp.sampling.complete",
        isinstance(sampling_structured, dict)
        and not mcp_result["sampling_is_error"]
        and bool(sampling_content.strip()),
        f"structured={str(sampling_structured)[:300]!r} is_error={mcp_result['sampling_is_error']}",
    )
    check(
        "mcp.system_info_structuredContent",
        isinstance(info_structured, dict)
        and info_structured.get("tool") == "system.info",
        f"structured={str(info_structured)[:300]!r} is_error={mcp_result['info_is_error']}",
    )


# ── runner ────────────────────────────────────────────────────────────────────

async def run() -> int:
    if os.environ.get(OPT_IN) != "1":
        print(f"SKIP: set {OPT_IN}=1 to run the real research-wave acceptance test")
        return 0

    # Keep this script's own lines ordered against library log output.
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

    print("=== (1) GGUF qwen3 structured JSON via chat_backends (grammar) ===")
    try:
        await _step_gguf()
    except Exception as exc:  # noqa: BLE001 - one step must not kill the rest
        check("gguf_qwen3.structured_json", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (2) Ollama structured via OllamaChatBackend ===")
    try:
        await _step_ollama()
    except Exception as exc:  # noqa: BLE001
        check("ollama.structured_json", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (3) memory rerank (MemoryAPI, temp dir) ===")
    try:
        _step_memory()
    except Exception as exc:  # noqa: BLE001
        check("memory_rerank.recall_honest", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (4) rfdetr.detect on generated scene ===")
    try:
        await _step_rfdetr()
    except Exception as exc:  # noqa: BLE001
        check("rfdetr.detect_real", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (5) vlm.describe on generated image (CPU-slow OK) ===")
    try:
        await _step_vlm()
    except Exception as exc:  # noqa: BLE001
        check("vlm.describe_real", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (6) stt_sherpa.transcribe on SAPI wav ===")
    try:
        await _step_sherpa()
    except Exception as exc:  # noqa: BLE001
        check("stt_sherpa.transcribe_sapi", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (7) tts_qwen3.synthesize (llama-server spawn/teardown) ===")
    try:
        await _step_tts()
    except Exception as exc:  # noqa: BLE001
        check("tts_qwen3.synthesize_wav", False, f"{type(exc).__name__}: {exc}")

    print("\n=== (8) MCP stdio (list tools + sampling.complete + system.info) ===")
    try:
        await _step_mcp()
    except Exception as exc:  # noqa: BLE001
        check("mcp.stdio_roundtrip", False, f"{type(exc).__name__}: {exc}")

    if FAILURES:
        print(f"\nFAIL: {len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("\nPASS: real research-wave acceptance complete")
    return 0


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
