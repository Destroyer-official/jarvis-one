"""
Research Papers Plugin — local corpus indexing and lexical search.

Scans a corpus directory for PDF/TXT/Markdown papers, extracts text where a
local PDF reader is available, and builds a compact term-frequency index stored
as JSON. Search is deterministic TF-IDF-style scoring — no network, no API key.

PDF text extraction is optional: install `pypdf` to index PDF bodies. Without
it, PDFs are still listed with filename metadata and are marked
`text_available: false`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from jarvis_one.platform.paths import CORPUS_DIR, STORAGE_DIR
from jarvis_one.platform.plugin import JarvisPlugin, PluginContext, ToolSpec
from jarvis_one.platform.text import make_snippet, tokenize, top_terms

logger = logging.getLogger("jarvis_one.plugins.research_papers")

_INDEX_VERSION = 1
_SUPPORTED_SUFFIXES = {".pdf", ".txt", ".md", ".markdown", ".rst"}


class ResearchPapersPlugin(JarvisPlugin):
    """Index and search a local folder of research papers."""

    name = "research_papers"
    version = "1.0.0"
    capabilities = ("research", "papers", "retrieval")

    def __init__(self) -> None:
        self.corpus_dir: Path = CORPUS_DIR / "research_papers"
        self.index_path: Path = STORAGE_DIR / "research_papers_index.json"
        self.documents: list[dict[str, Any]] = []
        self.last_indexed: Optional[float] = None
        self._ctx: Optional[PluginContext] = None

    # ── lifecycle ──────────────────────────────────────────────────────

    async def setup(self, context: PluginContext) -> None:
        self._ctx = context
        cfg = (context.settings.get("research_papers", {}) if context.settings else {}) or {}
        corpus = cfg.get("corpus")
        index = cfg.get("index")
        if corpus:
            self.corpus_dir = Path(corpus)
            if not self.corpus_dir.is_absolute():
                from jarvis_one.platform.paths import REPO_ROOT

                self.corpus_dir = REPO_ROOT / self.corpus_dir
        if index:
            self.index_path = Path(index)
            if not self.index_path.is_absolute():
                from jarvis_one.platform.paths import REPO_ROOT

                self.index_path = REPO_ROOT / self.index_path

        self.corpus_dir.mkdir(parents=True, exist_ok=True)
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self._load_index()
        logger.info(
            "Research papers ready: corpus=%s documents=%d",
            self.corpus_dir,
            len(self.documents),
        )

    # ── tools ──────────────────────────────────────────────────────────

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="research.papers_index",
                description=(
                    "Scan the local paper corpus and (re)build the search index. "
                    "Incremental unless force=true."
                ),
                handler=self._tool_index,
                parameters={
                    "type": "object",
                    "properties": {
                        "force": {
                            "type": "boolean",
                            "description": "Re-extract every file even if unchanged",
                        }
                    },
                    "required": [],
                },
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.papers_search",
                description="Search the indexed local paper corpus by keywords.",
                handler=self._tool_search,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "top_k": {"type": "integer", "minimum": 1, "maximum": 50},
                    },
                    "required": ["query"],
                },
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.papers_get",
                description="Return stored metadata and snippet for one indexed paper.",
                handler=self._tool_get,
                parameters={
                    "type": "object",
                    "properties": {"doc_id": {"type": "string"}},
                    "required": ["doc_id"],
                },
                safety="safe",
                category="research",
            ),
            ToolSpec(
                name="research.papers_stats",
                description="Report corpus size, index freshness and supported formats.",
                handler=self._tool_stats,
                parameters={"type": "object", "properties": {}, "required": []},
                safety="safe",
                category="research",
            ),
        ]

    # ── indexing ───────────────────────────────────────────────────────

    def _load_index(self) -> None:
        if not self.index_path.exists():
            return
        try:
            payload = json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not read paper index %s: %s", self.index_path, exc)
            return
        if payload.get("version") != _INDEX_VERSION:
            logger.warning("Ignoring paper index with version %s", payload.get("version"))
            return
        self.documents = list(payload.get("documents", []))
        self.last_indexed = payload.get("last_indexed")

    def _save_index(self) -> None:
        payload = {
            "version": _INDEX_VERSION,
            "last_indexed": self.last_indexed,
            "corpus": str(self.corpus_dir),
            "documents": self.documents,
        }
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.index_path)

    def _scan_files(self) -> list[Path]:
        if not self.corpus_dir.exists():
            return []
        return sorted(
            path
            for path in self.corpus_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in _SUPPORTED_SUFFIXES
        )

    @staticmethod
    def _extract_text(path: Path) -> tuple[str, bool]:
        suffix = path.suffix.lower()
        try:
            if suffix == ".pdf":
                try:
                    from pypdf import PdfReader  # noqa: PLC0415
                except ImportError:
                    try:
                        from PyPDF2 import PdfReader  # noqa: PLC0415
                    except ImportError:
                        return "", False
                reader = PdfReader(str(path))
                pages = [(page.extract_text() or "") for page in reader.pages]
                text = "\n".join(pages)
                return text, bool(text.strip())
            return path.read_text(encoding="utf-8", errors="replace"), True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not extract %s: %s", path, exc)
            return "", False

    @staticmethod
    def _doc_id(path: Path) -> str:
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()
        return digest[:16]

    def _build_document(self, path: Path, previous: Optional[dict[str, Any]]) -> dict[str, Any]:
        stat = path.stat()
        if (
            previous is not None
            and previous.get("mtime") == stat.st_mtime
            and previous.get("size") == stat.st_size
        ):
            return previous

        text, text_available = self._extract_text(path)
        title = self._title_from(path, text)
        return {
            "id": self._doc_id(path),
            "path": str(path),
            "relative_path": str(path.relative_to(self.corpus_dir)),
            "title": title,
            "snippet": make_snippet(text),
            "terms": top_terms(text) if text else {},
            "length": len(text),
            "mtime": stat.st_mtime,
            "size": stat.st_size,
            "text_available": text_available,
        }

    @staticmethod
    def _title_from(path: Path, text: str) -> str:
        for line in text.splitlines()[:40]:
            stripped = line.strip()
            if 8 <= len(stripped) <= 160 and not stripped.lower().startswith(("abstract", "arxiv")):
                return stripped
        return path.stem.replace("_", " ").replace("-", " ").strip()

    # ── search ─────────────────────────────────────────────────────────

    def _search(self, query: str, top_k: int) -> list[dict[str, Any]]:
        query_terms = tokenize(query)
        if not query_terms or not self.documents:
            return []

        doc_terms = [doc.get("terms", {}) for doc in self.documents]
        n_docs = len(doc_terms)
        document_frequency = {
            term: sum(1 for terms in doc_terms if term in terms) for term in set(query_terms)
        }

        scored: list[tuple[float, dict[str, Any]]] = []
        for doc, terms in zip(self.documents, doc_terms):
            if not terms:
                continue
            total = max(1, sum(terms.values()))
            score = 0.0
            matched: list[str] = []
            for term in query_terms:
                count = terms.get(term, 0)
                if not count:
                    continue
                idf = float(np.log((1 + n_docs) / (1 + document_frequency[term])) + 1.0)
                score += (count / total) * idf
                matched.append(term)
            if score > 0:
                # Title matches are a strong signal.
                title_hits = sum(1 for term in query_terms if term in tokenize(doc.get("title", "")))
                score *= 1.0 + 0.35 * title_hits
                scored.append((score, {**doc, "score": round(score, 6), "matched_terms": matched}))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [doc for _, doc in scored[:top_k]]

    # ── handlers ───────────────────────────────────────────────────────

    async def _tool_index(self, force: bool = False) -> dict[str, Any]:
        files = self._scan_files()
        previous = {doc["path"]: doc for doc in self.documents}
        documents: list[dict[str, Any]] = []
        extracted = 0
        reused = 0
        unavailable = 0

        for path in files:
            prev = None if force else previous.get(str(path))
            doc = self._build_document(path, prev)
            if prev is not None and doc is prev:
                reused += 1
            elif doc.get("text_available"):
                extracted += 1
            else:
                unavailable += 1
            documents.append(doc)

        self.documents = documents
        self.last_indexed = time.time()
        self._save_index()

        result = {
            "indexed": len(documents),
            "new_or_updated": extracted,
            "unchanged": reused,
            "text_unavailable": unavailable,
            "corpus": str(self.corpus_dir),
            "index_path": str(self.index_path),
            "last_indexed": self.last_indexed,
        }
        await self._publish("research.papers_indexed", result)
        return result

    async def _tool_search(self, query: str, top_k: int = 5) -> dict[str, Any]:
        top_k = max(1, min(int(top_k), 50))
        results = self._search(query, top_k)
        return {
            "query": query,
            "count": len(results),
            "results": [
                {
                    "id": doc["id"],
                    "title": doc["title"],
                    "relative_path": doc["relative_path"],
                    "snippet": doc["snippet"],
                    "score": doc["score"],
                    "matched_terms": doc["matched_terms"],
                }
                for doc in results
            ],
            "indexed_documents": len(self.documents),
        }

    async def _tool_get(self, doc_id: str) -> dict[str, Any]:
        for doc in self.documents:
            if doc.get("id") == doc_id:
                return doc
        return {"error": f"no indexed document with id {doc_id!r}"}

    async def _tool_stats(self) -> dict[str, Any]:
        pdfs = sum(1 for doc in self.documents if str(doc.get("relative_path", "")).lower().endswith(".pdf"))
        with_text = sum(1 for doc in self.documents if doc.get("text_available"))
        return {
            "corpus": str(self.corpus_dir),
            "corpus_exists": self.corpus_dir.exists(),
            "index_path": str(self.index_path),
            "documents": len(self.documents),
            "pdfs": pdfs,
            "with_extracted_text": with_text,
            "last_indexed": self.last_indexed,
            "supported_suffixes": sorted(_SUPPORTED_SUFFIXES),
            "pdf_text_available": _pdf_reader_available(),
        }

    async def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        events = getattr(self._ctx, "events", None) if self._ctx else None
        if events is None:
            return
        try:
            await events.publish(event_type, payload, source=self.name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to publish %s: %s", event_type, exc)


def _pdf_reader_available() -> bool:
    try:
        import importlib.util

        return (
            importlib.util.find_spec("pypdf") is not None
            or importlib.util.find_spec("PyPDF2") is not None
        )
    except Exception:  # noqa: BLE001
        return False


# Export the plugin class for discovery
Plugin = ResearchPapersPlugin
