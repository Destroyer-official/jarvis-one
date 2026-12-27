# Challange 23 — Web Research + Embedder/Reranker RAG + Strict RFC 8259 JSON Linter

1. Live web research on RFC 8259 JSON syntax restrictions (trailing commas, single quotes, NaN/Infinity).
2. Store findings + 3 distractors in an isolated `MemoryAPI` (`embedder` + `reranker`) and confirm top-1 rerank relevance.
3. Generate `json_lint.py` + `test_json_lint.py` rejecting non-RFC-8259 extensions and run `pytest`.
4. Verify independently with URL citations, reranker top-1, `pytest`, and hidden holdout inputs.

