"""T-100 QA Memory: what people decided about earlier bugs, searched when a new bug is drafted.

Each ticket a person approves (real_bug) or rejects (not_a_bug) is saved with secrets removed and a vector of its words.
A new ticket draft then shows the most similar earlier decisions, and the Analysis Agent counts the real bugs Verixa
found in a module as part of that module's bug history.
Vectors: with EMBEDDING_MODEL empty, a local hashed word vector, so no bug text leaves the server. Set EMBEDDING_MODEL
(for example gemini/text-embedding-004) to use a provider through LiteLLM. On PostgreSQL with pgvector the search runs
in the database (memory_entries.embedding_vec); elsewhere it runs here over the project's newest entries.
Memory never stops the work it helps: every function here fails soft.
"""
import hashlib
import json
import logging
import math
import os
import re
from functools import lru_cache

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from agents.redact import hide_secrets

from .access import allow, project_of
from .agent_db import MemoryEntry
from .db import User, engine, get_db

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/memory")
DIM = 256          # fixed: the pgvector column is vector(256)
MAX_TEXT = 2000
TOP_K = 5
MIN_SIMILARITY = 0.35
SCAN = 2000        # shortcut: without pgvector only the newest SCAN entries are compared; use PostgreSQL past that


def _local_vector(value: str) -> list[float]:
    """Each word and each pair of neighbouring words adds to one of DIM slots. Similar bugs share words, so their
    vectors point the same way. Fast, private, and the same on every machine."""
    words = re.findall(r"[a-z][a-z0-9_]{2,}", value.lower())
    vector = [0.0] * DIM
    for token in words + [a + " " + b for a, b in zip(words, words[1:])]:
        digest = hashlib.sha256(token.encode()).digest()
        vector[int.from_bytes(digest[:4], "big") % DIM] += 1.0 if digest[4] % 2 else -1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [round(v / norm, 5) for v in vector]


def embed(value: str) -> list[float]:
    model = os.getenv("EMBEDDING_MODEL", "").strip()
    if model:
        try:
            import litellm
            data = litellm.embedding(model=model, input=[value[:MAX_TEXT]], dimensions=DIM).data[0]
            vector = data["embedding"] if isinstance(data, dict) else data.embedding
            if len(vector) == DIM:
                return vector
            log.warning("embedding model returned %s numbers, expected %s. Using the local vector", len(vector), DIM)
        except Exception as exc:
            log.warning("embedding model failed (%s). Using the local vector", type(exc).__name__)
    return _local_vector(value)


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


@lru_cache(maxsize=1)
def vector_ready() -> bool:
    """True when memory_entries has the pgvector column, so the search runs in the database."""
    if engine.dialect.name != "postgresql":
        return False
    return "embedding_vec" in {c["name"] for c in inspect(engine).get_columns("memory_entries")}


def remember(db: Session, project_id: int, repo: str, kind: str, value: str, module: str | None = None,
             pr_number: int | None = None, decision: str | None = None, user_id: int | None = None) -> int | None:
    """Adds one entry to the caller's transaction, secrets removed first. Returns its id, or None when memory failed."""
    try:
        clean = hide_secrets(value)[0][:MAX_TEXT]
        vector = embed(clean)
        with db.begin_nested():  # a memory failure rolls back only itself, never the decision being saved
            entry = MemoryEntry(project_id=project_id, repo=repo, kind=kind, text=clean, module=module or None,
                                pr_number=pr_number, decision=decision, user_id=user_id, embedding=json.dumps(vector))
            db.add(entry)
            db.flush()
            if vector_ready():
                db.execute(text("UPDATE memory_entries SET embedding_vec = CAST(:v AS vector) WHERE id = :id"),
                           {"v": json.dumps(vector), "id": entry.id})
        return entry.id
    except Exception as exc:
        log.warning("could not save to QA Memory: %s", exc)
        return None


def similar(db: Session, project_id: int, value: str, kinds: tuple[str, ...] = ("real_bug", "not_a_bug"),
            limit: int = TOP_K) -> list[dict]:
    """The earlier entries most like this text, best first, above MIN_SIMILARITY. [] when memory is unavailable."""
    try:
        query = embed(hide_secrets(value)[0][:MAX_TEXT])
        if vector_ready():
            rows = db.execute(text(
                "SELECT id, 1 - (embedding_vec <=> CAST(:q AS vector)) AS score FROM memory_entries "
                "WHERE project_id = :p AND kind = ANY(:k) AND embedding_vec IS NOT NULL "
                "ORDER BY embedding_vec <=> CAST(:q AS vector) LIMIT :n"),
                {"q": json.dumps(query), "p": project_id, "k": list(kinds), "n": limit}).all()
            scores = {r.id: float(r.score) for r in rows}
            entries = db.scalars(select(MemoryEntry).where(MemoryEntry.id.in_(scores))).all()
        else:
            entries = db.scalars(select(MemoryEntry).where(MemoryEntry.project_id == project_id, MemoryEntry.kind.in_(kinds))
                                 .order_by(MemoryEntry.id.desc()).limit(SCAN)).all()
            scores = {e.id: cosine(query, json.loads(e.embedding)) for e in entries}
        found = [{**entry_json(e), "similarity": round(scores[e.id], 3)} for e in entries
                 if scores.get(e.id, 0) >= MIN_SIMILARITY]
        return sorted(found, key=lambda e: -e["similarity"])[:limit]
    except Exception as exc:
        log.warning("QA Memory search failed: %s", exc)
        return []


def real_bugs_in_module(repo: str, module: str) -> int:
    """How many real bugs people confirmed in this module. The Analysis Agent adds it to the module's bug history."""
    from .db import SessionLocal
    try:
        with SessionLocal() as db:
            return db.scalar(select(func.count()).select_from(MemoryEntry).where(
                MemoryEntry.repo == repo, MemoryEntry.module == module, MemoryEntry.kind == "real_bug")) or 0
    except Exception:
        return 0


def entry_json(e: MemoryEntry) -> dict:
    return {"id": e.id, "kind": e.kind, "module": e.module, "pr_number": e.pr_number, "text": e.text,
            "decision": e.decision, "created_at": e.created_at.isoformat() if e.created_at else None}


@router.get("")
def entries(q: str = Query("", max_length=300), kind: str | None = Query(None, pattern="^(real_bug|not_a_bug)$"),
            user: User = allow("read"), db: Session = Depends(get_db)):
    """The Memory page: the newest 50 entries, or with q the 20 most like it (scored), of the signed-in project."""
    project = project_of(db, user)
    if not project:
        return {"items": [], "total": 0}
    kinds = (kind,) if kind else ("real_bug", "not_a_bug")
    where = (MemoryEntry.project_id == project.id, MemoryEntry.kind.in_(kinds))
    total = db.scalar(select(func.count()).select_from(MemoryEntry).where(*where)) or 0
    if q.strip():
        return {"items": similar(db, project.id, q, kinds, limit=20), "total": total}
    rows = db.scalars(select(MemoryEntry).where(*where).order_by(MemoryEntry.id.desc()).limit(50)).all()
    return {"items": [entry_json(e) for e in rows], "total": total}
