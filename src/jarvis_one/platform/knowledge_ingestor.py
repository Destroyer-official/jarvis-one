"""Safe Ring-3 External Knowledge Ingestor (`data/external_sources.sqlite`, WAL).

Two-tier local extraction + structured external source watchers + freshness/dedup
tracking + OWASP LLM01:2026 indirect prompt-injection defense:
  - Search adapter: Brave Search API (via `CredentialBroker` boundary secret swap)
    with automatic free DuckDuckGo HTML fallback.
  - Tier 1 fast CPU extractor: `trafilatura` (Apache 2.0) with `ETag`/`Last-Modified`
    conditional GET, `304` skip, `404`/`410` stale chunk removal, SHA-256 dedup.
  - Tier 2 JS-rendered fallback: optional `playwright_fallback` callable invoked
    only when Tier 1 returns `< 200` usable chars.
  - Structured watchers: arXiv/RSS-Atom (`feedparser`), GitHub Releases API, and
    incremental SHA-256 local docs/PDFs (`pypdf` + heading-aware chunking preserving
    tables and fenced code blocks).
  - Security: every chunk is sanitized (`sanitize_external_text`), scanned
    (`scan_content`), quarantined with verbatim audit log if flagged, and stored
    strictly in `wing="external_knowledge"`, `trust_ring=3` with mandatory citation
    metadata (`source_url`, `title`, `fetched_at`, `content_sha256`).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import socket
import sqlite3
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import quote_plus, urljoin, urlparse

import httpx

from .biomimetic_memory import EXTERNAL_WING, TRUST_RING_EXTERNAL
from .credential_broker import CredentialBroker
from .injection_guard import (
    TrustLevel,
    sanitize_external_text,
    scan_content,
    wrap_untrusted_reference,
)
from .paths import DATA_DIR
from .playwright_mcp import handle_browser_tool
from .text import text_similarity

logger = logging.getLogger("jarvis_one.platform.knowledge_ingestor")


_SENSITIVE_LOCAL_FILENAMES = frozenset(
    {
        ".env",
        "id_rsa",
        "id_ed25519",
        "credentials.json",
        "jarvis_credentials.json",
        "social_media_accounts.json",
        "secrets.json",
        "wallet.dat",
        ".mcp_token",
    }
)
_SENSITIVE_LOCAL_EXTS = frozenset({".pem", ".pfx", ".p12", ".key"})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")
_PLAYWRIGHT_FALLBACK_LOCK = threading.BoundedSemaphore(1)


def _validate_remote_url(url: str) -> Optional[str]:
    """Validate URL scheme and block obvious SSRF targets (loopback/private/link-local/metadata IPs)."""
    target = str(url or "").strip()
    parsed = urlparse(target)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return "only http/https URLs supported"
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError:
        return "invalid URL port"
    host = parsed.hostname.strip().lower().rstrip(".")
    if host in {"localhost", "metadata.google.internal"} or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return f"blocked non-public host: {host}"
    try:
        ip = ipaddress.ip_address(host)
        addresses = {ip}
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(info[4][0].split("%", 1)[0])
                for info in socket.getaddrinfo(
                    host,
                    port,
                    type=socket.SOCK_STREAM,
                )
            }
        except (OSError, ValueError):
            return f"hostname could not be resolved safely: {host}"
    if not addresses:
        return f"hostname resolved to no addresses: {host}"
    if any(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        for address in addresses
    ):
        return f"blocked non-public IP: {host}"
    return None


def _is_sensitive_local_path(path: Path) -> bool:
    name = path.name.lower()
    if name in _SENSITIVE_LOCAL_FILENAMES or name.startswith(".env."):
        return True
    if path.suffix.lower() in _SENSITIVE_LOCAL_EXTS:
        return True
    return False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _normalized_chunk_hash(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    normalized = " ".join(normalized.split())
    while normalized and unicodedata.category(normalized[-1]).startswith("P"):
        normalized = normalized[:-1].rstrip()
    return _sha256(normalized)


def _extract_markdown_tier1(html: str, *, url: str = "") -> tuple[str, str]:
    """Extract clean text/markdown + title using trafilatura (Tier 1 zero-Chromium CPU)."""
    try:
        import trafilatura  # type: ignore[import-not-found]

        meta = trafilatura.extract_metadata(html, default_url=url or None)
        title = str(getattr(meta, "title", "") or "").strip()
        text = trafilatura.extract(
            html,
            url=url or None,
            output_format="markdown",
            include_tables=True,
            include_links=False,
            include_images=False,
            favor_precision=True,
        )
        if text and text.strip():
            return text.strip(), title
    except Exception as exc:  # noqa: BLE001
        logger.debug("trafilatura extraction skipped: %s", exc)
    # Minimal BeautifulSoup fallback when trafilatura yields empty or raises.
    try:
        from bs4 import BeautifulSoup  # type: ignore[import-not-found]

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "iframe"]):
            tag.decompose()
        title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
        text = soup.get_text("\n", strip=True)
        return text.strip(), title
    except Exception:  # noqa: BLE001
        return "", ""


def chunk_preserving_blocks(text: str, *, max_chars: int = 1200) -> list[str]:
    """Chunk Markdown/text along headings while keeping fenced code blocks and tables intact."""
    clean = str(text or "").strip()
    if not clean:
        return []
    blocks: list[str] = []
    cur: list[str] = []
    in_fence = False
    for line in clean.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            cur.append(line)
            continue
        if not in_fence and stripped.startswith("#") and cur:
            blocks.append("\n".join(cur).strip())
            cur = [line]
            continue
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur).strip())

    chunks: list[str] = []
    buf = ""
    for blk in blocks:
        if not blk:
            continue
        if not buf:
            buf = blk
        elif len(buf) + len(blk) + 2 <= max_chars:
            buf = buf + "\n\n" + blk
        else:
            chunks.append(buf)
            buf = blk
    if buf:
        chunks.append(buf)
    # Soft-split oversized single non-code chunks only if > 2x max_chars.
    final: list[str] = []
    for ch in chunks:
        if len(ch) <= max_chars * 2 or "```" in ch:
            final.append(ch)
        else:
            for i in range(0, len(ch), max_chars):
                part = ch[i : i + max_chars].strip()
                if part:
                    final.append(part)
    return final


class KnowledgeIngestor:
    """Hardened Ring-3 external knowledge ingestion pipeline backed by SQLite WAL."""

    def __init__(
        self,
        memory: Any = None,
        *,
        db_path: Optional[Path] = None,
        broker: Optional[CredentialBroker] = None,
        playwright_fallback: Optional[Callable[[str], str]] = None,
        http_client_factory: Optional[Callable[..., httpx.Client]] = None,
    ) -> None:
        self.memory = memory
        self.db_path = Path(db_path) if db_path else (DATA_DIR / "external_sources.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.broker = broker or CredentialBroker()
        self.playwright_fallback = playwright_fallback
        self._client_factory = http_client_factory or (
            lambda **kw: httpx.Client(
                follow_redirects=False,
                timeout=15.0,
                event_hooks={"request": [self._guard_request_url]},
                **kw,
            )
        )
        self._lock = threading.Lock()
        self._init_db()

    @staticmethod
    def _guard_request_url(request: httpx.Request) -> None:
        err = _validate_remote_url(str(request.url))
        if err:
            raise ValueError(f"SSRF blocked: {err}")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    url TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    etag TEXT NOT NULL DEFAULT '',
                    last_modified TEXT NOT NULL DEFAULT '',
                    content_sha256 TEXT NOT NULL DEFAULT '',
                    http_status INTEGER NOT NULL DEFAULT 0,
                    fetched_at TEXT NOT NULL,
                    extractor TEXT NOT NULL DEFAULT '',
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    quarantined INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_url TEXT NOT NULL,
                    chunk_hash TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    fetched_at TEXT NOT NULL,
                    content TEXT NOT NULL,
                    quarantined INTEGER NOT NULL DEFAULT 0,
                    normalized_hash TEXT NOT NULL DEFAULT '',
                    UNIQUE(source_url, chunk_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_ext_chunks_hash ON chunks(chunk_hash);
                CREATE TABLE IF NOT EXISTS quarantine_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_url TEXT NOT NULL,
                    risk_score REAL NOT NULL,
                    findings_json TEXT NOT NULL,
                    verbatim_excerpt TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(chunks)")}
            if "normalized_hash" not in columns:
                conn.execute("ALTER TABLE chunks ADD COLUMN normalized_hash TEXT NOT NULL DEFAULT ''")
            legacy_chunks = conn.execute(
                "SELECT id, content FROM chunks WHERE normalized_hash = ''"
            ).fetchall()
            conn.executemany(
                "UPDATE chunks SET normalized_hash = ? WHERE id = ?",
                [(_normalized_chunk_hash(row["content"]), row["id"]) for row in legacy_chunks],
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ext_chunks_normalized_hash ON chunks(normalized_hash)"
            )
        self._init_fts_cache()

    def _init_fts_cache(self) -> None:
        """Maintain an FTS5 index of clean external chunks for offline search."""
        try:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS external_chunks_fts
                    USING fts5(source_url UNINDEXED, title, content);
                    CREATE TABLE IF NOT EXISTS ingestor_schema (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TRIGGER IF NOT EXISTS ext_chunks_fts_insert
                    AFTER INSERT ON chunks WHEN NEW.quarantined = 0
                    BEGIN
                        INSERT INTO external_chunks_fts(rowid, source_url, title, content)
                        VALUES (NEW.id, NEW.source_url, NEW.title, NEW.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS ext_chunks_fts_delete
                    AFTER DELETE ON chunks
                    BEGIN
                        DELETE FROM external_chunks_fts WHERE rowid = OLD.id;
                    END;
                    CREATE TRIGGER IF NOT EXISTS ext_chunks_fts_update
                    AFTER UPDATE ON chunks
                    BEGIN
                        DELETE FROM external_chunks_fts WHERE rowid = OLD.id;
                        INSERT INTO external_chunks_fts(rowid, source_url, title, content)
                        SELECT NEW.id, NEW.source_url, NEW.title, NEW.content
                        WHERE NEW.quarantined = 0;
                    END;
                    """
                )
                initialized = conn.execute(
                    "SELECT 1 FROM ingestor_schema WHERE key = 'external_chunks_fts'"
                ).fetchone()
                if initialized is None:
                    conn.execute("DELETE FROM external_chunks_fts")
                    conn.execute(
                        """
                        INSERT INTO external_chunks_fts(rowid, source_url, title, content)
                        SELECT id, source_url, title, content
                        FROM chunks WHERE quarantined = 0
                        """
                    )
                    conn.execute(
                        "INSERT INTO ingestor_schema(key, value) VALUES ('external_chunks_fts', '1')"
                    )
            self._fts5_available = True
        except sqlite3.OperationalError as exc:
            self._fts5_available = False
            logger.warning("Offline external-source FTS5 is unavailable: %s", exc)

    def _store_clean_or_quarantine(
        self,
        *,
        source_url: str,
        title: str,
        raw_text: str,
        source_kind: str = "web",
        fetched_at: Optional[str] = None,
    ) -> dict[str, Any]:
        """Sanitize, scan (OWASP LLM01:2026), quarantine if flagged, else store as Ring-3 cited chunks."""
        ts = fetched_at or _now_iso()
        # Scan BEFORE stripping hidden comments/HTML so injection attempts inside comments are audited too!
        raw_report = scan_content(raw_text, origin=source_url, trust_level=TrustLevel.UNTRUSTED_DATA)
        sanitized = sanitize_external_text(raw_text)
        clean_report = scan_content(sanitized, origin=source_url, trust_level=TrustLevel.UNTRUSTED_DATA)
        flagged = raw_report.flagged or clean_report.flagged
        report = raw_report if raw_report.flagged else clean_report

        if flagged:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "INSERT INTO quarantine_log (source_url, risk_score, findings_json, verbatim_excerpt, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        source_url,
                        float(report.risk_score),
                        json.dumps([f.to_dict() for f in report.findings]),
                        str(raw_text)[:1200],
                        ts,
                    ),
                )
                conn.execute(
                    "UPDATE chunks SET quarantined = 1 WHERE source_url = ?",
                    (source_url,),
                )
                conn.execute(
                    """
                    INSERT INTO sources (url, title, content_sha256, http_status, fetched_at, extractor, chunk_count, quarantined)
                    VALUES (?, ?, ?, 200, ?, ?, 0, 1)
                    ON CONFLICT(url) DO UPDATE SET quarantined=1, fetched_at=excluded.fetched_at, chunk_count=0
                    """,
                    (source_url, title[:240], _sha256(raw_text), ts, source_kind),
                )
            logger.warning("Ring-3 source quarantined for prompt injection: %s (risk=%.2f)", source_url, report.risk_score)
            return {
                "ok": True,
                "stored": False,
                "quarantined": True,
                "source_url": source_url,
                "risk_score": round(report.risk_score, 3),
                "findings": [f.to_dict() for f in report.findings],
            }

        chunks = chunk_preserving_blocks(sanitized)
        stored_count = 0
        dedup_count = 0
        bio = getattr(self.memory, "biomimetic", None) if self.memory is not None else None
        with self._lock, self._connect() as conn:
            for chunk in chunks:
                ch = _sha256(chunk)
                normalized_hash = _normalized_chunk_hash(chunk)
                exists_global = conn.execute(
                    "SELECT 1 FROM chunks WHERE normalized_hash = ? AND quarantined = 0 LIMIT 1",
                    (normalized_hash,),
                ).fetchone()
                if exists_global is not None:
                    dedup_count += 1
                    continue
                if len(chunk) >= 40:
                    nearby = conn.execute(
                        "SELECT content FROM chunks "
                        "WHERE quarantined = 0 AND length(content) BETWEEN ? AND ? "
                        "ORDER BY id DESC LIMIT 500",
                        (max(20, int(len(chunk) * 0.75)), int(len(chunk) * 1.25)),
                    ).fetchall()
                    if any(text_similarity(chunk, str(row["content"])) >= 0.88 for row in nearby):
                        dedup_count += 1
                        continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO chunks "
                    "(source_url, chunk_hash, title, fetched_at, content, quarantined, normalized_hash) "
                    "VALUES (?, ?, ?, ?, ?, 0, ?)",
                    (source_url, ch, title[:240], ts, chunk, normalized_hash),
                )
                if cur.rowcount == 0:
                    dedup_count += 1
                    continue
                stored_count += 1
                if bio is not None and hasattr(bio, "retain"):
                    cited_text = f"[{title or source_url}] {chunk}"[:1150]
                    bio.retain(
                        cited_text,
                        network="observation",
                        wing=EXTERNAL_WING,
                        trust_ring=TRUST_RING_EXTERNAL,
                        source_agent=f"ingestor:{source_kind}",
                        bypass_gate=True,
                        content_hash=ch,
                        metadata={
                            "source_url": source_url,
                            "title": title[:200],
                            "fetched_at": ts,
                            "content_sha256": ch,
                            "wing": EXTERNAL_WING,
                            "trust_ring": TRUST_RING_EXTERNAL,
                            "source_kind": source_kind,
                        },
                    )
        return {
            "ok": True,
            "stored": True,
            "quarantined": False,
            "source_url": source_url,
            "title": title[:240],
            "chunks_stored": stored_count,
            "chunks_deduplicated": dedup_count,
            "fetched_at": ts,
        }

    def _remove_stale_source(self, source_url: str, *, http_status: int) -> dict[str, Any]:
        """Remove stale chunks automatically when a tracked URL returns 404 or 410."""
        ts = _now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM chunks WHERE source_url = ?", (source_url,))
            removed = int(cur.rowcount or 0)
            conn.execute(
                """
                INSERT INTO sources (url, http_status, fetched_at, chunk_count, quarantined)
                VALUES (?, ?, ?, 0, 0)
                ON CONFLICT(url) DO UPDATE SET http_status=excluded.http_status, fetched_at=excluded.fetched_at, chunk_count=0
                """,
                (source_url, int(http_status), ts),
            )
        bio = getattr(self.memory, "biomimetic", None) if self.memory is not None else None
        if bio is not None and hasattr(bio, "forget_matching"):
            try:
                bio.forget_matching(source_url, wing=EXTERNAL_WING, trust_ring=TRUST_RING_EXTERNAL, source_agent="ingestor:stale")
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "removed_stale": True, "http_status": http_status, "chunks_removed": removed, "source_url": source_url}

    def purge_source(self, source_url: str) -> dict[str, Any]:
        """Explicitly purge a source and all its external-knowledge biomimetic recall nodes."""
        target = str(source_url or "").strip()
        if not target:
            return {"ok": False, "reason": "source_url is required"}
        ts = _now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM chunks WHERE source_url = ?", (target,))
            removed = int(cur.rowcount or 0)
            conn.execute("DELETE FROM quarantine_log WHERE source_url = ?", (target,))
            conn.execute(
                """
                INSERT INTO sources (url, http_status, fetched_at, chunk_count, quarantined)
                VALUES (?, 410, ?, 0, 0)
                ON CONFLICT(url) DO UPDATE SET
                    http_status=410,
                    fetched_at=excluded.fetched_at,
                    chunk_count=0,
                    quarantined=0
                """,
                (target, ts),
            )
        bio = getattr(self.memory, "biomimetic", None) if self.memory is not None else None
        if bio is not None and hasattr(bio, "forget_matching"):
            try:
                bio.forget_matching(target, wing=EXTERNAL_WING, trust_ring=TRUST_RING_EXTERNAL, source_agent="ingestor:purge")
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": True,
            "purged": True,
            "chunks_removed": removed,
            "source_url": target,
        }

    def ingest_url(self, url: str, *, html_override: Optional[str] = None) -> dict[str, Any]:
        """Ingest a URL using Tier 1 (`trafilatura`) with ETag/304/404/410 & Tier 2 JS fallback."""
        target = str(url or "").strip()
        url_err = _validate_remote_url(target)
        if url_err:
            return {"ok": False, "reason": url_err}

        t0 = time.perf_counter()
        prev_etag = ""
        prev_lm = ""
        prev_hash = ""
        with self._connect() as conn:
            row = conn.execute("SELECT etag, last_modified, content_sha256 FROM sources WHERE url = ?", (target,)).fetchone()
            if row is not None:
                prev_etag = str(row["etag"] or "")
                prev_lm = str(row["last_modified"] or "")
                prev_hash = str(row["content_sha256"] or "")

        etag = prev_etag
        last_mod = prev_lm
        status = 200
        if html_override is not None:
            html = html_override
        else:
            req_headers = {"User-Agent": "JARVIS-ONE-KnowledgeIngestor/1.0"}
            if prev_etag:
                req_headers["If-None-Match"] = prev_etag
            if prev_lm:
                req_headers["If-Modified-Since"] = prev_lm
            try:
                with self._client_factory() as client:
                    current_target = target
                    for redirect_count in range(6):
                        url_error = _validate_remote_url(current_target)
                        if url_error:
                            return {"ok": False, "source_url": target, "reason": url_error}
                        resp = client.get(current_target, headers=req_headers)
                        if int(resp.status_code) not in {301, 302, 303, 307, 308}:
                            break
                        location = str(resp.headers.get("location") or "").strip()
                        if not location or redirect_count == 5:
                            return {
                                "ok": False,
                                "source_url": target,
                                "reason": "redirect limit exceeded or Location missing",
                            }
                        current_target = urljoin(current_target, location)
                    else:
                        return {
                            "ok": False,
                            "source_url": target,
                            "reason": "redirect limit exceeded",
                        }
                status = int(resp.status_code)
                if status == 304:
                    return {"ok": True, "skipped": True, "reason": "http_304_not_modified", "source_url": target}
                if status in (404, 410):
                    return self._remove_stale_source(target, http_status=status)
                if status >= 400:
                    return {"ok": False, "http_status": status, "source_url": target, "reason": f"HTTP {status}"}
                etag = str(resp.headers.get("etag") or prev_etag)
                last_mod = str(resp.headers.get("last-modified") or prev_lm)
                html = resp.text
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "source_url": target, "reason": str(exc)}

        # Keep raw HTML comments intact during injection scan.
        has_raw_injection = scan_content(html, origin=target, trust_level=TrustLevel.UNTRUSTED_DATA).flagged
        text, title = _extract_markdown_tier1(html, url=target)
        extractor = "trafilatura"

        if (not text or len(text) < 200) and not has_raw_injection and self.playwright_fallback is not None:
            try:
                js_text = str(self.playwright_fallback(target) or "").strip()
                if len(js_text) > len(text):
                    text = js_text
                    extractor = "playwright_fallback"
            except Exception as exc:  # noqa: BLE001
                logger.debug("Tier 2 JS fallback failed for %s: %s", target, exc)

        scan_payload = html if has_raw_injection else (text or html)
        chash = _sha256(scan_payload)
        if not has_raw_injection and prev_hash and chash == prev_hash:
            return {"ok": True, "skipped": True, "reason": "unchanged_sha256", "source_url": target}

        res = self._store_clean_or_quarantine(
            source_url=target,
            title=title or target,
            raw_text=scan_payload,
            source_kind=extractor,
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sources (url, title, etag, last_modified, content_sha256, http_status, fetched_at, extractor, chunk_count, quarantined)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    title=excluded.title, etag=excluded.etag, last_modified=excluded.last_modified,
                    content_sha256=excluded.content_sha256, http_status=excluded.http_status,
                    fetched_at=excluded.fetched_at, extractor=excluded.extractor,
                    chunk_count=excluded.chunk_count, quarantined=excluded.quarantined
                """,
                (
                    target,
                    (title or target)[:240],
                    etag,
                    last_mod,
                    chash,
                    status,
                    _now_iso(),
                    extractor,
                    int(res.get("chunks_stored") or 0),
                    1 if res.get("quarantined") else 0,
                ),
            )
        res["extractor"] = extractor
        res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return res

    def playwright_mcp_fallback(self, url: str) -> str:
        """Tier-2 JS extraction adapter delegating to local ``playwright_mcp.handle_browser_tool``."""
        import asyncio

        target = str(url or "").strip()
        if _validate_remote_url(target) is not None:
            return ""

        async def extract_and_close() -> Any:
            try:
                return await handle_browser_tool(
                    "browser_extract",
                    {"url": target, "max_chars": 12000},
                )
            finally:
                await handle_browser_tool("browser_close", {})

        def run_in_isolated_loop() -> Any:
            with _PLAYWRIGHT_FALLBACK_LOCK:
                return asyncio.run(extract_and_close())

        try:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                res = run_in_isolated_loop()
            else:
                # The synchronous ingestor must not re-enter its caller's event loop.
                with ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-playwright") as pool:
                    res = pool.submit(run_in_isolated_loop).result(timeout=35.0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("playwright_mcp_fallback error for %s: %s", target, exc)
            return ""
        if isinstance(res, dict) and res.get("ok"):
            return str(res.get("text") or res.get("excerpt") or "").strip()
        return ""

    def ingest_feed(self, feed_url: str, *, limit: int = 5) -> dict[str, Any]:
        """Ingest arXiv or RSS/Atom feed entries (zero Chromium)."""
        url_err = _validate_remote_url(feed_url)
        if url_err:
            return {"ok": False, "feed_url": feed_url, "reason": url_err}
        try:
            import feedparser  # type: ignore[import-not-found]
        except ImportError:
            return {"ok": False, "reason": "feedparser not installed"}
        try:
            with self._client_factory() as client:
                resp = client.get(feed_url, headers={"User-Agent": "JARVIS-ONE-KnowledgeIngestor/1.0"})
            if resp.status_code >= 400:
                return {"ok": False, "feed_url": feed_url, "http_status": resp.status_code}
            parsed = feedparser.parse(resp.text)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "feed_url": feed_url, "reason": str(exc)}
        results: list[dict[str, Any]] = []
        for entry in list(getattr(parsed, "entries", []) or [])[: max(1, int(limit))]:
            link = str(entry.get("link") or entry.get("id") or feed_url).strip()
            title = str(entry.get("title") or "").strip()
            summary = str(entry.get("summary") or entry.get("description") or "").strip()
            if not summary:
                continue
            results.append(
                self._store_clean_or_quarantine(
                    source_url=link,
                    title=title or link,
                    raw_text=f"# {title}\n\n{summary}",
                    source_kind="feed",
                )
            )
        return {"ok": True, "feed_url": feed_url, "entries_processed": len(results), "results": results}

    def ingest_github_release(self, repo: str, *, secret_ref: str = "GITHUB_TOKEN") -> dict[str, Any]:
        """Fetch latest GitHub release notes via optional boundary-swapped token."""
        slug = str(repo or "").strip().strip("/")
        if "/" not in slug:
            return {"ok": False, "reason": "repo must be owner/name"}
        api_url = f"https://api.github.com/repos/{slug}/releases/latest"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "JARVIS-ONE-KnowledgeIngestor/1.0"}
        try:
            placeholder = self.broker.placeholder(secret_ref)
            token_val = self.broker.resolve_for_outbound(
                placeholder,
                destination=api_url,
                caller_scopes=("github_read", "knowledge_ingestor"),
            )
            if token_val:
                headers["Authorization"] = f"Bearer {token_val}"
        except Exception:  # noqa: BLE001 - unauthenticated public read fallback
            pass
        try:
            with self._client_factory() as client:
                resp = client.get(api_url, headers=headers)
            if resp.status_code >= 400:
                return {"ok": False, "repo": slug, "http_status": resp.status_code}
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "repo": slug, "reason": str(exc)}
        html_url = str(data.get("html_url") or api_url)
        tag = str(data.get("tag_name") or "")
        title = f"{slug} release {tag}".strip()
        body = str(data.get("body") or data.get("name") or "").strip()
        return self._store_clean_or_quarantine(
            source_url=html_url,
            title=title,
            raw_text=f"# {title}\n\n{body}",
            source_kind="github_release",
        )

    def ingest_local_file(self, file_path: Path | str) -> dict[str, Any]:
        """Ingest a local PDF/Markdown/TXT document incrementally by SHA-256."""
        path = Path(file_path).resolve()
        if not path.is_file():
            return {"ok": False, "reason": f"file not found: {path}"}
        if _is_sensitive_local_path(path):
            return {"ok": False, "path": str(path), "reason": "blocked sensitive credential/secret file"}
        ext = path.suffix.lower()
        text = ""
        if ext == ".pdf":
            try:
                from pypdf import PdfReader  # type: ignore[import-not-found]

                reader = PdfReader(str(path))
                text = "\n\n".join((p.extract_text() or "").strip() for p in reader.pages)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "path": str(path), "reason": f"pdf read failed: {exc}"}
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
        if not text.strip():
            return {"ok": False, "path": str(path), "reason": "empty document"}
        return self._store_clean_or_quarantine(
            source_url=path.as_uri(),
            title=path.name,
            raw_text=text,
            source_kind=f"local_{ext.lstrip('.') or 'doc'}",
        )

    def search_web(self, query: str, *, secret_ref: str = "BRAVE_API_KEY", count: int = 5) -> dict[str, Any]:
        """Brave Search API (via CredentialBroker boundary swap) with DuckDuckGo HTML fallback."""
        q = str(query or "").strip()
        if not q:
            return {"ok": False, "results": [], "reason": "empty query"}
        n = max(1, min(int(count or 5), 10))
        # Try Brave Search API strictly through CredentialBroker.
        brave_url = f"https://api.search.brave.com/res/v1/web/search?q={quote_plus(q)}&count={n}"
        try:
            key_val = self.broker.resolve_for_outbound(
                self.broker.placeholder(secret_ref),
                destination=brave_url,
                caller_scopes=("web_search", "knowledge_ingestor"),
            )
            with self._client_factory() as client:
                resp = client.get(brave_url, headers={"X-Subscription-Token": key_val, "Accept": "application/json"})
            if resp.status_code == 200:
                rows = ((resp.json().get("web") or {}).get("results") or [])[:n]
                return {
                    "ok": True,
                    "engine": "brave",
                    "results": [{"title": r.get("title", ""), "url": r.get("url", ""), "snippet": r.get("description", "")} for r in rows],
                }
        except Exception:  # noqa: BLE001 - fall back to DuckDuckGo when key unavailable
            pass
        # Free fallback: DuckDuckGo HTML endpoint
        ddg_url = f"https://html.duckduckgo.com/html/?q={quote_plus(q)}"
        try:
            from bs4 import BeautifulSoup  # type: ignore[import-not-found]

            with self._client_factory() as client:
                resp = client.get(ddg_url, headers={"User-Agent": "Mozilla/5.0 JARVIS-ONE/1.0"})
            soup = BeautifulSoup(resp.text, "html.parser")
            results = []
            for a in soup.select("a.result__a")[:n]:
                href = str(a.get("href") or "").strip()
                title = a.get_text(" ", strip=True)
                if href:
                    results.append({"title": title, "url": href, "snippet": ""})
            return {"ok": True, "engine": "duckduckgo", "results": results}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "engine": "none", "results": [], "reason": str(exc)}

    def search_chunks(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        """Search clean non-quarantined Ring-3 chunks with mandatory citation metadata."""
        toks = [t for t in re.findall(r"[a-z0-9_]+", str(query or "").lower()) if len(t) >= 2]
        if not toks:
            return []
        clauses = " AND ".join("(lower(content) LIKE ? OR lower(title) LIKE ?)" for _ in toks)
        params: list[Any] = []
        for t in toks:
            like = f"%{t}%"
            params.extend([like, like])
        params.append(max(1, min(int(limit or 8), 50)))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT source_url, title, fetched_at, content, chunk_hash FROM chunks WHERE quarantined = 0 AND ({clauses}) ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [
            {
                **dict(r),
                "wing": EXTERNAL_WING,
                "trust_ring": TRUST_RING_EXTERNAL,
                "framed": wrap_untrusted_reference(str(r["content"]), source=str(r["source_url"])),
            }
            for r in rows
        ]

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            sources_total = int(conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0])
            chunks_clean = int(conn.execute("SELECT COUNT(*) FROM chunks WHERE quarantined = 0").fetchone()[0])
            quarantined_events = int(conn.execute("SELECT COUNT(*) FROM quarantine_log").fetchone()[0])
            domain_rows = conn.execute(
                "SELECT source_url, COUNT(*) AS chunks FROM chunks "
                "WHERE quarantined = 0 GROUP BY source_url"
            ).fetchall()
        domains: dict[str, int] = {}
        for row in domain_rows:
            url = str(row["source_url"] or "")
            parsed = urlparse(url)
            domain = (parsed.hostname or "local").lower()
            domains[domain] = domains.get(domain, 0) + int(row["chunks"])
        return {
            "ok": True,
            "db_path": str(self.db_path),
            "sources_total": sources_total,
            "chunks_clean": chunks_clean,
            "quarantined_events": quarantined_events,
            "domains": dict(sorted(domains.items())),
        }
