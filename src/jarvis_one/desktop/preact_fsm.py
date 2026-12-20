"""PreAct Verified State Machines, VisualSkill Crop Matching & GUI-HARVEST (Phase D).

Compiles verified multi-step GUI runs into parameterized JSON state machines under
`skills/gui_fsm/<slug>.json` with optional cropped VisualSkill reference PNGs under
`skills/gui_fsm/<slug>/crops/`.

On matching repeat tasks (Layer 0 `SemanticRouter`), replays the state machine with
**0 LLM calls**, checking every state predicate (UIA window/control match AND optional
fast `<15 ms` OpenCV template match) before acting, with conditional branching and
automatic fallback to `HyperdriveStreamExecutor` on any predicate mismatch.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional on headless CI without OpenCV
    cv2 = None  # type: ignore[assignment]

from jarvis_one.platform.paths import REPO_ROOT

from .live_vision_bus import LiveVisionBus, crop_for_vision
from .privacy_guard import get_foreground_window_info
from .stream_executor import HyperdriveStreamExecutor, StreamRunResult
from .uia_delta import UIADeltaTracker, UIASnapshot, compute_uia_delta

DEFAULT_FSM_DIR = REPO_ROOT / "skills" / "gui_fsm"
_SLOT_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    return s[:64] or "gui_task"


def _substitute_slots(obj: Any, slots: dict[str, str]) -> Any:
    """Recursively replace `{slot}` placeholders inside action dicts/lists/strings."""
    if isinstance(obj, str):
        out = obj
        for k, v in slots.items():
            out = out.replace("{" + k + "}", str(v))
        return out
    if isinstance(obj, list):
        return [_substitute_slots(x, slots) for x in obj]
    if isinstance(obj, dict):
        return {k: _substitute_slots(v, slots) for k, v in obj.items()}
    return obj


def _parameterize_slots(obj: Any, concrete_slots: dict[str, str]) -> Any:
    """Recursively replace concrete slot values with `{slot}` placeholders during compilation."""
    if not concrete_slots:
        return obj
    if isinstance(obj, str):
        out = obj
        for k, v in sorted(concrete_slots.items(), key=lambda kv: len(str(kv[1])), reverse=True):
            val = str(v)
            if val and val in out:
                out = out.replace(val, "{" + k + "}")
        return out
    if isinstance(obj, list):
        return [_parameterize_slots(x, concrete_slots) for x in obj]
    if isinstance(obj, dict):
        return {k: _parameterize_slots(v, concrete_slots) for k, v in obj.items()}
    return obj


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    if cv2 is not None:
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return (0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]).astype(np.uint8)


def _save_gray_png(path: Path, gray: np.ndarray) -> None:
    if cv2 is not None:
        cv2.imwrite(str(path), gray)
    else:
        from PIL import Image  # noqa: PLC0415

        Image.fromarray(gray).save(str(path))


def _load_gray_png(path: Path) -> Optional[np.ndarray]:
    if cv2 is not None:
        return cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    try:
        from PIL import Image  # noqa: PLC0415

        return np.asarray(Image.open(str(path)).convert("L"), dtype=np.uint8)
    except Exception:  # noqa: BLE001
        return None


def match_visual_crop(
    frame_bgr: np.ndarray,
    crop_path: Path,
    *,
    region_norm: Optional[tuple[float, float, float, float]] = None,
    threshold: float = 0.80,
) -> dict[str, Any]:
    """Fast `<15 ms` grayscale OpenCV template match for a VisualSkill reference crop."""
    t0 = time.perf_counter()
    if not crop_path.is_file():
        return {"matched": False, "score": 0.0, "error": "crop_missing", "latency_ms": 0.0}
    tmpl = _load_gray_png(crop_path)
    if tmpl is None or tmpl.size == 0:
        return {"matched": False, "score": 0.0, "error": "crop_unreadable", "latency_ms": 0.0}

    search = crop_for_vision(frame_bgr, region_norm, max_size=640, pad_norm=0.06) if region_norm else frame_bgr
    gray = _to_gray(search)

    # Downscale search proportionally if template is smaller than 1080p full screen and no region supplied
    if cv2 is not None and region_norm is None and max(gray.shape[:2]) > 960 and tmpl.shape[0] <= gray.shape[0] // 2 and tmpl.shape[1] <= gray.shape[1] // 2:
        scale = 960.0 / float(max(gray.shape[:2]))
        gray = cv2.resize(gray, (max(1, int(gray.shape[1] * scale)), max(1, int(gray.shape[0] * scale))), interpolation=cv2.INTER_AREA)
        tmpl = cv2.resize(tmpl, (max(1, int(tmpl.shape[1] * scale)), max(1, int(tmpl.shape[0] * scale))), interpolation=cv2.INTER_AREA)

    if gray.shape[0] < tmpl.shape[0] or gray.shape[1] < tmpl.shape[1]:
        return {
            "matched": False,
            "score": 0.0,
            "error": "template_larger_than_frame",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    if cv2 is not None:
        res = cv2.matchTemplate(gray, tmpl, cv2.TM_CCOEFF_NORMED)
        _min_v, max_v, _min_l, max_l = cv2.minMaxLoc(res)
        score = float(max_v)
        loc = [int(max_l[0]), int(max_l[1])]
    else:
        # Pure-NumPy fallback when OpenCV is absent (e.g. headless CI)
        from numpy.lib.stride_tricks import sliding_window_view  # noqa: PLC0415

        t_f = tmpl.astype(np.float32) - float(tmpl.mean())
        t_norm = float(np.linalg.norm(t_f)) or 1.0
        wins = sliding_window_view(gray.astype(np.float32), tmpl.shape)
        w_zero = wins - wins.mean(axis=(-2, -1), keepdims=True)
        w_norm = np.linalg.norm(w_zero, axis=(-2, -1))
        ncc = np.where(w_norm > 1e-5, (w_zero * t_f).sum(axis=(-2, -1)) / (w_norm * t_norm), 0.0)
        flat_idx = int(np.argmax(ncc))
        iy, ix = divmod(flat_idx, ncc.shape[1])
        score = float(ncc[iy, ix])
        loc = [int(ix), int(iy)]
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "matched": bool(score >= threshold),
        "score": round(score, 4),
        "threshold": float(threshold),
        "loc": loc,
        "latency_ms": round(dt_ms, 2),
    }


@dataclass
class PreActState:
    state_id: str
    predicate: dict[str, Any] = field(default_factory=dict)
    action: Optional[dict[str, Any]] = None
    next_state: Optional[str] = None
    branches: list[dict[str, Any]] = field(default_factory=list)  # [{"when": predicate, "goto": state_id}]

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "state_id": self.state_id,
            "predicate": dict(self.predicate),
        }
        if self.action is not None:
            d["action"] = dict(self.action)
        if self.next_state is not None:
            d["next_state"] = self.next_state
        if self.branches:
            d["branches"] = [dict(b) for b in self.branches]
        return d


@dataclass
class PreActFSM:
    slug: str
    name: str
    goal_pattern: str
    slot_names: list[str]
    start_state: str
    states: dict[str, PreActState]
    examples: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=_now_iso)
    version: int = 1
    source_path: Optional[Path] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "jarvis.preact_fsm.v1",
            "slug": self.slug,
            "name": self.name,
            "goal_pattern": self.goal_pattern,
            "slot_names": list(self.slot_names),
            "examples": list(self.examples),
            "start_state": self.start_state,
            "states": {sid: st.to_dict() for sid, st in self.states.items()},
            "created_at": self.created_at,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, source_path: Optional[Path] = None) -> "PreActFSM":
        states_raw = data.get("states") or {}
        states: dict[str, PreActState] = {}
        for sid, sdata in states_raw.items():
            states[sid] = PreActState(
                state_id=str(sdata.get("state_id") or sid),
                predicate=dict(sdata.get("predicate") or {}),
                action=dict(sdata["action"]) if isinstance(sdata.get("action"), dict) else None,
                next_state=sdata.get("next_state"),
                branches=list(sdata.get("branches") or []),
            )
        return cls(
            slug=str(data.get("slug") or "gui_task"),
            name=str(data.get("name") or data.get("slug") or "GUI Task"),
            goal_pattern=str(data.get("goal_pattern") or ""),
            slot_names=list(data.get("slot_names") or _SLOT_RE.findall(str(data.get("goal_pattern") or ""))),
            start_state=str(data.get("start_state") or next(iter(states.keys()), "s0")),
            states=states,
            examples=list(data.get("examples") or []),
            created_at=str(data.get("created_at") or _now_iso()),
            version=int(data.get("version") or 1),
            source_path=source_path,
        )

    def match_slots(self, goal: str) -> Optional[dict[str, str]]:
        """Generically match a user goal against this FSM's compiled `goal_pattern` template."""
        pat_raw = self.goal_pattern.strip()
        if not pat_raw:
            return None
        # Build regex from literal segments + named `{slot}` groups (zero hardcoded app phrases!)
        parts: list[str] = []
        pos = 0
        for m in _SLOT_RE.finditer(pat_raw):
            parts.append(re.escape(pat_raw[pos : m.start()]))
            slot_name = m.group(1)
            parts.append(f"(?P<{slot_name}>.+?)")
            pos = m.end()
        parts.append(re.escape(pat_raw[pos:]))
        regex = "^" + "".join(parts) + "$"
        match = re.match(regex, str(goal or "").strip(), re.IGNORECASE)
        if not match:
            return None
        return {k: v.strip() for k, v in match.groupdict().items()}


def compile_run_to_fsm(
    slug: str,
    goal_pattern: str,
    run_result: StreamRunResult,
    *,
    name: Optional[str] = None,
    slots: Optional[dict[str, str]] = None,
    state_predicates: Optional[Sequence[dict[str, Any]]] = None,
    state_crops: Optional[dict[int, np.ndarray]] = None,
    fsm_dir: Optional[Path] = None,
    examples: Optional[Sequence[str]] = None,
) -> tuple[PreActFSM, Path]:
    """Compile a verified `StreamRunResult` into `skills/gui_fsm/<slug>.json` + crop PNGs."""
    if not run_result.ok:
        raise ValueError("Cannot compile an unverified/failed StreamRunResult into a PreAct FSM")

    safe_slug = _slugify(slug)
    root = Path(fsm_dir) if fsm_dir else DEFAULT_FSM_DIR
    root.mkdir(parents=True, exist_ok=True)
    crops_dir = root / safe_slug / "crops"
    concrete_slots = dict(slots or {})
    slot_names = list(dict.fromkeys(_SLOT_RE.findall(goal_pattern) + list(concrete_slots.keys())))

    states: dict[str, PreActState] = {}
    records = list(run_result.executed)
    for i, rec in enumerate(records):
        sid = f"s{i}"
        pred: dict[str, Any] = {}
        if state_predicates and i < len(state_predicates) and isinstance(state_predicates[i], dict):
            pred = dict(state_predicates[i])

        if state_crops and i in state_crops and state_crops[i] is not None:
            crops_dir.mkdir(parents=True, exist_ok=True)
            crop_file = crops_dir / f"{sid}.png"
            # Save grayscale VisualSkill crop capped at <= 256 px
            crop_img = crop_for_vision(state_crops[i], pred.get("region_norm"), max_size=256, pad_norm=0.0)
            gray_crop = _to_gray(crop_img)
            _save_gray_png(crop_file, gray_crop)
            pred["visual_crop"] = str(crop_file.relative_to(root)).replace("\\", "/")
            pred.setdefault("visual_threshold", 0.80)

        param_action = _parameterize_slots(rec.action, concrete_slots)
        nxt = f"s{i + 1}" if (i + 1) < len(records) else None
        states[sid] = PreActState(state_id=sid, predicate=pred, action=param_action, next_state=nxt)

    fsm = PreActFSM(
        slug=safe_slug,
        name=name or safe_slug.replace("_", " ").title(),
        goal_pattern=goal_pattern,
        slot_names=slot_names,
        start_state="s0" if records else "",
        states=states,
        examples=list(examples or [run_result.goal]),
    )
    out_path = root / f"{safe_slug}.json"
    out_path.write_text(json.dumps(fsm.to_dict(), indent=2), encoding="utf-8")
    fsm.source_path = out_path
    return fsm, out_path


def evaluate_predicate(
    predicate: dict[str, Any],
    *,
    uia: Optional[UIADeltaTracker] = None,
    vision_bus: Optional[LiveVisionBus] = None,
    fsm_dir: Optional[Path] = None,
    snapshot: Optional[UIASnapshot] = None,
    frame_bgr: Optional[np.ndarray] = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Evaluate a PreAct state's live UIA + optional VisualSkill crop predicate."""
    if not predicate:
        return True, "", {"checked": "empty"}

    details: dict[str, Any] = {}
    root = Path(fsm_dir) if fsm_dir else DEFAULT_FSM_DIR

    # 1. Window title / process match
    want_title = str(predicate.get("window_title_contains") or "").strip().lower()
    want_proc = str(predicate.get("process_name") or "").strip().lower()
    want_ctrl = str(predicate.get("control_name") or "").strip().lower()

    if want_title or want_proc or want_ctrl:
        if snapshot is not None:
            fg_title, fg_proc = snapshot.title, snapshot.process_name
            snap = snapshot
        else:
            _hwnd, fg_title, fg_proc = get_foreground_window_info()
            snap = None
        details["fg_title"] = fg_title
        details["fg_proc"] = fg_proc
        if want_title and want_title not in fg_title.lower():
            return False, f"window_title_mismatch: expected '{want_title}' in '{fg_title}'", details
        if want_proc and want_proc not in fg_proc.lower():
            return False, f"process_mismatch: expected '{want_proc}' got '{fg_proc}'", details
        if want_ctrl:
            if snap is None and uia is not None:
                snap = uia.snapshot_foreground()
            names = [c.name.lower() for c in (snap.controls if snap else [])]
            if not any(want_ctrl in n for n in names):
                return False, f"control_missing: '{want_ctrl}'", details

    # 2. Optional VisualSkill reference PNG crop match (<15 ms)
    crop_rel = predicate.get("visual_crop")
    if crop_rel:
        crop_path = Path(crop_rel) if Path(crop_rel).is_absolute() else (root / str(crop_rel))
        frame = frame_bgr
        if frame is None and vision_bus is not None:
            pkt = vision_bus.capture_once()
            if pkt.redacted:
                return False, f"privacy_blinder_redacted:{pkt.redacted_reason}", details
            frame = pkt.frame
        if frame is None:
            return False, "visual_frame_unavailable", details
        reg = predicate.get("region_norm")
        reg_tuple = tuple(reg) if isinstance(reg, (list, tuple)) and len(reg) == 4 else None
        mv = match_visual_crop(
            frame,
            crop_path,
            region_norm=reg_tuple,
            threshold=float(predicate.get("visual_threshold", 0.80)),
        )
        details["visual_match"] = mv
        if not mv.get("matched"):
            return False, f"visual_crop_mismatch(score={mv.get('score')}, thr={mv.get('threshold')})", details

    return True, "", details


class PreActStore:
    """Loads and matches compiled PreAct FSMs under `skills/gui_fsm/`."""

    def __init__(self, fsm_dir: Optional[Path] = None) -> None:
        self.fsm_dir = Path(fsm_dir) if fsm_dir else DEFAULT_FSM_DIR
        self._cache: dict[str, tuple[float, PreActFSM]] = {}

    def list_fsms(self) -> list[PreActFSM]:
        if not self.fsm_dir.is_dir():
            return []
        found: list[PreActFSM] = []
        seen: set[str] = set()
        for path in sorted(self.fsm_dir.glob("*.json")):
            seen.add(path.stem)
            try:
                mtime = path.stat().st_mtime
                cached = self._cache.get(path.stem)
                if cached and cached[0] == mtime:
                    found.append(cached[1])
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                fsm = PreActFSM.from_dict(data, source_path=path)
                self._cache[path.stem] = (mtime, fsm)
                found.append(fsm)
            except Exception:  # noqa: BLE001
                continue
        for stale in list(self._cache.keys()):
            if stale not in seen:
                self._cache.pop(stale, None)
        return found

    def match_goal(self, goal: str) -> Optional[tuple[PreActFSM, dict[str, str]]]:
        """Find a compiled FSM whose parameterized `goal_pattern` matches `goal` (0 LLM calls)."""
        for fsm in self.list_fsms():
            slots = fsm.match_slots(goal)
            if slots is not None:
                return fsm, slots
        return None


class PreActReplayer:
    """Zero-LLM verified state-machine replayer with automatic streaming fallback."""

    def __init__(
        self,
        *,
        executor: Optional[HyperdriveStreamExecutor] = None,
        store: Optional[PreActStore] = None,
        critic: Any = None,
        max_steps: int = 32,
    ) -> None:
        self.executor = executor or HyperdriveStreamExecutor()
        self.store = store or PreActStore()
        self.critic = critic
        self.max_steps = max(1, int(max_steps))

    def _record_gui_failure(
        self,
        *,
        fsm: PreActFSM,
        state: PreActState,
        reason: str,
        prev_snap: Optional[UIASnapshot],
        curr_snap: Optional[UIASnapshot],
        frame_bgr: Optional[np.ndarray],
    ) -> None:
        if self.critic is None or not hasattr(self.critic, "log_gui_failure"):
            return
        delta_txt = compute_uia_delta(prev_snap, curr_snap).format_compact(wrap_ring3=False) if curr_snap else ""
        crop_path = ""
        if frame_bgr is not None:
            try:
                fail_dir = self.store.fsm_dir / "_harvest_failures"
                fail_dir.mkdir(parents=True, exist_ok=True)
                out_p = fail_dir / f"{fsm.slug}_{state.state_id}_{int(time.time() * 1000)}.png"
                small = crop_for_vision(frame_bgr, state.predicate.get("region_norm"), max_size=320)
                _save_gray_png(out_p, _to_gray(small))
                crop_path = str(out_p)
            except Exception:  # noqa: BLE001
                crop_path = ""
        try:
            self.critic.log_gui_failure(
                fsm_slug=fsm.slug,
                state_id=state.state_id,
                predicate=state.predicate,
                reason=reason,
                uia_delta=delta_txt,
                failure_crop_path=crop_path,
            )
        except Exception:  # noqa: BLE001
            pass

    def replay(
        self,
        fsm: PreActFSM,
        slots: Optional[dict[str, str]] = None,
        *,
        goal: str = "",
        fallback_to_stream: bool = True,
        snapshot_fn: Optional[Callable[[], UIASnapshot]] = None,
        frame_fn: Optional[Callable[[], Optional[np.ndarray]]] = None,
    ) -> dict[str, Any]:
        """Replay a compiled FSM checking every predicate with 0 LLM calls."""
        t0 = time.monotonic()
        bind_slots = dict(slots or {})
        state_id = fsm.start_state
        steps_executed: list[dict[str, Any]] = []
        prev_snap: Optional[UIASnapshot] = None
        visited_count = 0

        while state_id and visited_count < self.max_steps:
            state = fsm.states.get(state_id)
            if state is None:
                break
            visited_count += 1

            snap = snapshot_fn() if snapshot_fn is not None else None
            frame = frame_fn() if frame_fn is not None else None
            ok_pred, pred_err, pred_detail = evaluate_predicate(
                state.predicate,
                uia=self.executor.uia,
                vision_bus=self.executor.vision_bus,
                fsm_dir=self.store.fsm_dir,
                snapshot=snap,
                frame_bgr=frame,
            )
            if not ok_pred:
                self._record_gui_failure(
                    fsm=fsm,
                    state=state,
                    reason=pred_err,
                    prev_snap=prev_snap,
                    curr_snap=snap,
                    frame_bgr=frame,
                )
                if fallback_to_stream and goal:
                    fb = self.executor.run_stream_goal(goal)
                    return {
                        "ok": fb.ok,
                        "mode": "fallback_stream",
                        "fsm_slug": fsm.slug,
                        "failed_state": state_id,
                        "mismatch_reason": pred_err,
                        "llm_calls": fb.turns,
                        "steps_before_fallback": len(steps_executed),
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                        "stream_result": fb.to_dict(),
                    }
                return {
                    "ok": False,
                    "mode": "preact_mismatch",
                    "fsm_slug": fsm.slug,
                    "failed_state": state_id,
                    "mismatch_reason": pred_err,
                    "predicate_detail": pred_detail,
                    "llm_calls": 0,
                    "steps_executed": steps_executed,
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                }

            # Evaluate conditional branches before default action
            branched = False
            for br in state.branches:
                b_ok, _b_err, _b_det = evaluate_predicate(
                    br.get("when") or {},
                    uia=self.executor.uia,
                    vision_bus=self.executor.vision_bus,
                    fsm_dir=self.store.fsm_dir,
                    snapshot=snap,
                    frame_bgr=frame,
                )
                if b_ok and br.get("goto"):
                    state_id = str(br["goto"])
                    branched = True
                    break
            if branched:
                prev_snap = snap
                continue

            if state.action is not None:
                bound_action = _substitute_slots(state.action, bind_slots)
                act_res, route = self.executor.execute_action(bound_action)
                steps_executed.append(
                    {
                        "state_id": state_id,
                        "action": bound_action,
                        "route": route,
                        "ok": bool(act_res.get("ok")),
                        "result": act_res,
                    }
                )
                if not act_res.get("ok"):
                    self._record_gui_failure(
                        fsm=fsm,
                        state=state,
                        reason=str(act_res.get("error") or "action_failed"),
                        prev_snap=prev_snap,
                        curr_snap=snap,
                        frame_bgr=frame,
                    )
                    if fallback_to_stream and goal:
                        fb = self.executor.run_stream_goal(goal)
                        return {
                            "ok": fb.ok,
                            "mode": "fallback_stream",
                            "fsm_slug": fsm.slug,
                            "failed_state": state_id,
                            "mismatch_reason": str(act_res.get("error") or "action_failed"),
                            "llm_calls": fb.turns,
                            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                        }
                    return {
                        "ok": False,
                        "mode": "preact_action_error",
                        "fsm_slug": fsm.slug,
                        "failed_state": state_id,
                        "error": str(act_res.get("error") or "action_failed"),
                        "llm_calls": 0,
                        "steps_executed": steps_executed,
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                    }
                if bound_action.get("op") in ("launch", "focus"):
                    time.sleep(0.08)

            prev_snap = snap
            state_id = state.next_state or ""

        return {
            "ok": True,
            "mode": "preact_replay",
            "fsm_slug": fsm.slug,
            "slots": bind_slots,
            "llm_calls": 0,
            "steps_executed": steps_executed,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        }
