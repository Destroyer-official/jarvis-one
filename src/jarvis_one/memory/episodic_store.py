"""
Episodic Memory Store (v2.0 — IRONMAN+ Upgrade)
Stores past conversations and events as SQLite/ sqlite-vec vectors for semantic search.
Optimized for low-end devices and 100% local operation.

Upgrades:
  - Temporal indexing: fast retrieval by time range
  - Episode linking: connect related episodes into narrative chains
  - Reflection summaries: periodic LLM-generated summaries of episode clusters
  - Importance scoring: weight episodes by significance
"""
import os
import time
import json
import sqlite3

from jarvis_one.memory.embedding_compat import load_sentence_transformer
from jarvis_one.memory.sqlite_vec_store import PersistentVectorClient
from typing import List, Dict, Any, Optional

from jarvis_one.platform.paths import MEMORY_EMBEDDER_DIR, REPO_ROOT, local_model_dir


class EpisodicStore:
    def __init__(self, persist_dir: str = "jarvis_memory/chroma_episodic"):
        self.persist_dir = persist_dir
        os.makedirs(self.persist_dir, exist_ok=True)
        self.client = PersistentVectorClient(self.persist_dir)
        self.collection = self.client.get_or_create_collection(
            name="episodic_memory",
            metadata={"hnsw:space": "cosine"}
        )

        # SQLite for temporal index + metadata
        self._db_path = os.path.join(os.path.dirname(self.persist_dir), "episodic_index.db")
        self._init_temporal_db()

        # Load the local embedding model. Never fall back to a hub id: an
        # absent model means vector search is disabled, not silently downloaded.
        model_path = local_model_dir(
            MEMORY_EMBEDDER_DIR,
            REPO_ROOT / "my_jarvis_models" / "memory_embedder",
        )
        if model_path is None:
            print(
                "Warning: no local embedding model found; episodic vector "
                "search is disabled."
            )
            self.embedder = None
        else:
            try:
                self.embedder = load_sentence_transformer(model_path)
            except Exception as e:
                print(f"Warning: Could not load local embedder from {model_path}. Error: {e}")
                self.embedder = None

    def _init_temporal_db(self):
        """Initialize temporal index for fast time-range queries."""
        conn = sqlite3.connect(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS episodes (
                episode_id TEXT PRIMARY KEY,
                timestamp REAL,
                importance REAL DEFAULT 0.5,
                summary TEXT,
                linked_to TEXT,
                cluster_id TEXT,
                access_count INTEGER DEFAULT 0,
                tags TEXT DEFAULT '[]'
            )
        ''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_episodes_time ON episodes(timestamp)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_episodes_cluster ON episodes(cluster_id)')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS reflections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cluster_id TEXT,
                summary TEXT,
                created_at REAL,
                episode_count INTEGER
            )
        ''')
        conn.commit()
        conn.close()

    def _get_embedding(self, text: str, *, is_query: bool = False) -> List[float]:
        if not self.embedder:
            return []
        try:
            return self.embedder.encode(text, convert_to_numpy=True, is_query=is_query).tolist()
        except TypeError:
            return self.embedder.encode(text, convert_to_numpy=True).tolist()

    # ─────────────────────────────────────────────
    # STORE EPISODES
    # ─────────────────────────────────────────────

    def store_episode(self, episode_id: str, text: str,
                      metadata: Dict[str, Any] = None,
                      importance: float = 0.5,
                      tags: List[str] = None) -> bool:
        """Store an episode (conversation turn or event) with temporal indexing."""
        embedding = self._get_embedding(text)
        if not embedding:
            return False

        now = time.time()
        raw_meta = dict(metadata or {})
        raw_meta["timestamp"] = now
        raw_meta["importance"] = importance
        meta: Dict[str, Any] = {}
        for k, v in raw_meta.items():
            if v is None:
                continue
            if isinstance(v, (str, int, float, bool)):
                meta[k] = v
            elif isinstance(v, list) and v and all(isinstance(x, (str, int, float, bool)) for x in v):
                meta[k] = v
            else:
                meta[k] = json.dumps(v, ensure_ascii=False)[:500]

        try:
            # Store vector in the persistent vector collection.
            self.collection.add(
                ids=[episode_id],
                documents=[text],
                metadatas=[meta],
                embeddings=[embedding]
            )

            # Store temporal index in SQLite
            conn = sqlite3.connect(self._db_path)
            conn.execute(
                "INSERT OR REPLACE INTO episodes (episode_id, timestamp, importance, summary, tags) VALUES (?,?,?,?,?)",
                (episode_id, now, importance, text[:200], json.dumps(tags or []))
            )
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"Error storing episode: {e}")
            return False

    def delete_episode(self, episode_id: str) -> bool:
        """Remove an episode from the vector collection and temporal index."""
        removed = False
        try:
            self.collection.delete(ids=[episode_id])
            removed = True
        except Exception as e:
            print(f"Error deleting episode vector: {e}")
        try:
            conn = sqlite3.connect(self._db_path)
            cur = conn.execute(
                "DELETE FROM episodes WHERE episode_id = ?", (episode_id,)
            )
            conn.commit()
            removed = removed or bool(cur.rowcount)
            conn.close()
        except Exception as e:
            print(f"Error deleting episode index: {e}")
        return removed

    # ─────────────────────────────────────────────
    # SEARCH EPISODES
    # ─────────────────────────────────────────────

    def search_episodes(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Search for relevant past episodes by semantic similarity."""
        embedding = self._get_embedding(query, is_query=True)
        if not embedding:
            return []

        try:
            results = self.collection.query(
                query_embeddings=[embedding],
                n_results=limit
            )

            episodes = []
            if results["ids"] and results["ids"][0]:
                for i in range(len(results["ids"][0])):
                    ep_id = results["ids"][0][i]
                    episodes.append({
                        "id": ep_id,
                        "text": results["documents"][0][i],
                        "metadata": results["metadatas"][0][i] if results["metadatas"] else {},
                        "distance": results["distances"][0][i] if results["distances"] else 0.0
                    })

                    # Update access count
                    self._update_access(ep_id)

            return episodes
        except Exception as e:
            print(f"Error searching episodes: {e}")
            return []

    def search_by_time_range(self, start_time: float, end_time: float,
                              limit: int = 20) -> List[Dict[str, Any]]:
        """Fast retrieval of episodes within a time range using temporal index."""
        try:
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute(
                "SELECT episode_id, timestamp, importance, summary, tags FROM episodes "
                "WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp DESC LIMIT ?",
                (start_time, end_time, limit)
            )
            episodes = []
            for row in cursor.fetchall():
                episodes.append({
                    "id": row[0],
                    "timestamp": row[1],
                    "importance": row[2],
                    "summary": row[3],
                    "tags": json.loads(row[4]) if row[4] else []
                })
            conn.close()
            return episodes
        except Exception as e:
            print(f"Error in time range search: {e}")
            return []

    def search_recent(self, hours: float = 24, limit: int = 10) -> List[Dict[str, Any]]:
        """Get episodes from the last N hours."""
        cutoff = time.time() - (hours * 3600)
        return self.search_by_time_range(cutoff, time.time(), limit)

    # ─────────────────────────────────────────────
    # EPISODE LINKING
    # ─────────────────────────────────────────────

    def link_episodes(self, episode_id_1: str, episode_id_2: str) -> bool:
        """Link two related episodes into a narrative chain."""
        try:
            conn = sqlite3.connect(self._db_path)
            # Get existing links
            cursor = conn.execute(
                "SELECT linked_to FROM episodes WHERE episode_id = ?", (episode_id_1,)
            )
            row = cursor.fetchone()
            if row:
                existing_links = row[0] or ""
                new_links = f"{existing_links},{episode_id_2}" if existing_links else episode_id_2
                conn.execute(
                    "UPDATE episodes SET linked_to = ? WHERE episode_id = ?",
                    (new_links, episode_id_1)
                )
                conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"Error linking episodes: {e}")
            return False

    def get_episode_chain(self, episode_id: str, max_depth: int = 5) -> List[str]:
        """Follow episode links to get a narrative chain."""
        chain = [episode_id]
        visited = {episode_id}

        try:
            conn = sqlite3.connect(self._db_path)
            current = episode_id
            for _ in range(max_depth):
                cursor = conn.execute(
                    "SELECT linked_to FROM episodes WHERE episode_id = ?", (current,)
                )
                row = cursor.fetchone()
                if not row or not row[0]:
                    break
                linked_ids = [lid.strip() for lid in row[0].split(',') if lid.strip()]
                for lid in linked_ids:
                    if lid not in visited:
                        chain.append(lid)
                        visited.add(lid)
                        current = lid
                        break
                else:
                    break
            conn.close()
        except Exception:
            pass

        return chain

    # ─────────────────────────────────────────────
    # REFLECTION SUMMARIES
    # ─────────────────────────────────────────────

    def store_reflection(self, cluster_id: str, summary: str, episode_count: int):
        """Store a reflection summary for a cluster of episodes."""
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute(
                "INSERT INTO reflections (cluster_id, summary, created_at, episode_count) VALUES (?,?,?,?)",
                (cluster_id, summary, time.time(), episode_count)
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"Error storing reflection: {e}")

    def get_reflections(self, limit: int = 5) -> List[Dict[str, Any]]:
        """Get recent reflection summaries."""
        try:
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute(
                "SELECT cluster_id, summary, created_at, episode_count FROM reflections ORDER BY created_at DESC LIMIT ?",
                (limit,)
            )
            results = []
            for row in cursor.fetchall():
                results.append({
                    "cluster_id": row[0], "summary": row[1],
                    "created_at": row[2], "episode_count": row[3]
                })
            conn.close()
            return results
        except Exception:
            return []

    # ─────────────────────────────────────────────
    # MAINTENANCE
    # ─────────────────────────────────────────────

    def _update_access(self, episode_id: str):
        """Update access count for an episode."""
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute(
                "UPDATE episodes SET access_count = access_count + 1 WHERE episode_id = ?",
                (episode_id,)
            )
            conn.commit()
            conn.close()
        except Exception:
            pass

    def get_stats(self) -> Dict[str, Any]:
        """Get episodic memory statistics."""
        try:
            count = self.collection.count()
            conn = sqlite3.connect(self._db_path)
            cursor = conn.execute("SELECT COUNT(*) FROM reflections")
            reflection_count = cursor.fetchone()[0]
            conn.close()
            return {
                "total_episodes": count,
                "total_reflections": reflection_count
            }
        except Exception:
            return {"total_episodes": 0, "total_reflections": 0}
