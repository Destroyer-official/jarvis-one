"""
Deep web research plugin.

Wraps `skills.web_research_pipeline.WebResearchPipeline`, which previously had
no way to obtain a model. The kernel router is now attached to the plugin
context, and its synchronous `chat_silent` bridge is used inside a worker
thread.

This tool performs outbound network requests and can run for minutes, so it is
disabled by default, requires `approved=true`, caps depth and enforces a
timeout. It reports honestly when no model or no network is available.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import re
import socket
import time
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urljoin, urlparse

import httpx
import yaml

from jarvis_one.platform.paths import REPO_ROOT
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec

logger = logging.getLogger("jarvis_one.plugins.research_deep")

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "require_approval": True,
    "max_depth": 2,
    "max_topic_chars": 500,
    "timeout": 300,
}


def _resolve(path_value: str):
    from pathlib import Path

    path = Path(path_value)
    return path if path.is_absolute() else REPO_ROOT / path


def _load_plugins_file(settings: Mapping[str, Any]) -> dict[str, Any]:
    section = settings.get("plugins") or {}
    if not isinstance(section, Mapping) or not section.get("config"):
        return {}
    location = _resolve(str(section["config"]))
    if not location.exists():
        return {}
    try:
        payload = yaml.safe_load(location.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read %s: %s", location, exc)
        return {}
    entry = (payload.get("plugins") or {}).get("research_deep") if isinstance(payload, Mapping) else None
    return dict(entry) if isinstance(entry, Mapping) else {}


class ResearchDeepPlugin(JarvisPlugin):
    name = "research_deep"
    version = "1.0.0"
    capabilities = ("research", "web", "deep-research")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self.enabled = False
        self.require_approval = True
        self.max_depth = 2
        self.max_topic_chars = 500
        self.timeout = 300
        self.pipeline_factory: Callable[[Any], Any] = self._default_pipeline_factory

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        settings = context.settings or {}

        cfg = dict(DEFAULTS)
        cfg.update(_load_plugins_file(settings))
        cfg.update(dict(settings.get("research_deep") or {}))

        self.enabled = bool(cfg.get("enabled", False))
        self.require_approval = bool(cfg.get("require_approval", True))
        self.max_depth = max(1, min(int(cfg.get("max_depth", 2)), 3))
        self.max_topic_chars = max(16, int(cfg.get("max_topic_chars", 500)))
        self.timeout = max(5, int(cfg.get("timeout", 300)))
        logger.info(
            "Deep research ready: enabled=%s max_depth=%d timeout=%ss",
            self.enabled,
            self.max_depth,
            self.timeout,
        )

    def _default_pipeline_factory(self, router: Any) -> Any:
        from jarvis_one.skills.web_research_pipeline import WebResearchPipeline  # noqa: PLC0415

        pipeline = WebResearchPipeline(router)

        def fetch_document(url: str) -> str:
            # Runs in the pipeline worker after the parent tool approval.
            result = asyncio.run(self._tool_fetch_url(url=url, max_chars=5000, approved=True))
            return str(result.get("text") or "") if result.get("ok") else ""

        pipeline.fetch_document = fetch_document
        return pipeline

    @property
    def router(self) -> Any:
        models = getattr(self._ctx, "models", None) if self._ctx else None
        return models if getattr(models, "__jarvis_router__", False) else None

    # ── tools ──────────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="research.deep_status",
                description="Report deep-research enablement, router readiness and limits.",
                handler=self._tool_status,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.deep_run",
                description=(
                    "Run an approval-gated deep web research loop: generate "
                    "queries, search, extract and synthesize a report citing "
                    "every retrieved source. Requires a ready local model and "
                    "network access."
                ),
                handler=self._tool_run,
                parameters={
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string", "minLength": 3, "maxLength": 500},
                        "depth": {"type": "integer", "minimum": 1, "maximum": 3},
                        "approved": {"type": "boolean"},
                    },
                    "required": ["topic"],
                },
                safety="caution",
                category="research",
            ),
            ToolSpec(
                name="research.fetch_url",
                description=(
                    "Fetch and extract bounded clean text from an HTTP/HTTPS web URL "
                    "(SSRF-guarded against local/private IPs, approval-gated)."
                ),
                handler=self._tool_fetch_url,
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "max_chars": {"type": "integer", "minimum": 200, "maximum": 32000},
                        "approved": {"type": "boolean"},
                    },
                    "required": ["url"],
                },
                safety="caution",
                category="research",
            ),
        ]

    # ── handlers ───────────────────────────────────────────────────────────

    async def _tool_status(self) -> dict[str, Any]:
        router = self.router
        ready = False
        available: list[str] = []
        if router is not None:
            try:
                status = await router.status()
                ready = bool(status.get("ready"))
                available = list(status.get("available") or [])
            except Exception as exc:  # noqa: BLE001
                logger.debug("Router status failed: %s", exc)
        return {
            "enabled": self.enabled,
            "require_approval": self.require_approval,
            "router_attached": router is not None,
            "router_ready": ready,
            "available_backends": available,
            "max_depth": self.max_depth,
            "timeout": self.timeout,
        }

    async def _tool_run(
        self,
        topic: str,
        depth: Optional[int] = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {
                "available": False,
                "decision": "disabled",
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
            }
        if self.require_approval and not approved:
            return {
                "available": False,
                "decision": "approval_required",
                "reason": "research.deep_run performs network requests and requires approved=true",
            }

        topic = (topic or "").strip()
        if len(topic) < 3:
            return {"available": False, "decision": "invalid_topic", "reason": "topic is too short"}
        if len(topic) > self.max_topic_chars:
            return {
                "available": False,
                "decision": "invalid_topic",
                "reason": f"topic exceeds {self.max_topic_chars} characters",
            }

        router = self.router
        if router is None:
            return {
                "available": False,
                "decision": "unavailable",
                "reason": "kernel model router is not attached to the plugin context",
            }
        try:
            status = await router.status()
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "decision": "unavailable", "reason": f"router status failed: {exc}"}
        if not status.get("ready"):
            return {
                "available": False,
                "decision": "unavailable",
                "reason": "no local model backend is available",
                "available_backends": status.get("available") or [],
            }

        requested_depth = int(depth or self.max_depth)
        depth_used = max(1, min(requested_depth, self.max_depth))

        try:
            pipeline = self.pipeline_factory(router)
        except Exception as exc:
            return {"available": False, "decision": "unavailable", "reason": str(exc)}
        if pipeline is None:
            return {
                "available": False,
                "decision": "unavailable",
                "reason": "research pipeline could not be constructed",
            }

        started = time.perf_counter()
        try:
            report = await asyncio.wait_for(
                asyncio.to_thread(pipeline.run_deep_research, topic, depth_used),
                timeout=self.timeout,
            )
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            cancelled = getattr(pipeline, "cancelled", None)
            if cancelled is not None:
                cancelled.set()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return {
                "available": False,
                "decision": "timeout",
                "error": f"deep research exceeded {self.timeout}s",
                "topic": topic,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "decision": "error",
                "error": str(exc) or type(exc).__name__,
                "topic": topic,
            }

        report = str(report or "")
        if not report.strip():
            return {"available": False, "decision": "empty_report", "reason": "No report generated"}
        sources = list(getattr(pipeline, "sources", []) or [])
        if not sources:
            return {
                "available": False,
                "decision": "incomplete_report",
                "reason": "research pipeline returned no source metadata",
                "topic": topic,
                "report": report,
            }
        source_urls = [
            str(source.get("url") or "").strip()
            for source in sources
            if isinstance(source, Mapping)
        ]
        if len(source_urls) != len(sources) or any(not url for url in source_urls):
            return {
                "available": False,
                "decision": "incomplete_report",
                "reason": "research pipeline returned malformed source metadata",
                "topic": topic,
                "report": report,
            }
        uncited_sources = list(dict.fromkeys(url for url in source_urls if url not in report))
        if uncited_sources:
            return {
                "available": False,
                "decision": "incomplete_report",
                "reason": "report omitted one or more retrieved source citations",
                "topic": topic,
                "sources": sources,
                "uncited_sources": uncited_sources,
                "report": report,
            }
        duration = int((time.perf_counter() - started) * 1000)
        await self._publish(
            "research.deep_completed",
            {"topic": topic, "depth": depth_used, "chars": len(report), "duration_ms": duration},
        )
        return {
            "available": True,
            "decision": "completed",
            "topic": topic,
            "depth": depth_used,
            "backend": (status.get("available") or [None])[0],
            "sources": sources,
            "chars": len(report),
            "duration_ms": duration,
            "report": report,
        }

    @staticmethod
    def _validate_public_http_url(url: str) -> tuple[Optional[str], Optional[str]]:
        raw = str(url or "").strip()
        parsed = urlparse(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None, "url must be a valid http:// or https:// URL"
        host = parsed.hostname.strip().lower()
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            return None, f"refusing local hostname: {host}"
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            return None, f"DNS resolution failed for {host}: {exc}"
        for info in infos:
            ip_str = info[4][0].split("%", 1)[0]
            try:
                ip_obj = ipaddress.ip_address(ip_str)
            except ValueError:
                continue
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                return None, f"refusing non-public IP address ({ip_str}) for {host}"
        return raw, None

    @staticmethod
    def _extract_html_text(body: str) -> tuple[str, str]:
        title_match = re.search(r"<title[^>]*>(.*?)</title>", body, flags=re.IGNORECASE | re.DOTALL)
        title = html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip() if title_match else ""
        cleaned = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", body, flags=re.IGNORECASE | re.DOTALL)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = html.unescape(re.sub(r"\s+", " ", cleaned)).strip()
        return title, cleaned

    @staticmethod
    def _extract_pdf_text(payload: bytes) -> str:
        try:
            from io import BytesIO
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(payload))
            pages = []
            for index, page in enumerate(reader.pages, start=1):
                text = str(page.extract_text() or "").strip()
                if text:
                    pages.append(f"Page {index}\n{text}")
            return "\n\n".join(pages).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("PDF text extraction failed: %s", exc)
            return ""

    async def _tool_fetch_url(
        self,
        url: str = "",
        max_chars: int = 8000,
        approved: bool = False,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {
                "available": False,
                "decision": "disabled",
                "reason": "plugin disabled; set enabled: true in configs/plugins.yaml",
            }
        if self.require_approval and not approved:
            return {
                "available": False,
                "decision": "approval_required",
                "reason": "research.fetch_url performs outbound network requests and requires approved=true",
            }
        try:
            valid_url, err = await asyncio.wait_for(
                asyncio.to_thread(self._validate_public_http_url, url), timeout=5
            )
        except (ValueError, OSError, asyncio.TimeoutError) as exc:
            return {"available": False, "decision": "invalid_url", "reason": str(exc) or "DNS timed out"}
        if valid_url is None:
            return {"available": False, "decision": "blocked_ssrf", "reason": err}
        cap = max(200, min(int(max_chars or 8000), 32000))
        req_timeout = min(float(self.timeout), 30.0)

        async def download():
            async with httpx.AsyncClient(timeout=req_timeout, follow_redirects=False) as client:
                current_url = valid_url
                for redirect_count in range(6):
                    async with client.stream(
                        "GET",
                        current_url,
                        headers={"User-Agent": "JARVIS-ONE/1.0"},
                    ) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = str(response.headers.get("location") or "").strip()
                            if not location:
                                return {
                                    "available": False,
                                    "decision": "redirect_invalid",
                                    "reason": "Redirect response did not include a Location header",
                                    "url": current_url,
                                    "status_code": response.status_code,
                                }
                            if redirect_count == 5:
                                return {
                                    "available": False,
                                    "decision": "too_many_redirects",
                                    "reason": "Document exceeded the five-redirect limit",
                                    "url": current_url,
                                    "status_code": response.status_code,
                                }
                            next_url = urljoin(current_url, location)
                            try:
                                checked_url, redirect_error = await asyncio.wait_for(
                                    asyncio.to_thread(
                                        self._validate_public_http_url,
                                        next_url,
                                    ),
                                    timeout=5,
                                )
                            except (ValueError, OSError, asyncio.TimeoutError) as exc:
                                return {
                                    "available": False,
                                    "decision": "blocked_ssrf",
                                    "reason": str(exc) or "Redirect destination validation timed out",
                                    "url": next_url,
                                    "status_code": response.status_code,
                                }
                            if checked_url is None:
                                return {
                                    "available": False,
                                    "decision": "blocked_ssrf",
                                    "reason": redirect_error,
                                    "url": next_url,
                                    "status_code": response.status_code,
                                }
                            current_url = checked_url
                            continue

                        body = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            if len(body) + len(chunk) > 20 * 1024 * 1024:
                                raise ValueError("Document exceeds 20 MiB download limit")
                            body.extend(chunk)
                        return (
                            response,
                            bytes(body),
                            current_url,
                        )
                raise RuntimeError("Redirect loop exited without a final response")

        try:
            fetched = await asyncio.wait_for(download(), timeout=req_timeout)
        except asyncio.TimeoutError:
            return {"available": False, "decision": "timeout", "reason": "Document download timed out"}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "decision": "error", "reason": f"{type(exc).__name__}: {exc}", "url": valid_url}
        if isinstance(fetched, Mapping):
            return dict(fetched)
        resp, raw_body, final_url = fetched
        content_type = str(resp.headers.get("content-type") or "")
        raw_text = raw_body.decode(resp.encoding or "utf-8", errors="replace")
        if "application/pdf" in content_type.lower() or raw_body[:5].lstrip().startswith(b"%PDF"):
            extracted = self._extract_pdf_text(raw_body)
            if not extracted:
                return {
                    "available": False,
                    "decision": "pdf_extract_failed",
                    "reason": "PDF text extraction failed or returned no text",
                    "url": final_url,
                    "status_code": resp.status_code,
                    "content_type": content_type,
                }
            title = ""
        else:
            title = ""
            extracted = ""
            if "html" in content_type.lower() or "<html" in raw_text[:400].lower():
                title, extracted = self._extract_html_text(raw_text)
            else:
                extracted = re.sub(r"\s+", " ", raw_text).strip()
        truncated = len(extracted) > cap
        page_text = extracted[:cap]
        from jarvis_one.platform.injection_guard import TrustLevel, scan_content, wrap_untrusted

        xpia = scan_content(page_text, origin=f"web:{final_url}", trust_level=TrustLevel.UNTRUSTED_DATA)
        return {
            "available": True,
            "ok": 200 <= resp.status_code < 300,
            "url": final_url,
            "status_code": resp.status_code,
            "content_type": content_type,
            "title": title,
            "truncated": truncated,
            "text": page_text,
            "trust_level": TrustLevel.UNTRUSTED_DATA.value,
            "xpia_flagged": xpia.flagged,
            "xpia_risk_score": round(xpia.risk_score, 3),
            "xpia_findings": [f.to_dict() for f in xpia.findings],
            "tagged_text": wrap_untrusted(page_text, origin=f"web:{final_url}"),
        }

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)


Plugin = ResearchDeepPlugin
