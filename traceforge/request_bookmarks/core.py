from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_TRACE_ID = re.compile(r"^[0-9a-fA-F]{32}$")
_METADATA_FIELDS = {
    "started_at", "entry_service", "service", "status", "http_status_code",
    "duration_ms", "path", "span_count",
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class RequestBookmarks:
    """Persist request bookmarks and their audit trail in the TraceForge SQLite DB."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS request_bookmarks (
                    trace_id TEXT PRIMARY KEY,
                    metadata TEXT NOT NULL,
                    note TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS request_bookmark_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS request_bookmark_events_trace
                    ON request_bookmark_events(trace_id,id);
            """)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _trace_id(trace_id: str) -> str:
        if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
            raise ValueError("trace_id 必须是 32 位十六进制值")
        return trace_id.lower()

    @staticmethod
    def _metadata(metadata: dict) -> dict:
        """Keep only the small request summary needed by the bookmark list."""
        from ..retrieval import redact

        result = {}
        for key in _METADATA_FIELDS:
            value = metadata.get(key)
            if value is None:
                continue
            if key in {"http_status_code", "span_count"}:
                try:
                    result[key] = int(value)
                except (TypeError, ValueError):
                    continue
            elif key == "duration_ms":
                try:
                    result[key] = max(0, float(value))
                except (TypeError, ValueError):
                    continue
            else:
                result[key] = redact(str(value)).strip()[:300]
        return result

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "trace_id": row["trace_id"],
            **json.loads(row["metadata"]),
            "note": row["note"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _event(db: sqlite3.Connection, trace_id: str, kind: str, payload: dict) -> None:
        db.execute(
            "INSERT INTO request_bookmark_events(trace_id,kind,payload,created_at) VALUES(?,?,?,?)",
            (trace_id, kind, _encode(payload), _now()),
        )

    def save(self, trace_id: str, note: str, *, metadata: dict) -> dict:
        trace_id = self._trace_id(trace_id)
        if not isinstance(note, str):
            raise TypeError("备注必须是文本")
        from ..retrieval import redact

        note = redact(note).strip()
        if len(note) > 300:
            raise ValueError("备注最多 300 个字符")
        summary = self._metadata(metadata)
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not db.execute("SELECT 1 FROM trace_spans WHERE trace_id=? LIMIT 1", (trace_id,)).fetchone():
                    raise KeyError(trace_id)
                previous = db.execute(
                    "SELECT metadata,note,created_at FROM request_bookmarks WHERE trace_id=?", (trace_id,)
                ).fetchone()
                if previous:
                    old_metadata = json.loads(previous["metadata"])
                    old_note = previous["note"]
                    if old_metadata != summary or old_note != note:
                        db.execute(
                            "UPDATE request_bookmarks SET metadata=?,note=?,updated_at=? WHERE trace_id=?",
                            (_encode(summary), note, now, trace_id),
                        )
                        self._event(db, trace_id, "request_bookmark.updated", {
                            "metadata_changed": old_metadata != summary,
                            "note_changed": old_note != note,
                        })
                else:
                    db.execute(
                        "INSERT INTO request_bookmarks(trace_id,metadata,note,created_at,updated_at) VALUES(?,?,?,?,?)",
                        (trace_id, _encode(summary), note, now, now),
                    )
                    self._event(db, trace_id, "request_bookmark.created", {
                        "metadata_fields": sorted(summary),
                        "note_sha256": hashlib.sha256(note.encode()).hexdigest(),
                    })
                row = db.execute("SELECT * FROM request_bookmarks WHERE trace_id=?", (trace_id,)).fetchone()
                result = self._row(row)
                db.commit()
                return result
            except BaseException:
                db.rollback()
                raise

    def get(self, trace_id: str) -> dict | None:
        trace_id = self._trace_id(trace_id)
        with self._connect() as db:
            return self._row(db.execute("SELECT * FROM request_bookmarks WHERE trace_id=?", (trace_id,)).fetchone())

    def list(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM request_bookmarks ORDER BY updated_at DESC,trace_id")
            return [self._row(row) for row in rows]

    def delete(self, trace_id: str) -> bool:
        trace_id = self._trace_id(trace_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT 1 FROM request_bookmarks WHERE trace_id=?", (trace_id,)).fetchone()
                if not row:
                    db.commit()
                    return False
                db.execute("DELETE FROM request_bookmarks WHERE trace_id=?", (trace_id,))
                self._event(db, trace_id, "request_bookmark.deleted", {})
                db.commit()
                return True
            except BaseException:
                db.rollback()
                raise
