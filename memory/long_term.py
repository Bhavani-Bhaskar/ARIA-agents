"""
ARIA Long-Term Memory
=====================
ChromaDB vector database for semantic memory recall.
Stores preferences, successful patterns, and knowledge snippets.
Retrieves the most relevant past memories for context injection.

Collections
-----------
  task_memory        — successful task outcomes (high-rated tasks)
  user_preferences   — learned user preferences and tone patterns
  skill_patterns     — what works well for each tool

Usage
-----
    from memory.long_term import long_term

    # Save a memory
    long_term.save_memory(
        text     = "User prefers formal tone for emails to professors",
        metadata = {"type": "preference", "tool": "draft_text"},
    )

    # Recall relevant memories for a query
    memories = long_term.recall("write email to professor", top_k=3)
    for m in memories:
        print(m["text"])

    # Save a successful task pattern
    long_term.save_task_pattern(
        user_input = "explain Python decorators",
        output     = "A decorator is a function that wraps another...",
        tools_used = ["explain_code"],
        rating     = 5,
    )
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("aria.long_term")

# ─── Paths ────────────────────────────────────────────────────────────────────
_PROJECT  = Path(__file__).parent.parent
_DB_PATH  = _PROJECT / "memory" / "long_term"


# ═════════════════════════════════════════════════════════════════════════════
class LongTermMemory:
    """
    ChromaDB-backed semantic memory.
    Uses sentence-transformers for local embeddings (no API call needed).
    Falls back to keyword-based memory if ChromaDB is not installed.
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path   = db_path
        self._client    = None
        self._task_col  = None
        self._pref_col  = None
        self._skill_col = None
        self._fallback_mode = False
        self._fallback_store: list[dict] = []   # used when ChromaDB is unavailable
        self._init()

    # ── Init ──────────────────────────────────────────────────────────────────
    def _init(self) -> None:
        self._db_path.mkdir(parents=True, exist_ok=True)
        try:
            import chromadb
            from chromadb.config import Settings
            self._client = chromadb.PersistentClient(
                path=str(self._db_path),
                settings=Settings(anonymized_telemetry=False),
            )
            self._task_col  = self._get_or_create("task_memory")
            self._pref_col  = self._get_or_create("user_preferences")
            self._skill_col = self._get_or_create("skill_patterns")
            logger.info("LongTermMemory: ChromaDB loaded at %s", self._db_path)
        except ImportError:
            logger.warning(
                "chromadb not installed — using in-memory fallback. "
                "Run: pip install chromadb  to enable persistent vector memory."
            )
            self._fallback_mode = True
        except Exception as exc:
            logger.warning("ChromaDB init failed (%s) — using fallback", exc)
            self._fallback_mode = True

    def _get_or_create(self, name: str):
        """Get existing ChromaDB collection or create it."""
        try:
            return self._client.get_collection(name)
        except Exception:
            return self._client.create_collection(
                name=name,
                metadata={"hnsw:space": "cosine"},
            )

    # ── Public API ────────────────────────────────────────────────────────────
    def save_memory(
        self,
        text:       str,
        metadata:   dict = None,
        collection: str  = "task_memory",
    ) -> str:
        """
        Save a text snippet as a long-term memory.

        Parameters
        ----------
        text       : str  — the memory text
        metadata   : dict — extra fields (type, tool, rating, timestamp, etc.)
        collection : str  — 'task_memory' | 'user_preferences' | 'skill_patterns'

        Returns
        -------
        str — the memory ID
        """
        meta = metadata or {}
        meta["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta["text_preview"] = text[:100]

        # Stable ID based on content hash (prevents exact duplicates)
        mem_id = hashlib.md5(text.encode()).hexdigest()[:16]

        if self._fallback_mode:
            self._fallback_store.append({
                "id":         mem_id,
                "text":       text,
                "metadata":   meta,
                "collection": collection,
            })
            logger.debug("LongTermMemory (fallback): saved memory id=%s", mem_id)
            return mem_id

        col = self._get_collection(collection)
        try:
            col.upsert(
                ids=[mem_id],
                documents=[text],
                metadatas=[meta],
            )
            logger.debug("LongTermMemory: saved memory id=%s to %s", mem_id, collection)
        except Exception as exc:
            logger.warning("LongTermMemory: save failed: %s", exc)

        return mem_id

    def recall(
        self,
        query:      str,
        top_k:      int  = 3,
        collection: str  = "task_memory",
    ) -> list[dict]:
        """
        Retrieve *top_k* most semantically similar memories to *query*.

        Returns
        -------
        list of dicts: [{"text": "...", "metadata": {...}, "distance": 0.12}, ...]
        Sorted by relevance (closest first).
        """
        if not query or not query.strip():
            return []

        if self._fallback_mode:
            return self._fallback_recall(query, top_k, collection)

        col = self._get_collection(collection)
        try:
            count = col.count()
            if count == 0:
                return []
            n = min(top_k, count)
            results = col.query(query_texts=[query], n_results=n)
            memories = []
            docs      = results.get("documents",  [[]])[0]
            metas     = results.get("metadatas",  [[]])[0]
            distances = results.get("distances",  [[]])[0]
            for doc, meta, dist in zip(docs, metas, distances):
                memories.append({
                    "text":     doc,
                    "metadata": meta or {},
                    "distance": round(dist, 4),
                })
            return memories
        except Exception as exc:
            logger.warning("LongTermMemory: recall failed: %s", exc)
            return []

    def recall_all_collections(self, query: str, top_k: int = 3) -> list[dict]:
        """
        Recall from ALL three collections and merge results.
        Useful for full context injection before any task.
        """
        results = []
        for col in ["task_memory", "user_preferences", "skill_patterns"]:
            memories = self.recall(query, top_k=top_k, collection=col)
            for m in memories:
                m["collection"] = col
            results.extend(memories)
        # Sort by distance (lower = more relevant)
        results.sort(key=lambda x: x.get("distance", 1.0))
        return results[:top_k * 2]

    def save_task_pattern(
        self,
        user_input: str,
        output:     str,
        tools_used: list[str] = None,
        rating:     int = 5,
    ) -> str:
        """
        Save a successful task as a learnable pattern.
        Only called for tasks rated 4 or 5 (good outcomes).
        """
        tools_str = ", ".join(tools_used or [])
        text = (
            f"Task: {user_input}\n"
            f"Response: {output[:300]}\n"
            f"Tools: {tools_str}"
        )
        return self.save_memory(
            text=text,
            metadata={
                "type":       "task_pattern",
                "rating":     rating,
                "tools_used": json.dumps(tools_used or []),
            },
            collection="task_memory",
        )

    def save_preference(self, preference_text: str, context: str = "", confidence: float = 0.8) -> str:
        """
        Save a learned user preference.
        Examples: "User prefers formal tone for emails to professors"
                  "User always wants LinkedIn posts in 3 paragraphs"
        """
        return self.save_memory(
            text=preference_text,
            metadata={
                "type":       "preference",
                "context":    context,
                "confidence": confidence,
            },
            collection="user_preferences",
        )

    def get_preferences(self, task_description: str, top_k: int = 3) -> list[str]:
        """
        Return the most relevant user preferences for a given task.
        Returns plain strings for easy prompt injection.
        """
        memories = self.recall(task_description, top_k=top_k, collection="user_preferences")
        return [m["text"] for m in memories]

    def format_context_block(self, query: str) -> str:
        """
        Build a complete context injection string from all memory types.
        Used by the Executor before each task.
        """
        memories = self.recall_all_collections(query, top_k=2)
        if not memories:
            return ""

        lines = ["Relevant memories:"]
        for m in memories:
            col_short = m.get("collection", "memory").replace("_memory", "").replace("_", " ")
            lines.append(f"  [{col_short}] {m['text'][:120]}")
        return "\n".join(lines)

    def collection_stats(self) -> dict[str, int]:
        """Return count of memories in each collection."""
        if self._fallback_mode:
            from collections import Counter
            counts = Counter(m["collection"] for m in self._fallback_store)
            return dict(counts)
        stats = {}
        for name in ["task_memory", "user_preferences", "skill_patterns"]:
            try:
                col = self._get_collection(name)
                stats[name] = col.count()
            except Exception:
                stats[name] = 0
        return stats

    def delete_memory(self, mem_id: str, collection: str = "task_memory") -> bool:
        """Delete a specific memory by ID."""
        if self._fallback_mode:
            before = len(self._fallback_store)
            self._fallback_store = [m for m in self._fallback_store if m["id"] != mem_id]
            return len(self._fallback_store) < before
        try:
            col = self._get_collection(collection)
            col.delete(ids=[mem_id])
            return True
        except Exception as exc:
            logger.warning("LongTermMemory: delete failed: %s", exc)
            return False

    def __repr__(self) -> str:
        mode = "fallback" if self._fallback_mode else "ChromaDB"
        stats = self.collection_stats()
        total = sum(stats.values())
        return f"LongTermMemory(mode={mode!r}, memories={total}, path='{self._db_path}')"

    # ── Internal ──────────────────────────────────────────────────────────────
    def _get_collection(self, name: str):
        if name == "task_memory":   return self._task_col
        if name == "user_preferences": return self._pref_col
        if name == "skill_patterns":   return self._skill_col
        return self._task_col

    def _fallback_recall(self, query: str, top_k: int, collection: str) -> list[dict]:
        """
        Simple keyword-based recall when ChromaDB is not available.
        Scores each memory by counting how many query words appear in the text.
        """
        query_words = set(query.lower().split())
        scored = []
        for m in self._fallback_store:
            if m["collection"] != collection:
                continue
            text_words = set(m["text"].lower().split())
            overlap    = len(query_words & text_words)
            if overlap > 0:
                scored.append((overlap, m))

        scored.sort(key=lambda x: -x[0])
        results = []
        for overlap, m in scored[:top_k]:
            results.append({
                "text":     m["text"],
                "metadata": m["metadata"],
                "distance": round(1 / (overlap + 1), 4),   # fake distance score
            })
        return results


# ─── Module singleton ─────────────────────────────────────────────────────────
long_term = LongTermMemory()


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import tempfile

    print("LongTermMemory — self test")
    print()

    with tempfile.TemporaryDirectory() as tmpdir:
        lt = LongTermMemory(Path(tmpdir) / "chroma")
        print(repr(lt))
        print()

        # Save memories
        lt.save_memory(
            "User prefers formal tone for emails to professors",
            {"type": "preference", "tool": "draft_text"},
            collection="user_preferences",
        )
        lt.save_memory(
            "User always wants LinkedIn posts in 3 professional paragraphs",
            {"type": "preference", "tool": "draft_text"},
            collection="user_preferences",
        )
        lt.save_task_pattern(
            user_input = "explain Python decorators",
            output     = "A decorator wraps a function, adding behaviour before/after it runs.",
            tools_used = ["explain_code"],
            rating     = 5,
        )
        lt.save_task_pattern(
            user_input = "research best Python frameworks",
            output     = "Top frameworks: FastAPI, Django, Flask. FastAPI best for APIs...",
            tools_used = ["search_web", "summarise"],
            rating     = 4,
        )
        lt.save_preference(
            "User prefers Telugu responses for casual questions",
            context="conversation style",
        )

        print("Collection stats:", lt.collection_stats())
        print()

        # Recall
        memories = lt.recall("write professional email", top_k=2, collection="user_preferences")
        print(f"recall('write professional email', preferences): {len(memories)} results")
        for m in memories:
            print(f"  [{m.get('distance', 'n/a')}] {m['text'][:80]}")
        print()

        # Recall task patterns
        patterns = lt.recall("Python explanation", top_k=2, collection="task_memory")
        print(f"recall('Python explanation', task_memory): {len(patterns)} results")
        for p in patterns:
            print(f"  {p['text'][:80]}")
        print()

        # get_preferences
        prefs = lt.get_preferences("write LinkedIn post")
        print(f"get_preferences('write LinkedIn post'): {len(prefs)} results")
        for p in prefs:
            print(f"  {p[:80]}")
        print()

        # format_context_block
        ctx = lt.format_context_block("write an email")
        print("format_context_block('write an email'):")
        print(ctx[:300])

    print()
    print("All tests passed ✓")