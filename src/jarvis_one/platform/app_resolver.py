"""Dynamic Windows 11 AppResolver (zero hardcoded app dictionaries).

Indexes 4 live Windows sources on demand (cached in memory, auto-refreshed on miss):
  1. Registry `HKLM` & `HKCU\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths`
  2. Start Menu `.lnk` shortcuts (`%ProgramData%` and `%AppData%`)
  3. UWP / Store / MSIX apps via `Get-StartApps` (`explorer.exe shell:AppsFolder\\<AppID>`)
  4. `PATH` executables (`shutil.which`)

Strips conversational noise words (`open`, `launch`, `browser`, `web`, `app`, etc.)
and ranks candidates via exact match -> prefix match -> token overlap -> fuzzy
similarity (`>= 0.72`).
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .paths import DATA_DIR, REPO_ROOT

_NOISE_WORDS = frozenset(
    {
        "open", "launch", "start", "fire", "up", "run", "my", "the", "a", "an",
        "app", "application", "browser", "web", "program", "software", "windows",
        "win", "desktop", "please", "me", "for", "can", "you",
    }
)
_APP_EXTENSIONS = (".exe", ".lnk", ".cmd", ".bat", ".com", ".msc", ".appx", ".msix")
_WORD_RE = re.compile(r"[a-z0-9]+")
_CACHE_PATH = DATA_DIR / "cache" / "app_index.json"


@dataclass(frozen=True)
class ResolvedApp:
    name: str
    target: str
    kind: str       # exe | lnk | uwp | path
    source: str     # registry | start_menu | uwp | path
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "target": self.target,
            "kind": self.kind,
            "source": self.source,
            "score": round(self.score, 4),
        }


def _strip_app_ext(value: str) -> str:
    s = str(value or "").strip().strip('"')
    low = s.lower()
    for ext in _APP_EXTENSIONS:
        if low.endswith(ext) and len(s) > len(ext):
            return s[: -len(ext)].strip()
    return s


def normalize_app_query(query: str) -> tuple[str, list[str]]:
    cleaned = _strip_app_ext(query)
    raw_words = _WORD_RE.findall(cleaned.lower())
    filtered = [w for w in raw_words if w not in _NOISE_WORDS]
    words = filtered or raw_words
    return " ".join(words).strip(), words


def _norm_name(name: str) -> str:
    return " ".join(_WORD_RE.findall(str(name or "").lower())).strip()


class AppResolver:
    """Cached multi-source dynamic application resolver for Windows 11."""

    def __init__(self, *, cache_ttl_seconds: float = 86400.0, cache_path: Optional[Path] = _CACHE_PATH) -> None:
        self.cache_ttl_seconds = float(cache_ttl_seconds)
        self.cache_path = cache_path
        self._lock = threading.Lock()
        self._entries: list[ResolvedApp] = []
        self._indexed_at: float = 0.0

    def _load_disk_cache(self) -> bool:
        if self.cache_path is None or not self.cache_path.is_file():
            return False
        try:
            age = time.time() - self.cache_path.stat().st_mtime
            if age > self.cache_ttl_seconds:
                return False
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(data, list) or not data:
                return False
            loaded = [
                ResolvedApp(
                    name=str(row["name"]),
                    target=str(row["target"]),
                    kind=str(row.get("kind") or "exe"),
                    source=str(row.get("source") or "cache"),
                )
                for row in data
                if isinstance(row, dict) and row.get("name") and row.get("target")
            ]
            if not loaded:
                return False
            self._entries = loaded
            self._indexed_at = time.monotonic() - max(0.0, age)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _save_disk_cache(self, entries: list[ResolvedApp]) -> None:
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            rows = [{"name": e.name, "target": e.target, "kind": e.kind, "source": e.source} for e in entries]
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)
        except Exception:  # noqa: BLE001
            pass

    def _scan_windows_apps_aliases(self) -> list[ResolvedApp]:
        out: list[ResolvedApp] = []
        if sys.platform != "win32":
            return out
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if not local_app_data:
            return out
        alias_dir = Path(local_app_data) / "Microsoft" / "WindowsApps"
        if not alias_dir.is_dir():
            return out
        try:
            for item in alias_dir.glob("*.exe"):
                stem = item.stem.strip()
                if stem and not stem.lower().startswith("python"):
                    out.append(ResolvedApp(name=stem, target=str(item), kind="path", source="path"))
        except OSError:
            pass
        return out

    def _scan_registry_app_paths(self) -> list[ResolvedApp]:
        out: list[ResolvedApp] = []
        if sys.platform != "win32":
            return out
        try:
            import winreg  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            return out
        sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, sub) as key:
                    count = winreg.QueryInfoKey(key)[0]
                    for i in range(count):
                        try:
                            name = winreg.EnumKey(key, i)
                            with winreg.OpenKey(key, name) as app_key:
                                val, _ = winreg.QueryValueEx(app_key, "")
                            exe = str(val or "").strip().strip('"')
                            if exe and Path(exe).exists():
                                stem = Path(name).stem
                                out.append(ResolvedApp(name=stem, target=exe, kind="exe", source="registry"))
                        except OSError:
                            continue
            except OSError:
                continue
        return out

    def _scan_start_menu(self) -> list[ResolvedApp]:
        out: list[ResolvedApp] = []
        if sys.platform != "win32":
            return out
        roots = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
            Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        ]
        for root in roots:
            if not str(root) or not root.is_dir():
                continue
            try:
                for lnk in root.rglob("*.lnk"):
                    stem = lnk.stem.strip()
                    low = stem.lower()
                    if any(skip in low for skip in ("uninstall", "readme", "help", "documentation", "manual")):
                        continue
                    out.append(ResolvedApp(name=stem, target=str(lnk), kind="lnk", source="start_menu"))
            except OSError:
                continue
        return out

    def _scan_uwp_start_apps(self) -> list[ResolvedApp]:
        out: list[ResolvedApp] = []
        if sys.platform != "win32":
            return out
        local_pwsh = REPO_ROOT / "artifacts" / "tools" / "pwsh" / "pwsh.exe"
        shell_exe = (
            shutil.which("pwsh")
            or (str(local_pwsh) if local_pwsh.is_file() else None)
            or shutil.which("powershell.exe")
            or "powershell.exe"
        )
        try:
            proc = subprocess.run(
                [shell_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return out
            data = json.loads(proc.stdout)
            rows = data if isinstance(data, list) else [data]
            for r in rows:
                if not isinstance(r, dict):
                    continue
                name = str(r.get("Name") or "").strip()
                app_id = str(r.get("AppID") or "").strip()
                if not name or not app_id:
                    continue
                out.append(
                    ResolvedApp(
                        name=name,
                        target=f"shell:AppsFolder\\{app_id}",
                        kind="uwp",
                        source="uwp",
                    )
                )
        except Exception:  # noqa: BLE001
            return out
        return out

    def refresh(self) -> int:
        with self._lock:
            uwp = self._scan_uwp_start_apps()
            entries: list[ResolvedApp] = []
            entries.extend(self._scan_registry_app_paths())
            entries.extend(self._scan_start_menu())
            entries.extend(uwp)
            entries.extend(self._scan_windows_apps_aliases())
            # Preserve prior UWP entries if Get-StartApps transiently timed out
            if not uwp and self._entries:
                entries.extend(e for e in self._entries if e.source == "uwp")
            self._entries = entries
            self._indexed_at = time.monotonic()
            if entries and uwp:
                self._save_disk_cache(entries)
            return len(entries)

    def _ensure_index(self, *, force: bool = False) -> list[ResolvedApp]:
        if not force and not self._entries:
            with self._lock:
                if not self._entries:
                    self._load_disk_cache()
        age = time.monotonic() - self._indexed_at
        if not self._entries or (age > self.cache_ttl_seconds) or (force and age > 60.0):
            self.refresh()
        return list(self._entries)

    def _score(self, q_norm: str, q_tokens: list[str], entry: ResolvedApp) -> float:
        e_norm = _norm_name(entry.name)
        if not e_norm or not q_norm:
            return 0.0
        # Slight preference for real exe/uwp over generic lnk on ties
        src_bonus = 0.03 if entry.source == "registry" else (0.02 if entry.source == "uwp" else 0.0)
        if e_norm == q_norm:
            return 1.0 + src_bonus
        e_tokens = e_norm.split()
        if e_tokens and e_tokens[0] == q_norm:
            return 0.94 + src_bonus
        if e_norm.startswith(q_norm):
            return 0.90 + src_bonus
        q_set = set(q_tokens)
        e_set = set(e_tokens)
        if q_set and q_set.issubset(e_set):
            overlap_ratio = len(q_set) / max(1, len(e_set))
            return 0.80 + 0.10 * overlap_ratio + src_bonus
        # Substring inside token (e.g. "paint" -> "mspaint", "calc" -> "calculator")
        if len(q_norm) >= 4 and any(q_norm in tok for tok in e_tokens):
            return 0.86 + src_bonus
        ratio = difflib.SequenceMatcher(None, q_norm, e_norm).ratio()
        if e_tokens:
            ratio = max(ratio, max(difflib.SequenceMatcher(None, q_norm, tok).ratio() for tok in e_tokens))
        # Guard against unrelated fuzzy collisions like "paint" vs "Print Management" (0.80)
        return ratio if ratio >= 0.85 else 0.0

    def resolve(self, query: str, *, min_score: float = 0.72) -> Optional[ResolvedApp]:
        raw = str(query or "").strip().strip('"')
        if raw and " " not in raw and "/" not in raw and "\\" not in raw:
            direct_hit = shutil.which(raw) or shutil.which(f"{_strip_app_ext(raw)}.exe")
            if direct_hit:
                return ResolvedApp(
                    name=_strip_app_ext(raw),
                    target=direct_hit,
                    kind="path",
                    source="path",
                    score=1.0,
                )

        q_norm, q_tokens = normalize_app_query(raw)
        if not q_norm:
            return None

        # Fast check against PATH for exact single-word CLI binaries (e.g. "notepad", "calc", "wt")
        if len(q_tokens) == 1:
            which_hit = shutil.which(q_tokens[0]) or shutil.which(f"{q_tokens[0]}.exe")
            if which_hit:
                return ResolvedApp(name=q_tokens[0], target=which_hit, kind="path", source="path", score=1.0)

        for attempt in range(2):
            entries = self._ensure_index(force=(attempt == 1))
            best: Optional[ResolvedApp] = None
            best_score = 0.0
            for entry in entries:
                s = self._score(q_norm, q_tokens, entry)
                if s > best_score:
                    best_score = s
                    best = entry
            if best is not None and best_score >= min_score:
                return ResolvedApp(
                    name=best.name,
                    target=best.target,
                    kind=best.kind,
                    source=best.source,
                    score=min(1.0, best_score),
                )
        return None


_DEFAULT_RESOLVER: Optional[AppResolver] = None


def get_app_resolver() -> AppResolver:
    global _DEFAULT_RESOLVER
    if _DEFAULT_RESOLVER is None:
        _DEFAULT_RESOLVER = AppResolver()
    return _DEFAULT_RESOLVER
