"""Where the Planner keeps its conversation history.

Each finished request becomes one Turn: a short summary (question, metrics, periods, status),
never the data rows or the report text. MEMORY_BACKEND picks the store:
    file       (default) JSON lines under logs/, for local development
    firestore  users/{user_id}/turns/{request_id} in Firestore, for Cloud Run
"""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]
TTL_DAYS = int(os.environ.get("MEMORY_TTL_DAYS", "30"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Turn(BaseModel):
    """One finished request, as later questions see it."""

    user_id: str
    chat_id: str
    request_id: str
    created_at: datetime = Field(default_factory=_now)
    expire_at: datetime = Field(default_factory=lambda: _now() + timedelta(days=TTL_DAYS))
    question: str
    interpreted_question: str
    intent: str | None = None
    status: str
    message: str = ""
    metrics: list[str] = Field(default_factory=list)
    # [{"start": "2026-11-16", "end": "2026-11-23"}], end exclusive; only periods the Planner resolved.
    periods: list[dict[str, str]] = Field(default_factory=list)
    report_title: str | None = None


class MemoryStore(Protocol):
    async def add(self, turn: Turn) -> None: ...

    async def chat_turns(self, user_id: str, chat_id: str, limit: int) -> list[Turn]:
        """The latest turns of one chat, newest first."""

    async def user_turns(self, user_id: str, limit: int) -> list[Turn]:
        """The user's latest turns across all chats, newest first."""

    async def delete_turns(self, user_id: str, chat_id: str | None = None) -> int:
        """Forget one chat of the user, or all of the user's turns when chat_id is None."""


class FileStore:
    """JSON lines on local disk. Fine for one process; not for Cloud Run."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("MEMORY_PATH") or ROOT / "logs" / "memory.jsonl")

    def _read(self) -> list[Turn]:
        if not self.path.exists():
            return []
        now = _now()
        turns = [Turn.model_validate_json(line) for line in self.path.read_text().splitlines() if line.strip()]
        return [turn for turn in turns if turn.expire_at > now]

    def _write(self, turn: Turn) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as f:
            f.write(turn.model_dump_json() + "\n")

    async def add(self, turn: Turn) -> None:
        await asyncio.to_thread(self._write, turn)

    async def chat_turns(self, user_id: str, chat_id: str, limit: int) -> list[Turn]:
        turns = await asyncio.to_thread(self._read)
        mine = [t for t in turns if t.user_id == user_id and t.chat_id == chat_id]
        return sorted(mine, key=lambda t: t.created_at, reverse=True)[:limit]

    async def user_turns(self, user_id: str, limit: int) -> list[Turn]:
        turns = await asyncio.to_thread(self._read)
        mine = [t for t in turns if t.user_id == user_id]
        return sorted(mine, key=lambda t: t.created_at, reverse=True)[:limit]

    def _delete(self, user_id: str, chat_id: str | None) -> int:
        if not self.path.exists():
            return 0
        kept, removed = [], 0
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            turn = Turn.model_validate_json(line)
            if turn.user_id == user_id and (chat_id is None or turn.chat_id == chat_id):
                removed += 1
            else:
                kept.append(line)
        if removed:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text("".join(line + "\n" for line in kept))
            tmp.replace(self.path)
        return removed

    async def delete_turns(self, user_id: str, chat_id: str | None = None) -> int:
        return await asyncio.to_thread(self._delete, user_id, chat_id)


class FirestoreStore:
    """users/{user_id}/turns/{request_id}. Both reads use single-field indexes only, so no
    index needs to be created by hand. expire_at can drive a Firestore TTL policy."""

    def __init__(self):
        from google.cloud import firestore

        self._firestore = firestore
        self.db = firestore.AsyncClient(
            project=os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("VERTEXAI_PROJECT") or None,
            database=os.environ.get("FIRESTORE_DATABASE", "(default)"),
        )

    def _turns(self, user_id: str):
        return self.db.collection("users").document(user_id.replace("/", "_")).collection("turns")

    async def add(self, turn: Turn) -> None:
        data = turn.model_dump(mode="json")
        data["created_at"], data["expire_at"] = turn.created_at, turn.expire_at  # Firestore timestamps
        await self._turns(turn.user_id).document(turn.request_id).set(data)

    @staticmethod
    def _turn(snapshot) -> Turn:
        return Turn.model_validate(snapshot.to_dict())

    async def chat_turns(self, user_id: str, chat_id: str, limit: int) -> list[Turn]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self._turns(user_id).where(filter=FieldFilter("chat_id", "==", chat_id))
        turns = [self._turn(doc) async for doc in query.stream()]
        now = _now()
        turns = [t for t in turns if t.expire_at > now]
        return sorted(turns, key=lambda t: t.created_at, reverse=True)[:limit]

    async def user_turns(self, user_id: str, limit: int) -> list[Turn]:
        query = (self._turns(user_id)
                 .order_by("created_at", direction=self._firestore.Query.DESCENDING).limit(limit))
        now = _now()
        return [turn for turn in [self._turn(doc) async for doc in query.stream()] if turn.expire_at > now]

    async def delete_turns(self, user_id: str, chat_id: str | None = None) -> int:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self._turns(user_id)
        if chat_id is not None:
            query = query.where(filter=FieldFilter("chat_id", "==", chat_id))
        refs = [doc.reference async for doc in query.stream()]
        for i in range(0, len(refs), 400):  # a Firestore batch takes at most 500 writes
            batch = self.db.batch()
            for ref in refs[i:i + 400]:
                batch.delete(ref)
            await batch.commit()
        return len(refs)


_default: MemoryStore | None = None


def default_store() -> MemoryStore:
    global _default
    if _default is None:
        backend = os.environ.get("MEMORY_BACKEND", "file").strip().lower()
        _default = FirestoreStore() if backend == "firestore" else FileStore()
    return _default


def json_summary(turns: list[Turn]) -> str:
    """What the rewriter sees of earlier turns: oldest first, no timestamps beyond the date."""
    rows = []
    for turn in reversed(turns):
        row = turn.model_dump(mode="json", include={"request_id", "chat_id", "question", "interpreted_question",
                                                   "intent", "status", "message", "metrics", "periods",
                                                   "report_title"})
        row["asked_on"] = turn.created_at.date().isoformat()
        rows.append(row)
    return json.dumps(rows, ensure_ascii=False)
