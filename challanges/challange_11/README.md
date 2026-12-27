# Challange 11: Embedder + Reranker + Memory Lifecycle

- **Difficulty:** Hard (11/20)
- **Models / Systems:** embedder (nomic-embed-text-v1.5 Q8_0), reranker (qwen3-reranker-0.6b Q8_0), MemoryAPI
- **Task:** Verify 768-dim embeddings cosine separation, live :8080/v1/rerank top-1 precision, and MemoryAPI remember -> supersede -> recall -> forget with zero leaked rows.

Run `python challanges/run_all.py 11` from the repo root.
