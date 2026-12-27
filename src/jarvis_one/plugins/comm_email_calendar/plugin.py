"""Real-world Email (IMAP/SMTP) and Calendar (CalDAV / local .ics) plugin.

Pure Python stdlib implementation (`imaplib`, `smtplib`, `email`, `ssl`,
`urllib.request`, `xml.etree.ElementTree`) with zero extra mandatory pip
dependencies.

Honesty contract:
- Never fabricates emails, calendar events, or availability.
- If required environment variables (`JARVIS_IMAP_HOST`, `JARVIS_SMTP_HOST`,
  `JARVIS_EMAIL_USER`, `JARVIS_EMAIL_PASSWORD`, `JARVIS_CALDAV_URL`,
  `JARVIS_CALENDAR_ICS_PATH`) are absent, `health()` and the affected tools
  return `{"available": False, "reason": ..., "missing": [...]}`.
- Credentials are never logged or returned in status/health payloads.
"""

from __future__ import annotations

import asyncio
import base64
import email
import email.header
import email.message
import email.utils
import imaplib
import logging
import os
import re
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from jarvis_one.platform.paths import DATA_DIR, REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.comm_email_calendar")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "require_approval": False,
    "imap_port": 993,
    "smtp_port": 587,
    "timeout_seconds": 15.0,
    "max_response_bytes": 2 * 1024 * 1024,
}

_CONTROL_RE = re.compile(r"[\r\n\x00]")
_WHITESPACE_RE = re.compile(r"\s")
_XML_UNSAFE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_ICS_DT_BASIC_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})(Z)?)?$")
_UID_SAFE_RE = re.compile(r"[^A-Za-z0-9._@-]")
_DRAFT_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")

_TRIAGE_URGENT_RE = re.compile(
    r"\b(urgent|asap|critical|outage|sev\s?[01]|p[01]|security\s+alert|breach|fraud|"
    r"unauthorized|overdue|final\s+notice|suspended|deadline\s+today|emergency|"
    r"incident|server\s+down|production\s+down|immediate\s+action)\b",
    re.IGNORECASE,
)
_TRIAGE_NEWSLETTER_RE = re.compile(
    r"\b(unsubscribe|newsletter|weekly\s+(?:digest|roundup|update)|daily\s+digest|"
    r"mailing\s+list|view\s+in\s+browser|list-unsubscribe|marketing|promotion|"
    r"special\s+offer|webinar|edition\s+#?\d+|%\s+off|sale\s+ends)\b",
    re.IGNORECASE,
)
_TRIAGE_NOREPLY_RE = re.compile(r"(no[\s._-]?reply|newsletter|digest|marketing|mailer)", re.IGNORECASE)
_TRIAGE_ACTION_RE = re.compile(
    r"\b(please\s+(?:review|approve|confirm|reply|send|update|sign|complete|respond|check)|"
    r"action\s+required|follow[\s\-]?up|can\s+you|could\s+you|would\s+you|"
    r"approval|invoice|payment\s+due|meeting|invite|rsvp|schedule|interview|"
    r"deadline|due\s+(?:by|on|tomorrow|friday|next)|proposal|contract|"
    r"pull\s+request|pr\s+#?\d+|ticket|task\s+assigned|review\s+requested)\b",
    re.IGNORECASE,
)
_TRIAGE_RANK: dict[str, int] = {"urgent": 1, "action": 2, "low": 3, "newsletter": 4}


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def classify_email_message(message: dict[str, Any]) -> dict[str, Any]:
    """Deterministically classify an email message into urgent/action/newsletter/low."""
    subject = str(message.get("subject") or "")
    sender = str(message.get("from") or "")
    snippet = str(message.get("snippet") or message.get("body") or "")
    list_unsub = str(message.get("list_unsubscribe") or "")
    combined = f"{subject}\n{snippet}\n{list_unsub}"

    if _TRIAGE_URGENT_RE.search(combined):
        category = "urgent"
        reason = "matched urgent/critical/deadline keyword"
    elif list_unsub.strip() or _TRIAGE_NEWSLETTER_RE.search(combined):
        category = "newsletter"
        reason = "matched newsletter/bulk/unsubscribe indicator"
    elif _TRIAGE_ACTION_RE.search(f"{subject}\n{snippet}") or (
        "?" in subject and not _TRIAGE_NOREPLY_RE.search(sender)
    ):
        category = "action"
        reason = "matched action/request/question indicator"
    elif _TRIAGE_NOREPLY_RE.search(sender):
        category = "newsletter"
        reason = "automated bulk/noreply sender without action cue"
    else:
        category = "low"
        reason = "no urgent, action, or newsletter cues detected"

    return {
        "id": message.get("id", ""),
        "from": sender,
        "subject": subject,
        "date": str(message.get("date") or ""),
        "category": category,
        "priority": _TRIAGE_RANK[category],
        "reason": reason,
    }


def _load_plugins_file(plugin_name: str) -> dict[str, Any]:
    path = REPO_ROOT / "configs" / "plugins.yaml"
    try:
        if not path.exists():
            return {}
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not read %s: %s", path, exc)
        return {}
    entry = (payload.get("plugins") or {}).get(plugin_name) if isinstance(payload, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def sanitize_header_value(value: str, field: str = "header") -> str:
    """Reject CR, LF, and NUL bytes to prevent email header injection."""
    text = str(value if value is not None else "")
    if _CONTROL_RE.search(text):
        raise ValueError(f"Header injection detected in {field}: CR/LF/NUL characters are forbidden")
    return text.strip()


def validate_email_address(address: str, field: str = "address") -> str:
    """Validate a single email address and guard against header injection."""
    cleaned = sanitize_header_value(address, field=field)
    if not cleaned:
        raise ValueError(f"Empty email address in {field}")
    _name, addr = email.utils.parseaddr(cleaned)
    if not addr or "@" not in addr or _WHITESPACE_RE.search(addr):
        raise ValueError(f"Invalid email address in {field}: {cleaned!r}")
    local, _, domain = addr.partition("@")
    if not local or not domain or "." not in domain and domain.lower() != "localhost":
        raise ValueError(f"Invalid email domain in {field}: {cleaned!r}")
    return addr


def validate_recipients(recipients: str | list[str] | tuple[str, ...] | None, field: str = "to") -> list[str]:
    """Normalize and validate one or more email recipient addresses."""
    if recipients is None:
        return []
    raw_items: list[str]
    if isinstance(recipients, str):
        sanitize_header_value(recipients, field=field)
        raw_items = [part.strip() for part in recipients.split(",") if part.strip()]
    elif isinstance(recipients, (list, tuple)):
        raw_items = [str(item) for item in recipients if str(item).strip()]
    else:
        raise ValueError(f"{field} must be a string or list of email addresses")
    return [validate_email_address(item, field=field) for item in raw_items]


def validate_http_url(url: str, *, field: str = "url") -> str:
    """Validate that a URL uses http/https, has a host, and contains no control chars."""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError(f"{field} is empty")
    if _CONTROL_RE.search(raw):
        raise ValueError(f"Control characters are forbidden in {field}")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme in {field}: {parsed.scheme!r} (only http/https allowed)")
    if not parsed.hostname:
        raise ValueError(f"{field} is missing a hostname")
    return raw


def _decode_mime_header(value: Optional[str]) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in email.header.decode_header(value):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _parse_int_port(raw: Any, default: int) -> int:
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def _parse_timeout(raw: Any, default: float = 15.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return max(1.0, min(val, 60.0))


# ── iCalendar (.ics / VEVENT) helpers ─────────────────────────────────────────

def _unfold_ics_lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    unfolded: list[str] = []
    for line in raw_lines:
        if (line.startswith(" ") or line.startswith("\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def _unescape_ics_text(value: str) -> str:
    out: list[str] = []
    i = 0
    length = len(value)
    while i < length:
        ch = value[i]
        if ch == "\\" and i + 1 < length:
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in (",", ";", "\\"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _escape_ics_text(value: str) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = text.replace("\\", "\\\\")
    text = text.replace(";", "\\;")
    text = text.replace(",", "\\,")
    text = text.replace("\n", "\\n")
    return text


def _fold_ics_line(line: str, limit: int = 75) -> str:
    if len(line.encode("utf-8")) <= limit:
        return line
    chunks: list[str] = []
    current = ""
    current_bytes = 0
    max_bytes = limit
    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if current and current_bytes + ch_bytes > max_bytes:
            chunks.append(current)
            current = " " + ch
            current_bytes = 1 + ch_bytes
            max_bytes = limit
        else:
            current += ch
            current_bytes += ch_bytes
    if current:
        chunks.append(current)
    return "\r\n".join(chunks)


def _parse_ics_property(line: str) -> tuple[str, dict[str, str], str]:
    if ":" not in line:
        return "", {}, ""
    left, value = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for param in parts[1:]:
        if "=" in param:
            k, v = param.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _parse_ics_datetime(raw: str, params: Optional[dict[str, str]] = None) -> tuple[str, bool]:
    """Convert an iCalendar date/datetime string to ISO-8601 and all_day flag."""
    text = str(raw or "").strip()
    is_date_only = (params or {}).get("VALUE", "").upper() == "DATE" or (len(text) == 8 and text.isdigit())
    match = _ICS_DT_BASIC_RE.match(text)
    if not match:
        return text, is_date_only
    year, month, day, hour, minute, second, zulu = match.groups()
    if hour is None:
        return f"{year}-{month}-{day}", True
    iso = f"{year}-{month}-{day}T{hour}:{minute}:{second}"
    if zulu:
        iso += "+00:00"
    return iso, False


def _to_ics_datetime(value: str) -> tuple[str, bool]:
    """Convert ISO-8601 or basic RFC 5545 date/datetime string into (ics_val, is_date_only)."""
    raw = sanitize_header_value(value, field="datetime")
    if not raw:
        raise ValueError("datetime value is required")
    match = _ICS_DT_BASIC_RE.match(raw)
    if match:
        return raw, match.group(4) is None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return raw.replace("-", ""), True
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 or iCalendar datetime: {raw!r}") from exc
    if dt.tzinfo is not None:
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.strftime("%Y%m%dT%H%M%SZ"), False
    return dt.strftime("%Y%m%dT%H%M%S"), False


def _iso_to_comparable_dt(value: str) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return datetime.fromisoformat(raw + "T00:00:00+00:00")
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_ics_events(
    text: str,
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Parse VEVENT entries from an iCalendar (.ics) payload."""
    start_dt = _iso_to_comparable_dt(start) if start else None
    end_dt = _iso_to_comparable_dt(end) if end else None
    events: list[dict[str, Any]] = []
    current: Optional[dict[str, Any]] = None

    for line in _unfold_ics_lines(text or ""):
        stripped = line.strip()
        upper = stripped.upper()
        if upper == "BEGIN:VEVENT":
            current = {}
            continue
        if upper == "END:VEVENT":
            if current is not None:
                ev_dt = _iso_to_comparable_dt(str(current.get("dtstart") or ""))
                in_range = True
                if start_dt and ev_dt and ev_dt < start_dt:
                    in_range = False
                if end_dt and ev_dt and ev_dt > end_dt:
                    in_range = False
                if in_range:
                    events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        prop_name, params, raw_val = _parse_ics_property(line)
        if prop_name == "UID":
            current["uid"] = _unescape_ics_text(raw_val)
        elif prop_name == "SUMMARY":
            current["summary"] = _unescape_ics_text(raw_val)
        elif prop_name == "DESCRIPTION":
            current["description"] = _unescape_ics_text(raw_val)
        elif prop_name == "LOCATION":
            current["location"] = _unescape_ics_text(raw_val)
        elif prop_name == "STATUS":
            current["status"] = _unescape_ics_text(raw_val)
        elif prop_name == "ORGANIZER":
            current["organizer"] = _unescape_ics_text(raw_val)
        elif prop_name == "DTSTART":
            iso, all_day = _parse_ics_datetime(raw_val, params)
            current["dtstart"] = iso
            current["all_day"] = all_day
            if "TZID" in params:
                current["tzid"] = params["TZID"]
        elif prop_name == "DTEND":
            iso, _ = _parse_ics_datetime(raw_val, params)
            current["dtend"] = iso

    events.sort(key=lambda e: str(e.get("dtstart") or ""))
    clamped = max(1, min(int(limit or 50), 200))
    return events[:clamped]


def build_ics_event(
    *,
    summary: str,
    dtstart: str,
    dtend: str = "",
    description: str = "",
    location: str = "",
    uid: str = "",
) -> tuple[str, str]:
    """Generate a RFC 5545 VCALENDAR containing a single VEVENT. Returns (uid, ics_text)."""
    clean_summary = sanitize_header_value(summary, field="summary")
    if not clean_summary:
        raise ValueError("summary is required")
    ics_start, start_date_only = _to_ics_datetime(dtstart)
    event_uid = sanitize_header_value(uid, field="uid") if uid else f"{uuid.uuid4()}@jarvis-one.local"
    event_uid = _UID_SAFE_RE.sub("-", event_uid) or f"{uuid.uuid4()}@jarvis-one.local"
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//JARVIS ONE//comm_email_calendar//EN",
        "BEGIN:VEVENT",
        f"UID:{event_uid}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART;VALUE=DATE:{ics_start}" if start_date_only else f"DTSTART:{ics_start}",
    ]
    if dtend:
        ics_end, end_date_only = _to_ics_datetime(dtend)
        lines.append(f"DTEND;VALUE=DATE:{ics_end}" if end_date_only else f"DTEND:{ics_end}")
    lines.append(f"SUMMARY:{_escape_ics_text(clean_summary)}")
    if description:
        lines.append(f"DESCRIPTION:{_escape_ics_text(description)}")
    if location:
        lines.append(f"LOCATION:{_escape_ics_text(location)}")
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    folded = [_fold_ics_line(line) for line in lines]
    return event_uid, "\r\n".join(folded) + "\r\n"


def _extract_calendar_data_from_multistatus(xml_text: str) -> list[str]:
    """Extract <calendar-data> payloads from a CalDAV 207 Multi-Status XML response."""
    if not xml_text or not xml_text.strip():
        return []
    if _XML_UNSAFE_RE.search(xml_text):
        raise ValueError("Rejected unsafe XML containing DOCTYPE/ENTITY declaration")
    root = ET.fromstring(xml_text)
    blobs: list[str] = []
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower() if isinstance(elem.tag, str) else ""
        if tag == "calendar-data" and elem.text and elem.text.strip():
            blobs.append(elem.text)
    return blobs


def _build_caldav_report_xml(start: str = "", end: str = "") -> str:
    time_range = ""
    if start or end:
        attrs: list[str] = []
        if start:
            s_val, s_date_only = _to_ics_datetime(start)
            attrs.append(f'start="{s_val if not s_date_only else s_val + "T000000Z"}"')
        if end:
            e_val, e_date_only = _to_ics_datetime(end)
            attrs.append(f'end="{e_val if not e_date_only else e_val + "T235959Z"}"')
        time_range = f'<C:time-range {" ".join(attrs)}/>'
    return (
        '<?xml version="1.0" encoding="utf-8" ?>'
        '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
        "<D:prop><D:getetag/><C:calendar-data/></D:prop>"
        "<C:filter>"
        '<C:comp-filter name="VCALENDAR">'
        f'<C:comp-filter name="VEVENT">{time_range}</C:comp-filter>'
        "</C:comp-filter>"
        "</C:filter>"
        "</C:calendar-query>"
    )


class CommEmailCalendarPlugin(JarvisPlugin):
    """IMAP/SMTP Email and CalDAV/.ics Calendar plugin using Python stdlib."""

    name = "comm_email_calendar"
    version = "1.0.0"
    capabilities = ("email", "calendar", "imap", "smtp", "caldav", "ics")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self._settings_cfg: dict[str, Any] = {}
        self.enabled: bool = True
        self.require_approval: bool = False
        self.timeout_seconds: float = float(DEFAULTS["timeout_seconds"])
        self.max_response_bytes: int = int(DEFAULTS["max_response_bytes"])
        # Injectable seams for unit tests.
        self.imap_factory: Callable[..., Any] = imaplib.IMAP4_SSL
        self.smtp_factory: Callable[..., Any] = smtplib.SMTP
        self.smtp_ssl_factory: Callable[..., Any] = smtplib.SMTP_SSL
        self.urlopen_fn: Callable[..., Any] = urllib.request.urlopen

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        file_cfg = _load_plugins_file(self.name)
        runtime_cfg = dict((context.settings or {}).get(self.name) or {})
        merged = dict(DEFAULTS)
        merged.update(file_cfg)
        merged.update(runtime_cfg)
        self._settings_cfg = runtime_cfg
        self._file_cfg = file_cfg
        self.enabled = bool(merged.get("enabled", True))
        self.require_approval = bool(merged.get("require_approval", False))
        self.timeout_seconds = _parse_timeout(
            os.environ.get("JARVIS_COMM_TIMEOUT") or merged.get("timeout_seconds"),
            float(DEFAULTS["timeout_seconds"]),
        )
        self.max_response_bytes = max(
            1024,
            min(int(merged.get("max_response_bytes", DEFAULTS["max_response_bytes"]) or DEFAULTS["max_response_bytes"]), 10 * 1024 * 1024),
        )
        logger.info("comm_email_calendar ready: enabled=%s", self.enabled)

    def _cfg(self, key: str, env_var: str, default: Any = "") -> Any:
        if key in self._settings_cfg and self._settings_cfg[key] not in (None, ""):
            return self._settings_cfg[key]
        env_val = os.environ.get(env_var)
        if env_val is not None and env_val != "":
            return env_val
        file_cfg = getattr(self, "_file_cfg", {}) or {}
        if key in file_cfg and file_cfg[key] not in (None, ""):
            return file_cfg[key]
        return default

    def _imap_config(self) -> tuple[str, int, str, str, list[str]]:
        host = str(self._cfg("imap_host", "JARVIS_IMAP_HOST", "")).strip()
        port = _parse_int_port(self._cfg("imap_port", "JARVIS_IMAP_PORT", DEFAULTS["imap_port"]), 993)
        user = str(self._cfg("email_user", "JARVIS_EMAIL_USER", "")).strip()
        password = str(self._cfg("email_password", "JARVIS_EMAIL_PASSWORD", ""))
        missing: list[str] = []
        if not host:
            missing.append("JARVIS_IMAP_HOST")
        if not user:
            missing.append("JARVIS_EMAIL_USER")
        if not password:
            missing.append("JARVIS_EMAIL_PASSWORD")
        return host, port, user, password, missing

    def _smtp_config(self) -> tuple[str, int, str, str, str, list[str]]:
        host = str(self._cfg("smtp_host", "JARVIS_SMTP_HOST", "")).strip()
        port = _parse_int_port(self._cfg("smtp_port", "JARVIS_SMTP_PORT", DEFAULTS["smtp_port"]), 587)
        user = str(self._cfg("email_user", "JARVIS_EMAIL_USER", "")).strip()
        password = str(self._cfg("email_password", "JARVIS_EMAIL_PASSWORD", ""))
        from_addr = str(self._cfg("email_from", "JARVIS_EMAIL_FROM", "") or user).strip()
        missing: list[str] = []
        if not host:
            missing.append("JARVIS_SMTP_HOST")
        if not user:
            missing.append("JARVIS_EMAIL_USER")
        if not password:
            missing.append("JARVIS_EMAIL_PASSWORD")
        return host, port, user, password, from_addr, missing

    def _caldav_config(self) -> tuple[str, str, str, list[str]]:
        url = str(self._cfg("caldav_url", "JARVIS_CALDAV_URL", "")).strip()
        user = str(self._cfg("caldav_user", "JARVIS_CALDAV_USER", "") or self._cfg("email_user", "JARVIS_EMAIL_USER", "")).strip()
        password = str(self._cfg("caldav_password", "JARVIS_CALDAV_PASSWORD", "") or self._cfg("email_password", "JARVIS_EMAIL_PASSWORD", ""))
        missing: list[str] = []
        if not url:
            missing.append("JARVIS_CALDAV_URL")
        return url, user, password, missing

    def _ics_config_path(self) -> Optional[Path]:
        raw = str(self._cfg("calendar_ics_path", "JARVIS_CALENDAR_ICS_PATH", "")).strip()
        return Path(raw) if raw else None

    def health(self) -> dict[str, Any]:
        imap_host, imap_port, imap_user, _imap_pw, imap_missing = self._imap_config()
        smtp_host, smtp_port, smtp_user, _smtp_pw, from_addr, smtp_missing = self._smtp_config()
        caldav_url, caldav_user, _caldav_pw, caldav_missing = self._caldav_config()
        ics_path = self._ics_config_path()

        imap_ok = not imap_missing
        smtp_ok = not smtp_missing
        caldav_ok = not caldav_missing
        caldav_error: Optional[str] = None
        if caldav_ok:
            try:
                validate_http_url(caldav_url, field="JARVIS_CALDAV_URL")
            except ValueError as exc:
                caldav_ok = False
                caldav_error = str(exc)

        ics_ok = bool(ics_path and ics_path.is_file())
        any_available = imap_ok or smtp_ok or caldav_ok or ics_ok
        missing_all = sorted(set(imap_missing + smtp_missing + caldav_missing))

        reason: Optional[str] = None
        if not any_available:
            reason = (
                "No email or calendar backend is configured. Set "
                "JARVIS_IMAP_HOST/JARVIS_SMTP_HOST + JARVIS_EMAIL_USER + JARVIS_EMAIL_PASSWORD, "
                "or JARVIS_CALDAV_URL, or JARVIS_CALENDAR_ICS_PATH."
            )

        return {
            "available": any_available,
            "enabled": self.enabled,
            "reason": reason,
            "missing": missing_all if not any_available else [],
            "imap": {
                "available": imap_ok,
                "host": imap_host or None,
                "port": imap_port,
                "user_configured": bool(imap_user),
                "missing": imap_missing,
            },
            "smtp": {
                "available": smtp_ok,
                "host": smtp_host or None,
                "port": smtp_port,
                "tls_mode": "implicit_ssl" if smtp_port == 465 else "starttls",
                "user_configured": bool(smtp_user),
                "from_address": from_addr or None,
                "missing": smtp_missing,
            },
            "caldav": {
                "available": caldav_ok,
                "url_configured": bool(caldav_url),
                "user_configured": bool(caldav_user),
                "missing": caldav_missing,
                "error": caldav_error,
            },
            "ics": {
                "available": ics_ok,
                "path": str(ics_path) if ics_path else None,
            },
        }

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                "email.status",
                "Report IMAP/SMTP email configuration status (no secrets returned).",
                self._tool_email_status,
                parameters={
                    "type": "object",
                    "properties": {
                        "probe": {"type": "boolean", "description": "If true, attempt a live TLS IMAP login check."},
                    },
                    "required": [],
                },
                safety="safe",
                category="communication",
            ),
            ToolSpec(
                "email.list_recent",
                "List recent email message headers via IMAP over TLS.",
                self._tool_email_list_recent,
                parameters={
                    "type": "object",
                    "properties": {
                        "folder": {"type": "string", "description": "IMAP mailbox folder (default INBOX)."},
                        "limit": {"type": "integer", "description": "Max messages to return (1-50)."},
                        "unread_only": {"type": "boolean", "description": "Only return UNSEEN messages."},
                    },
                    "required": [],
                },
                safety="safe",
                category="communication",
            ),
            ToolSpec(
                "email.draft",
                "Save an RFC-5322 email draft locally as a .eml file (never sends).",
                self._tool_email_draft,
                parameters={
                    "type": "object",
                    "properties": {
                        "to": {"type": "string", "description": "Recipient email address (or comma-separated list)."},
                        "subject": {"type": "string", "description": "Draft subject line."},
                        "body": {"type": "string", "description": "Plain-text draft body."},
                        "cc": {"type": "string", "description": "Optional CC address(es)."},
                        "bcc": {"type": "string", "description": "Optional BCC address(es)."},
                        "reply_to": {"type": "string", "description": "Optional Reply-To address."},
                        "draft_id": {"type": "string", "description": "Optional safe draft identifier."},
                    },
                    "required": ["to", "subject", "body"],
                },
                safety="safe",
                category="communication",
            ),
            ToolSpec(
                "email.triage",
                "Deterministically classify email messages into urgent, action, newsletter, or low priority.",
                self._tool_email_triage,
                parameters={
                    "type": "object",
                    "properties": {
                        "messages": {
                            "type": "array",
                            "description": "Optional list of message dicts (from, subject, date, snippet/body). If omitted, fetches recent IMAP headers.",
                            "items": {"type": "object"},
                        },
                        "folder": {"type": "string", "description": "IMAP mailbox folder when fetching (default INBOX)."},
                        "limit": {"type": "integer", "description": "Max IMAP messages to triage when fetching (1-50)."},
                        "unread_only": {"type": "boolean", "description": "Only fetch UNSEEN IMAP messages when fetching."},
                    },
                    "required": [],
                },
                safety="safe",
                category="communication",
            ),
            ToolSpec(
                "email.send",
                "Send an email via SMTP over TLS (STARTTLS or SMTPS) with header-injection guards. Confirmation recommended; set JARVIS_EMAIL_REQUIRE_CONFIRM=1 to enforce confirm_send=true.",
                self._tool_email_send,
                parameters={
                    "type": "object",
                    "properties": {
                        "to": {"type": "string", "description": "Recipient email address (or comma-separated list)."},
                        "subject": {"type": "string", "description": "Message subject line."},
                        "body": {"type": "string", "description": "Plain-text message body."},
                        "cc": {"type": "string", "description": "Optional CC address(es)."},
                        "bcc": {"type": "string", "description": "Optional BCC address(es)."},
                        "reply_to": {"type": "string", "description": "Optional Reply-To address."},
                        "confirm_send": {"type": "boolean", "description": "Explicit send confirmation (enforced when JARVIS_EMAIL_REQUIRE_CONFIRM=1)."},
                        "approved": {"type": "boolean", "description": "Approval flag when require_approval is enabled."},
                    },
                    "required": ["to", "subject", "body"],
                },
                safety="caution",
                category="communication",
            ),
            ToolSpec(
                "calendar.list_events",
                "List calendar events from a CalDAV server (REPORT) or a local .ics file.",
                self._tool_calendar_list_events,
                parameters={
                    "type": "object",
                    "properties": {
                        "ics_path": {"type": "string", "description": "Optional local .ics file path to read."},
                        "start": {"type": "string", "description": "Optional ISO-8601 start filter."},
                        "end": {"type": "string", "description": "Optional ISO-8601 end filter."},
                        "limit": {"type": "integer", "description": "Max events to return (1-200)."},
                    },
                    "required": [],
                },
                safety="safe",
                category="communication",
            ),
            ToolSpec(
                "calendar.create_event",
                "Create a calendar event via CalDAV PUT or export a local .ics file.",
                self._tool_calendar_create_event,
                parameters={
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string", "description": "Event title/summary."},
                        "dtstart": {"type": "string", "description": "Start date or ISO-8601 datetime."},
                        "dtend": {"type": "string", "description": "Optional end date or ISO-8601 datetime."},
                        "description": {"type": "string", "description": "Optional event description."},
                        "location": {"type": "string", "description": "Optional event location."},
                        "uid": {"type": "string", "description": "Optional explicit event UID."},
                        "export_ics_path": {"type": "string", "description": "Optional local path to write the .ics event instead of CalDAV PUT."},
                        "approved": {"type": "boolean", "description": "Approval flag when require_approval is enabled."},
                    },
                    "required": ["summary", "dtstart"],
                },
                safety="caution",
                category="communication",
            ),
        ]

    # ── Email tools ───────────────────────────────────────────────────────────

    async def _tool_email_status(self, probe: bool = False) -> dict[str, Any]:
        h = self.health()
        imap_info = h["imap"]
        smtp_info = h["smtp"]
        available = bool(imap_info["available"] or smtp_info["available"])
        missing = sorted(set(imap_info["missing"] + smtp_info["missing"]))
        result: dict[str, Any] = {
            "available": available,
            "enabled": self.enabled,
            "imap": imap_info,
            "smtp": smtp_info,
            "missing": missing if not available else [],
        }
        if not available:
            result["reason"] = (
                f"Email is not configured. Missing env var(s): {', '.join(missing)}."
            )
            return result
        if probe and imap_info["available"]:
            result["imap_probe"] = await asyncio.to_thread(self._probe_imap_sync)
        return result

    def _probe_imap_sync(self) -> dict[str, Any]:
        host, port, user, password, missing = self._imap_config()
        if missing:
            return {"ok": False, "reason": f"Missing: {', '.join(missing)}"}
        ctx = ssl.create_default_context()
        client = None
        try:
            client = self.imap_factory(host, port, ssl_context=ctx, timeout=self.timeout_seconds)
            client.login(user, password)
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:  # noqa: BLE001
                    pass

    async def _tool_email_list_recent(
        self,
        folder: str = "INBOX",
        limit: int = 10,
        unread_only: bool = False,
    ) -> dict[str, Any]:
        host, port, user, password, missing = self._imap_config()
        if missing:
            return {
                "available": False,
                "reason": f"IMAP is not configured. Missing env var(s): {', '.join(missing)}.",
                "missing": missing,
            }
        try:
            clean_folder = sanitize_header_value(folder or "INBOX", field="folder")
            if not clean_folder:
                clean_folder = "INBOX"
        except ValueError as exc:
            return {"available": False, "ok": False, "error": str(exc)}
        clamped_limit = max(1, min(int(limit or 10), 50))
        return await asyncio.to_thread(
            self._imap_list_sync,
            host,
            port,
            user,
            password,
            clean_folder,
            clamped_limit,
            bool(unread_only),
        )

    def _imap_list_sync(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        folder: str,
        limit: int,
        unread_only: bool,
    ) -> dict[str, Any]:
        ctx = ssl.create_default_context()
        client = None
        try:
            client = self.imap_factory(host, port, ssl_context=ctx, timeout=self.timeout_seconds)
            client.login(user, password)
            status, _ = client.select(folder, readonly=True)
            if status != "OK":
                return {"available": True, "ok": False, "error": f"Failed to select folder {folder!r}"}
            criteria = "UNSEEN" if unread_only else "ALL"
            search_status, data = client.search(None, criteria)
            if search_status != "OK":
                return {"available": True, "ok": False, "error": f"IMAP search failed ({criteria})"}
            raw_ids = data[0].split() if data and data[0] else []
            selected = list(reversed(raw_ids[-limit:]))
            messages: list[dict[str, Any]] = []
            for msg_id in selected:
                fetch_status, fetch_data = client.fetch(
                    msg_id,
                    "(BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)])",
                )
                if fetch_status != "OK" or not fetch_data:
                    continue
                header_bytes = b""
                for item in fetch_data:
                    if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                        header_bytes = bytes(item[1])
                        break
                parsed = email.message_from_bytes(header_bytes)
                messages.append(
                    {
                        "id": msg_id.decode("ascii", errors="replace") if isinstance(msg_id, bytes) else str(msg_id),
                        "from": _decode_mime_header(parsed.get("From")),
                        "to": _decode_mime_header(parsed.get("To")),
                        "subject": _decode_mime_header(parsed.get("Subject")),
                        "date": _decode_mime_header(parsed.get("Date")),
                        "message_id": _decode_mime_header(parsed.get("Message-ID")),
                    }
                )
            return {
                "available": True,
                "ok": True,
                "folder": folder,
                "count": len(messages),
                "total_matched": len(raw_ids),
                "messages": messages,
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:  # noqa: BLE001
                    pass

    def _drafts_dir(self) -> Path:
        raw = str(self._cfg("drafts_dir", "JARVIS_EMAIL_DRAFTS_DIR", "")).strip()
        return Path(raw) if raw else (DATA_DIR / "email_drafts")

    async def _tool_email_draft(
        self,
        to: str | list[str] = "",
        subject: str = "",
        body: str = "",
        cc: str | list[str] | None = None,
        bcc: str | list[str] | None = None,
        reply_to: str | None = None,
        draft_id: str = "",
    ) -> dict[str, Any]:
        """Write an RFC-5322 .eml draft locally without ever sending it."""
        _host, _port, _user, _password, configured_from, _missing = self._smtp_config()
        from_candidate = configured_from or "draft@localhost"
        try:
            clean_from = validate_email_address(from_candidate, field="from")
            to_list = validate_recipients(to, field="to")
            if not to_list:
                raise ValueError("At least one recipient in `to` is required")
            cc_list = validate_recipients(cc, field="cc")
            bcc_list = validate_recipients(bcc, field="bcc")
            clean_subject = sanitize_header_value(subject, field="subject")
            clean_reply_to = validate_email_address(reply_to, field="reply_to") if reply_to else None
            if draft_id:
                sanitize_header_value(draft_id, field="draft_id")
        except ValueError as exc:
            return {"available": True, "ok": False, "blocked": True, "sent": False, "error": str(exc)}

        raw_id = str(draft_id or "").strip() or f"draft-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        safe_id = _DRAFT_ID_SAFE_RE.sub("_", raw_id).strip("._-")
        if not safe_id:
            safe_id = f"draft-{uuid.uuid4().hex[:8]}"
        if len(safe_id) > 80:
            safe_id = safe_id[:80]

        msg = email.message.EmailMessage()
        msg["From"] = clean_from
        msg["To"] = ", ".join(to_list)
        if cc_list:
            msg["Cc"] = ", ".join(cc_list)
        if bcc_list:
            msg["Bcc"] = ", ".join(bcc_list)
        if clean_reply_to:
            msg["Reply-To"] = clean_reply_to
        msg["Subject"] = clean_subject
        msg["Date"] = email.utils.formatdate(localtime=False)
        msg_id = email.utils.make_msgid()
        msg["Message-ID"] = msg_id
        msg["X-Jarvis-Draft"] = "true"
        msg.set_content(str(body or ""))

        drafts_dir = self._drafts_dir()
        return await asyncio.to_thread(
            self._write_draft_sync,
            drafts_dir,
            safe_id,
            msg,
            to_list,
            clean_subject,
            msg_id,
        )

    def _write_draft_sync(
        self,
        drafts_dir: Path,
        safe_id: str,
        msg: email.message.EmailMessage,
        to_list: list[str],
        subject: str,
        msg_id: str,
    ) -> dict[str, Any]:
        try:
            drafts_dir.mkdir(parents=True, exist_ok=True)
            target = (drafts_dir / f"{safe_id}.eml").resolve()
            if target.parent != drafts_dir.resolve():
                return {"available": True, "ok": False, "blocked": True, "sent": False, "error": "Invalid draft_id path"}
            raw_bytes = msg.as_bytes()
            target.write_bytes(raw_bytes)
            return {
                "available": True,
                "ok": True,
                "sent": False,
                "draft_id": safe_id,
                "path": str(target),
                "to": to_list,
                "subject": subject,
                "message_id": msg_id,
                "bytes": len(raw_bytes),
                "confirmation_recommended": True,
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "sent": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _tool_email_triage(
        self,
        messages: Optional[list[dict[str, Any]]] = None,
        folder: str = "INBOX",
        limit: int = 10,
        unread_only: bool = False,
    ) -> dict[str, Any]:
        """Deterministically triage supplied messages or recent IMAP headers."""
        source = "supplied"
        if messages is None:
            source = "imap"
            fetched = await self._tool_email_list_recent(folder=folder, limit=limit, unread_only=unread_only)
            if not fetched.get("available") or not fetched.get("ok"):
                return fetched
            raw_messages = list(fetched.get("messages") or [])
        else:
            if not isinstance(messages, list):
                return {"available": True, "ok": False, "error": "messages must be a list of dicts"}
            raw_messages = [m for m in messages if isinstance(m, dict)]

        classified = [classify_email_message(m) for m in raw_messages]
        classified.sort(key=lambda item: (item["priority"], str(item.get("date") or "")))
        counts = {"urgent": 0, "action": 0, "newsletter": 0, "low": 0}
        for item in classified:
            counts[item["category"]] = counts.get(item["category"], 0) + 1
        return {
            "available": True,
            "ok": True,
            "source": source,
            "count": len(classified),
            "counts": counts,
            "items": classified,
        }

    async def _tool_email_send(
        self,
        to: str | list[str] = "",
        subject: str = "",
        body: str = "",
        cc: str | list[str] | None = None,
        bcc: str | list[str] | None = None,
        reply_to: str | None = None,
        confirm_send: bool = False,
        approved: bool = False,
    ) -> dict[str, Any]:
        if self.require_approval and not approved:
            return {
                "allowed": False,
                "decision": "approval_required",
                "confirmation_recommended": True,
                "reason": "email.send requires approved=true",
            }
        if _env_truthy("JARVIS_EMAIL_REQUIRE_CONFIRM") and not (confirm_send or approved):
            return {
                "available": True,
                "ok": False,
                "allowed": False,
                "sent": False,
                "decision": "confirmation_required",
                "confirmation_recommended": True,
                "reason": "JARVIS_EMAIL_REQUIRE_CONFIRM is enabled; pass confirm_send=true or save a draft with email.draft first.",
            }
        host, port, user, password, from_addr, missing = self._smtp_config()
        if missing:
            return {
                "available": False,
                "reason": f"SMTP is not configured. Missing env var(s): {', '.join(missing)}.",
                "missing": missing,
            }
        try:
            clean_from = validate_email_address(from_addr, field="from")
            to_list = validate_recipients(to, field="to")
            if not to_list:
                raise ValueError("At least one recipient in `to` is required")
            cc_list = validate_recipients(cc, field="cc")
            bcc_list = validate_recipients(bcc, field="bcc")
            clean_subject = sanitize_header_value(subject, field="subject")
            clean_reply_to = validate_email_address(reply_to, field="reply_to") if reply_to else None
        except ValueError as exc:
            return {"available": True, "ok": False, "blocked": True, "error": str(exc)}

        msg = email.message.EmailMessage()
        msg["From"] = clean_from
        msg["To"] = ", ".join(to_list)
        if cc_list:
            msg["Cc"] = ", ".join(cc_list)
        if clean_reply_to:
            msg["Reply-To"] = clean_reply_to
        msg["Subject"] = clean_subject
        msg["Date"] = email.utils.formatdate(localtime=False)
        msg_id = email.utils.make_msgid()
        msg["Message-ID"] = msg_id
        msg.set_content(str(body or ""))

        all_recipients = to_list + cc_list + bcc_list
        res = await asyncio.to_thread(
            self._smtp_send_sync,
            host,
            port,
            user,
            password,
            clean_from,
            all_recipients,
            msg,
            to_list,
            clean_subject,
            msg_id,
        )
        if isinstance(res, dict) and res.get("ok"):
            res.setdefault("confirmation_recommended", True)
            res["confirmed"] = bool(confirm_send or approved)
        return res

    def _smtp_send_sync(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        from_addr: str,
        all_recipients: list[str],
        msg: email.message.EmailMessage,
        to_list: list[str],
        subject: str,
        msg_id: str,
    ) -> dict[str, Any]:
        ctx = ssl.create_default_context()
        server = None
        try:
            if port == 465:
                server = self.smtp_ssl_factory(host, port, context=ctx, timeout=self.timeout_seconds)
            else:
                server = self.smtp_factory(host, port, timeout=self.timeout_seconds)
                server.ehlo()
                server.starttls(context=ctx)
                server.ehlo()
            server.login(user, password)
            server.send_message(msg, from_addr=from_addr, to_addrs=all_recipients)
            return {
                "available": True,
                "ok": True,
                "from": from_addr,
                "to": to_list,
                "subject": subject,
                "message_id": msg_id,
                "tls_mode": "implicit_ssl" if port == 465 else "starttls",
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:  # noqa: BLE001
                    pass

    # ── Calendar tools ────────────────────────────────────────────────────────

    def _caldav_auth_header(self, user: str, password: str) -> dict[str, str]:
        if not user and not password:
            return {}
        token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    async def _tool_calendar_list_events(
        self,
        ics_path: str = "",
        start: str = "",
        end: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        clamped_limit = max(1, min(int(limit or 20), 200))
        explicit_ics = str(ics_path or "").strip()
        if explicit_ics:
            return await asyncio.to_thread(self._read_ics_file_sync, Path(explicit_ics), start, end, clamped_limit)

        url, user, password, missing = self._caldav_config()
        if not missing:
            try:
                clean_url = validate_http_url(url, field="JARVIS_CALDAV_URL")
            except ValueError as exc:
                return {"available": False, "ok": False, "error": str(exc)}
            return await asyncio.to_thread(
                self._caldav_report_sync,
                clean_url,
                user,
                password,
                start,
                end,
                clamped_limit,
            )

        env_ics = self._ics_config_path()
        if env_ics is not None:
            return await asyncio.to_thread(self._read_ics_file_sync, env_ics, start, end, clamped_limit)

        return {
            "available": False,
            "reason": (
                "No calendar is configured. Set JARVIS_CALDAV_URL (and optional "
                "JARVIS_CALDAV_USER / JARVIS_CALDAV_PASSWORD) or JARVIS_CALENDAR_ICS_PATH, "
                "or pass ics_path."
            ),
            "missing": ["JARVIS_CALDAV_URL", "JARVIS_CALENDAR_ICS_PATH"],
        }

    def _read_ics_file_sync(self, path: Path, start: str, end: str, limit: int) -> dict[str, Any]:
        if not path.is_file():
            return {"available": False, "reason": f"ICS file not found: {path}"}
        try:
            content = path.read_text(encoding="utf-8")
            events = parse_ics_events(content, start=start or None, end=end or None, limit=limit)
            return {
                "available": True,
                "ok": True,
                "source": "ics_file",
                "path": str(path),
                "count": len(events),
                "events": events,
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _caldav_report_sync(
        self,
        url: str,
        user: str,
        password: str,
        start: str,
        end: str,
        limit: int,
    ) -> dict[str, Any]:
        try:
            body = _build_caldav_report_xml(start=start, end=end).encode("utf-8")
        except ValueError as exc:
            return {"available": True, "ok": False, "error": str(exc)}
        headers = {
            "Content-Type": "application/xml; charset=utf-8",
            "Depth": "1",
            **self._caldav_auth_header(user, password),
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="REPORT")
        ctx = ssl.create_default_context()
        try:
            with self.urlopen_fn(req, timeout=self.timeout_seconds, context=ctx) as resp:
                raw = resp.read(self.max_response_bytes + 1)
                if len(raw) > self.max_response_bytes:
                    return {"available": True, "ok": False, "error": "CalDAV response exceeded max_response_bytes"}
                text = raw.decode("utf-8", errors="replace")
            if "BEGIN:VEVENT" in text and "<" not in text.lstrip()[:1]:
                events = parse_ics_events(text, start=start or None, end=end or None, limit=limit)
            else:
                ics_blobs = _extract_calendar_data_from_multistatus(text)
                events = parse_ics_events("\r\n".join(ics_blobs), start=start or None, end=end or None, limit=limit)
            return {
                "available": True,
                "ok": True,
                "source": "caldav",
                "count": len(events),
                "events": events,
            }
        except urllib.error.HTTPError as exc:
            return {"available": True, "ok": False, "status_code": exc.code, "error": f"CalDAV HTTP {exc.code}: {exc.reason}"}
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _tool_calendar_create_event(
        self,
        summary: str = "",
        dtstart: str = "",
        dtend: str = "",
        description: str = "",
        location: str = "",
        uid: str = "",
        export_ics_path: str = "",
        approved: bool = False,
    ) -> dict[str, Any]:
        if self.require_approval and not approved:
            return {
                "allowed": False,
                "decision": "approval_required",
                "reason": "calendar.create_event requires approved=true",
            }
        try:
            event_uid, ics_text = build_ics_event(
                summary=summary,
                dtstart=dtstart,
                dtend=dtend,
                description=description,
                location=location,
                uid=uid,
            )
        except ValueError as exc:
            return {"available": True, "ok": False, "error": str(exc)}

        export_target = str(export_ics_path or "").strip()
        if export_target:
            return await asyncio.to_thread(self._write_ics_file_sync, Path(export_target), event_uid, ics_text)

        url, user, password, missing = self._caldav_config()
        if missing:
            return {
                "available": False,
                "reason": (
                    "No calendar target is configured. Set JARVIS_CALDAV_URL (and credentials) "
                    "or pass export_ics_path to export a local .ics file."
                ),
                "missing": missing,
            }
        try:
            clean_url = validate_http_url(url, field="JARVIS_CALDAV_URL")
        except ValueError as exc:
            return {"available": False, "ok": False, "error": str(exc)}
        return await asyncio.to_thread(self._caldav_put_sync, clean_url, user, password, event_uid, ics_text)

    def _write_ics_file_sync(self, path: Path, event_uid: str, ics_text: str) -> dict[str, Any]:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(ics_text, encoding="utf-8", newline="")
            return {
                "available": True,
                "ok": True,
                "mode": "ics_export",
                "uid": event_uid,
                "path": str(path),
                "bytes": len(ics_text.encode("utf-8")),
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _caldav_put_sync(
        self,
        base_url: str,
        user: str,
        password: str,
        event_uid: str,
        ics_text: str,
    ) -> dict[str, Any]:
        safe_filename = urllib.parse.quote(f"{event_uid}.ics", safe="-_.@")
        put_url = base_url.rstrip("/") + "/" + safe_filename
        headers = {
            "Content-Type": "text/calendar; charset=utf-8",
            "If-None-Match": "*",
            **self._caldav_auth_header(user, password),
        }
        req = urllib.request.Request(
            put_url,
            data=ics_text.encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        ctx = ssl.create_default_context()
        try:
            with self.urlopen_fn(req, timeout=self.timeout_seconds, context=ctx) as resp:
                status = getattr(resp, "status", 201)
            return {
                "available": True,
                "ok": 200 <= int(status) < 300,
                "mode": "caldav_put",
                "uid": event_uid,
                "url": put_url,
                "status_code": int(status),
            }
        except urllib.error.HTTPError as exc:
            return {"available": True, "ok": False, "status_code": exc.code, "error": f"CalDAV PUT HTTP {exc.code}: {exc.reason}"}
        except Exception as exc:  # noqa: BLE001
            return {"available": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
