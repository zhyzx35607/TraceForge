from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class SavedQueryConflict(ValueError):
    """A saved query name already exists for this owner."""


class SavedQueryNotFound(KeyError):
    """The requested query does not exist for this owner."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _time_ns(value: str) -> int:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("from and until must be ISO datetimes") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    delta = parsed.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


def _owner(owner_id: str) -> str:
    if (not isinstance(owner_id, str) or not owner_id or len(owner_id) > 128
            or owner_id != owner_id.strip() or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)):
        raise ValueError("owner_id must be a non-empty string of at most 128 characters")
    return owner_id


def _name(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError("name must be text")
    value = name.strip()
    if not value or len(value) > 80 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("name must contain 1 to 80 printable characters")
    return value


def validate_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Return the compact trace-search filter shape accepted by the UI and API."""
    if not isinstance(filters, dict):
        raise TypeError("filters must be an object")
    allowed = {"search", "service", "from", "until", "status"}
    unknown = set(filters) - allowed
    if unknown:
        raise ValueError(f"unknown trace filter: {min(unknown)}")

    result: dict[str, Any] = {}
    search = filters.get("search")
    if search is not None and search != "":
        if not isinstance(search, str) or len(search) > 256:
            raise ValueError("search must be text of at most 256 characters")
        result["search"] = search.strip()

    service = filters.get("service")
    if service is not None and service != "":
        if not isinstance(service, str) or len(service) > 256:
            raise ValueError("service must be text of at most 256 characters")
        result["service"] = service.strip()

    for field in ("from", "until"):
        value = filters.get(field)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError(f"{field} must be an ISO datetime")
        _time_ns(value)
        result[field] = value
    if "from" in result and "until" in result and _time_ns(result["from"]) > _time_ns(result["until"]):
        raise ValueError("from cannot be later than until")

    status = filters.get("status")
    if status not in (None, "", "all"):
        if not isinstance(status, str) or status not in {"error", "ok"}:
            raise ValueError("status must be 'error' or 'ok'")
        result["status"] = status

    if len(_json(result)) > 2048:
        raise ValueError("filters are too large")
    return result


class SavedQueryStore:
    """Persist owner-scoped named trace filters and their audit history."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS saved_queries (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    name TEXT NOT NULL COLLATE NOCASE,
                    filters TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(owner_id, name)
                );
                CREATE INDEX IF NOT EXISTS saved_queries_owner ON saved_queries(owner_id, name);
                CREATE TABLE IF NOT EXISTS saved_query_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS saved_query_events_query ON saved_query_events(query_id, id);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, Any]:
        return {**dict(row), "filters": json.loads(row["filters"])}

    @staticmethod
    def _audit(db: sqlite3.Connection, query_id: str, owner_id: str,
               kind: str, payload: dict[str, Any], now: str) -> None:
        db.execute("INSERT INTO saved_query_events(query_id,owner_id,kind,payload,created_at) VALUES(?,?,?,?,?)",
                   (query_id, owner_id, kind, _json(payload), now))

    def list(self, owner_id: str) -> list[dict[str, Any]]:
        owner_id = _owner(owner_id)
        with self.connect() as db:
            return [self._record(row) for row in db.execute(
                "SELECT * FROM saved_queries WHERE owner_id=? ORDER BY name COLLATE NOCASE,id", (owner_id,))]

    def create(self, owner_id: str, name: str, filters: dict[str, Any]) -> dict[str, Any]:
        owner_id, name = _owner(owner_id), _name(name)
        filters = validate_filters(filters)
        query_id, now = uuid.uuid4().hex, _now()
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT INTO saved_queries VALUES(?,?,?,?,?,?)",
                           (query_id, owner_id, name, _json(filters), now, now))
                self._audit(db, query_id, owner_id, "saved_query.created", {"name": name, "filters": filters}, now)
                row = db.execute("SELECT * FROM saved_queries WHERE id=?", (query_id,)).fetchone()
                db.commit()
                return self._record(row)
        except sqlite3.IntegrityError as exc:
            raise SavedQueryConflict("a saved query with this name already exists") from exc

    def rename(self, owner_id: str, query_id: str, name: str) -> dict[str, Any]:
        owner_id, name = _owner(owner_id), _name(name)
        if not isinstance(query_id, str) or not re.fullmatch(r"[0-9a-f]{32}", query_id):
            raise SavedQueryNotFound(query_id)
        now = _now()
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM saved_queries WHERE id=? AND owner_id=?", (query_id, owner_id)).fetchone()
                if row is None:
                    db.rollback()
                    raise SavedQueryNotFound(query_id)
                db.execute("UPDATE saved_queries SET name=?,updated_at=? WHERE id=? AND owner_id=?",
                           (name, now, query_id, owner_id))
                self._audit(db, query_id, owner_id, "saved_query.renamed",
                            {"from": row["name"], "to": name}, now)
                updated = db.execute("SELECT * FROM saved_queries WHERE id=?", (query_id,)).fetchone()
                db.commit()
                return self._record(updated)
        except sqlite3.IntegrityError as exc:
            raise SavedQueryConflict("a saved query with this name already exists") from exc

    def delete(self, owner_id: str, query_id: str) -> None:
        owner_id = _owner(owner_id)
        if not isinstance(query_id, str) or not re.fullmatch(r"[0-9a-f]{32}", query_id):
            raise SavedQueryNotFound(query_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT name FROM saved_queries WHERE id=? AND owner_id=?", (query_id, owner_id)).fetchone()
            if row is None:
                db.rollback()
                raise SavedQueryNotFound(query_id)
            now = _now()
            self._audit(db, query_id, owner_id, "saved_query.deleted", {"name": row["name"]}, now)
            db.execute("DELETE FROM saved_queries WHERE id=? AND owner_id=?", (query_id, owner_id))
            db.commit()

    def events(self, owner_id: str, query_id: str | None = None) -> list[dict[str, Any]]:
        """Expose an owner's audit trail for verification and support."""
        owner_id = _owner(owner_id)
        with self.connect() as db:
            if query_id is None:
                rows = db.execute("SELECT * FROM saved_query_events WHERE owner_id=? ORDER BY id", (owner_id,))
            else:
                rows = db.execute("SELECT * FROM saved_query_events WHERE owner_id=? AND query_id=? ORDER BY id",
                                  (owner_id, query_id))
            return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]


def filter_spans(spans: list[dict[str, Any]], filters: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply the saved-query filter contract to normalized spans.

    ISO timestamps without an explicit UTC offset are interpreted as UTC.
    The range compares inclusively against each span's start timestamp.
    """
    filters = validate_filters(filters)
    matches = []
    for span in spans:
        service = filters.get("service")
        if service and str(span.get("service", "")).casefold() != service.casefold():
            continue
        search = filters.get("search", "").casefold()
        searchable = (span.get("service", ""), span.get("trace_id", ""))
        if search and not any(search in str(value).casefold() for value in searchable):
            continue
        failed = bool(span.get("error")) or span.get("status_code") == 2
        if filters.get("status") == "error" and not failed:
            continue
        if filters.get("status") == "ok" and failed:
            continue
        try:
            started = int(span.get("start_time_unix_nano", 0))
        except (TypeError, ValueError):
            started = 0
        if "from" in filters and started < _time_ns(filters["from"]):
            continue
        if "until" in filters and started > _time_ns(filters["until"]):
            continue
        matches.append(span)
    return matches
