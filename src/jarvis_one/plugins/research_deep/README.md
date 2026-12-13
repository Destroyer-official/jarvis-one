# research_deep

**Purpose:** deep web research loop (query generation, search, extraction,
synthesis) built on `skills/web_research_pipeline.py`.
**Status:** implemented post-1.0, disabled by default.
**Dependencies:** the core research stack (`ddgs`, `beautifulsoup4`, scraper
extras) plus a ready local model backend.
**Interface:** `research.deep_status`, `research.deep_run`.

Safety:
- disabled by default;
- `research.deep_run` performs outbound network requests and needs
  `approved=true`;
- depth is capped (1–3) and the run has a hard timeout;
- it reports `available: false` when no model backend is ready;
- no pages, tokens or typed text are written to audit logs.

The loop runs in a worker thread and uses the router's synchronous
`chat_silent` bridge. A timed-out worker thread cannot be force-killed by
asyncio; the result is reported as a timeout and the thread exits on its own.
