"""
Scope policy for security tooling.

The policy is a deny-by-default allowlist of hosts. It is intentionally boring
and explicit: security plugins must be able to answer "is this target in
scope?" with a deterministic yes/no and a reason, before any network request is
made.

Config format (`configs/security_scope.yaml`):

    version: 1
    allowed_hosts:
      - localhost
      - 127.0.0.1
      - "*.lab.example.test"
    allowed_schemes: [http, https]
    allow_private_networks: true
    allow_active: false
    require_approval: true
"""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import urlsplit

_URL_RE = re.compile(r"https?://[^\s\"'<>,;]+", re.IGNORECASE)

import yaml

logger = logging.getLogger("jarvis_one.platform.security_scope")

DEFAULT_SCOPE_FILENAME = "security_scope.yaml"
_TARGET_KEYS = frozenset(
    {
        "url",
        "urls",
        "uri",
        "target",
        "target_url",
        "targeturl",
        "host",
        "hostname",
        "domain",
        "endpoint",
        "base_url",
        "baseurl",
    }
)

# ── bare-value heuristic for non-target keys ─────────────────────────────
# A whole string value under ANY key is treated as a host/URL target (and so
# gets a ScopeDecision) only when it confidently looks like one:
#   * ``scheme://host...`` (any valid scheme token of length >= 2), or
#   * ``//host...`` (scheme-relative) with a confident host part, or
#   * bare ``host[:port][/path][?query]`` whose host part is a valid IPv4/IPv6
#     literal, ``localhost``/``*.localhost``, or a dotted DNS name with valid
#     labels and an alphabetic TLD of length >= 2.
# Everything else yields no decision: prose (whitespace anywhere), e-mail
# shaped values (``@`` without a scheme), file paths (leading ``/``, ``.`` or
# ``~``; drive ``C:...``; any backslash), single words, version/decimal
# numbers (numeric final label), and names with characters outside DNS
# labels (``_``, leading ``-``, ...). A purely bare ``name.<ext>`` token
# whose final label is a common file extension (e.g. ``report.pdf``) is
# treated as a filename, not a host, unless a scheme, port or path
# disambiguates it (``evil.pdf:8443`` / ``evil.pdf/x`` are still flagged).
# See tests/unit/test_security_scope_scan.py for the adversarial/benign
# corpora that pin this heuristic down.
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*$")
_FILE_EXTENSIONS = frozenset(
    {
        "7z", "a", "avi", "bak", "bash", "bin", "bmp", "bz2", "c", "cfg",
        "class", "conf", "cpp", "crt", "css", "csv", "dat", "db", "deb",
        "dll", "dmg", "doc", "docx", "elf", "env", "exe", "flac", "gif",
        "go", "gz", "h", "hpp", "htm", "html", "ico", "ini", "iso", "jar",
        "java", "jpeg", "jpg", "js", "json", "jsx", "key", "log", "md",
        "mkv", "mjs", "mov", "mp3", "mp4", "o", "ogg", "pdf", "pem", "png",
        "ppt", "pptx", "py", "pyc", "rar", "rb", "rs", "rst", "sh", "so",
        "sql", "sqlite", "svg", "tar", "temp", "text", "tif", "tiff", "tmp",
        "ts", "tsx", "txt", "wav", "webm", "webp", "xls", "xlsx", "xml",
        "xz", "yaml", "yml", "zip", "zsh",
    }
)
_MAX_SCAN_DEPTH = 32


def _normalize_host(host: str) -> str:
    """Lowercase a host, strip brackets and an optional numeric port."""
    value = (host or "").strip().lower().rstrip(".")
    if value.startswith("[") and "]" in value:
        end = value.index("]")
        rest = value[end + 1 :]
        if not rest or (rest.startswith(":") and rest[1:].isdigit()):
            return value[1:end]
        # Malformed bracketed host ("[::1]junk"): keep as-is so it cannot
        # accidentally match an allowlisted literal such as "::1".
        return value
    if value.count(":") == 1:
        candidate, port = value.rsplit(":", 1)
        if port.isdigit():
            return candidate.rstrip(".")
    return value


@dataclass(frozen=True)
class ScopeDecision:
    in_scope: bool
    reason: str
    host: Optional[str] = None
    scheme: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "in_scope": self.in_scope,
            "reason": self.reason,
            "host": self.host,
            "scheme": self.scheme,
        }


@dataclass
class ScopePolicy:
    allowed_hosts: list[str] = field(default_factory=list)
    allowed_schemes: list[str] = field(default_factory=lambda: ["http", "https"])
    allow_private_networks: bool = True
    allow_active: bool = False
    require_approval: bool = True
    version: int = 1
    source: Optional[str] = None
    load_error: Optional[str] = None

    # ── construction ───────────────────────────────────────────────────────

    @classmethod
    def from_file(cls, path: str | Path) -> "ScopePolicy":
        location = Path(path)
        if not location.exists():
            policy = cls(source=str(location))
            policy.load_error = f"scope file not found: {location}"
            return policy
        try:
            payload = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001
            policy = cls(source=str(location))
            policy.load_error = f"could not read scope file: {exc}"
            return policy
        if not isinstance(payload, Mapping):
            policy = cls(source=str(location))
            policy.load_error = "scope file must contain a mapping"
            return policy
        return cls.from_mapping(payload, source=str(location))

    @classmethod
    def from_mapping(
        cls, payload: Mapping[str, Any], *, source: Optional[str] = None
    ) -> "ScopePolicy":
        hosts = payload.get("allowed_hosts") or []
        if isinstance(hosts, str):
            hosts = [hosts]
        schemes = payload.get("allowed_schemes") or ["http", "https"]
        if isinstance(schemes, str):
            schemes = [schemes]
        def _norm_entry(raw: Any) -> str:
            text = str(raw).strip()
            if text.lower().startswith("*."):
                return "*." + _normalize_host(text[2:])
            return _normalize_host(text)

        return cls(
            allowed_hosts=[_norm_entry(h) for h in hosts if str(h).strip()],
            allowed_schemes=[str(s).strip().lower() for s in schemes if str(s).strip()],
            allow_private_networks=bool(payload.get("allow_private_networks", True)),
            allow_active=bool(payload.get("allow_active", False)),
            require_approval=bool(payload.get("require_approval", True)),
            version=int(payload.get("version", 1) or 1),
            source=source,
        )

    # ── matching ───────────────────────────────────────────────────────────

    def _host_allowed(self, host: str) -> bool:
        host = _normalize_host(host)
        if not host:
            return False
        for pattern in self.allowed_hosts:
            pattern = str(pattern).strip()
            if pattern.startswith("*."):
                base = _normalize_host(pattern[2:])
                # "*.example.test" matches subdomains but not the apex.
                if base and host.endswith("." + base):
                    return True
                continue
            if _normalize_host(pattern) == host:
                return True
        return False

    @staticmethod
    def _is_private(host: str) -> bool:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return host == "localhost" or host.endswith(".localhost")
        return address.is_private or address.is_loopback or address.is_link_local

    def check_host(self, host: str, *, scheme: str = "https") -> ScopeDecision:
        host = _normalize_host(host)
        scheme = (scheme or "https").strip().lower()
        if not host:
            return ScopeDecision(False, "no host supplied")
        if scheme not in self.allowed_schemes:
            return ScopeDecision(
                False,
                f"scheme {scheme!r} is not allowed (allowed: {', '.join(self.allowed_schemes)})",
                host=host,
                scheme=scheme,
            )
        if not self._host_allowed(host):
            return ScopeDecision(
                False,
                f"host {host!r} is not in the scope allowlist",
                host=host,
                scheme=scheme,
            )
        if not self.allow_private_networks and self._is_private(host):
            return ScopeDecision(
                False,
                f"private/loopback host {host!r} is blocked by policy",
                host=host,
                scheme=scheme,
            )
        return ScopeDecision(True, "host is in scope", host=host, scheme=scheme)

    def check_url(self, url: str) -> ScopeDecision:
        raw = (url or "").strip()
        if not raw:
            return ScopeDecision(False, "no URL supplied")
        if "://" not in raw:
            # Bare hosts are interpreted as HTTPS for scope checking.
            return self.check_host(raw, scheme="https")
        try:
            parts = urlsplit(raw)
            hostname = parts.hostname
        except ValueError as exc:
            return ScopeDecision(False, f"malformed URL: {exc}")
        if not hostname:
            return ScopeDecision(False, "URL has no hostname")
        return self.check_host(hostname, scheme=parts.scheme or "https")

    def check_text(self, value: str) -> Optional[ScopeDecision]:
        """Check a string that may be a URL or bare host; None if it is neither."""
        candidate = (value or "").strip()
        if not candidate:
            return None
        if "://" in candidate:
            return self.check_url(candidate)
        if " " in candidate or len(candidate) > 255:
            return None
        if "." in candidate or candidate in {"localhost"}:
            return self.check_host(candidate)
        return None

    def scan_arguments(self, arguments: Any) -> list[ScopeDecision]:
        """Return scope decisions for every URL/host-looking value in a payload."""
        decisions: list[ScopeDecision] = []
        self._scan(arguments, decisions)
        # De-duplicate while preserving order.
        seen: set[tuple[Optional[str], Optional[str], bool]] = set()
        unique: list[ScopeDecision] = []
        for decision in decisions:
            key = (decision.host, decision.scheme, decision.in_scope)
            if key in seen:
                continue
            seen.add(key)
            unique.append(decision)
        return unique

    @staticmethod
    def _is_confident_host(host: str, *, allow_file_extension: bool) -> bool:
        """True iff ``host`` confidently looks like an IP literal or DNS name.

        ``allow_file_extension`` is False for a purely bare token (no scheme,
        port or path), where ``report.pdf`` is more likely a filename than a
        host; callers that already have a port/path/scheme pass True.
        """
        normalized = _normalize_host(host)
        if not normalized or len(normalized) > 253:
            return False
        try:
            ipaddress.ip_address(normalized)
            return True
        except ValueError:
            pass
        if normalized == "localhost" or normalized.endswith(".localhost"):
            return True
        if "." not in normalized:
            return False
        labels = normalized.split(".")
        if any(not _HOST_LABEL_RE.match(label) for label in labels):
            return False
        tld = labels[-1]
        if len(tld) < 2 or not tld.isalpha():
            return False
        return allow_file_extension or tld not in _FILE_EXTENSIONS

    def _confident_value_decision(self, value: str) -> Optional[ScopeDecision]:
        """Scope decision for a whole string value, or None if not host-like.

        Implements the bare-value heuristic documented at ``_FILE_EXTENSIONS``.
        Target-like keys keep the looser ``check_text`` path in ``_scan``; this
        is the stricter path applied to string values under any other key.
        """
        candidate = (value or "").strip()
        if not candidate or any(ch.isspace() for ch in candidate):
            return None  # prose / free text (URL regex handles embedded URLs)
        if "\\" in candidate:
            return None  # Windows paths, regex patterns, escapes
        if "://" in candidate:
            scheme = candidate.split("://", 1)[0].lower()
            if len(scheme) < 2 or not _SCHEME_RE.match(scheme):
                return None
            return self.check_url(candidate)
        if candidate.startswith("//"):
            # Scheme-relative URL. urlsplit strips userinfo/port/brackets;
            # only flag confident host shapes ("//intranet/share" is not one).
            decision = self.check_url("https:" + candidate)
            if decision.host is not None and self._is_confident_host(
                decision.host, allow_file_extension=True
            ):
                return decision
            return None
        if "@" in candidate:
            return None  # e-mail / bare userinfo is ambiguous; not a host value
        if candidate[0] in "/.~":
            return None  # absolute/relative/home file paths
        if (
            len(candidate) >= 2
            and candidate[1] == ":"
            and candidate[0].isalpha()
            and (len(candidate) == 2 or candidate[2] == "/")
        ):
            return None  # Windows drive path ("C:", "C:/...")
        hostpart = re.split(r"[/?#]", candidate, maxsplit=1)[0]
        if not hostpart:
            return None
        has_path = len(hostpart) < len(candidate)
        if hostpart.startswith("["):
            match = re.fullmatch(r"\[([^\]]+)\](?::(\d{1,5}))?", hostpart)
            if not match:
                return None
            try:
                ipaddress.IPv6Address(match.group(1))
            except ValueError:
                return None
            return self.check_host(match.group(1))
        if hostpart.count(":") >= 2:
            # Bare IPv6 literal; a port cannot be disambiguated in this form.
            try:
                ipaddress.IPv6Address(hostpart)
            except ValueError:
                return None
            return self.check_host(hostpart)
        host = hostpart
        has_port = False
        if ":" in hostpart:
            host, port = hostpart.rsplit(":", 1)
            if not port.isdigit() or len(port) > 5:
                return None
            has_port = True
        if not self._is_confident_host(
            host, allow_file_extension=has_port or has_path
        ):
            return None
        return self.check_host(host)

    def _scan(self, value: Any, out: list[ScopeDecision], depth: int = 0) -> None:
        if depth > _MAX_SCAN_DEPTH:
            return  # cyclic / pathological nesting: stop rather than recurse forever
        if isinstance(value, Mapping):
            for key, item in value.items():
                if str(key).strip().lower() in _TARGET_KEYS:
                    if isinstance(item, str):
                        decision = self.check_text(item)
                        if decision is not None:
                            out.append(decision)
                    elif isinstance(item, Iterable) and not isinstance(item, (bytes, Mapping)):
                        for entry in item:
                            if isinstance(entry, str):
                                decision = self.check_text(entry)
                                if decision is not None:
                                    out.append(decision)
                self._scan(item, out, depth + 1)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                self._scan(item, out, depth + 1)
        elif isinstance(value, str):
            # Any-key bare hosts/URLs (e.g. {"callback": "evil.com"}), then
            # absolute URLs embedded in free text / raw request bodies.
            decision = self._confident_value_decision(value)
            if decision is not None:
                out.append(decision)
            for candidate in _URL_RE.findall(value):
                out.append(self.check_url(candidate))

    # ── introspection ──────────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "allowed_hosts": list(self.allowed_hosts),
            "allowed_schemes": list(self.allowed_schemes),
            "allow_private_networks": self.allow_private_networks,
            "allow_active": self.allow_active,
            "require_approval": self.require_approval,
            "source": self.source,
            "load_error": self.load_error,
            "entries": len(self.allowed_hosts),
        }
