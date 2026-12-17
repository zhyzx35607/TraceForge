from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def patch_digest(patches: list[dict]) -> str:
    return hashlib.sha256(encode(patches).encode()).hexdigest()


def sanitized(value: Any) -> Any:
    from .retrieval import redact
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: sanitized(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitized(item) for item in value]
    return value


class ConflictError(ValueError):
    pass


class LeaseLostError(RuntimeError):
    pass


_job_context: ContextVar[dict | None] = ContextVar("traceforge_job_context", default=None)


TERMINAL = {"completed", "failed", "cancelled", "rejected"}
TRANSITIONS = {
    "queued": {"investigating", "cancelled", "failed"},
    "investigating": {"awaiting_approval", "completed", "cancelled", "failed"},
    "awaiting_approval": {"verifying", "rejected", "cancelled", "failed"},
    "verifying": {"completed", "failed", "cancelled"},
}


class Store:
    """Connection-per-operation SQLite WAL store with transactional job leases.

    Transitions, state updates, and audit events commit together. A single machine
    deployment can run several worker loops; SQLite is not a distributed queue.
    """

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
                    title TEXT NOT NULL, query TEXT NOT NULL, mode TEXT NOT NULL,
                    status TEXT NOT NULL, state TEXT NOT NULL DEFAULT '{}',
                    error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE, request_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id),
                    kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_run ON events(run_id,id);
                CREATE TABLE IF NOT EXISTS jobs (
                    run_id TEXT NOT NULL REFERENCES runs(id), phase TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', owner TEXT,
                    lease_until REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(run_id,phase)
                );
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
                    run_id TEXT NOT NULL UNIQUE REFERENCES runs(id), summary TEXT NOT NULL,
                    evidence_ids TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trace_imports (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL,
                    accepted INTEGER NOT NULL, rejected INTEGER NOT NULL, summary TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trace_spans (
                    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, import_id TEXT NOT NULL,
                    start_time_unix_nano INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(trace_id, span_id)
                );
                CREATE INDEX IF NOT EXISTS trace_spans_start ON trace_spans(start_time_unix_nano);
                CREATE INDEX IF NOT EXISTS trace_spans_trace ON trace_spans(trace_id, start_time_unix_nano);
                CREATE TABLE IF NOT EXISTS span_annotations (
                    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, data TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(trace_id,span_id),
                    FOREIGN KEY(trace_id,span_id) REFERENCES trace_spans(trace_id,span_id)
                );
                CREATE TABLE IF NOT EXISTS span_notes (
                    id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, span_id TEXT NOT NULL,
                    body TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    FOREIGN KEY(trace_id,span_id) REFERENCES trace_spans(trace_id,span_id)
                );
                CREATE INDEX IF NOT EXISTS span_notes_span ON span_notes(trace_id,span_id,created_at,id);
                CREATE TABLE IF NOT EXISTS investigations (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, owner TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS investigation_spans (
                    investigation_id TEXT NOT NULL REFERENCES investigations(id) ON DELETE CASCADE,
                    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, position INTEGER NOT NULL,
                    PRIMARY KEY(investigation_id,trace_id,span_id),
                    FOREIGN KEY(trace_id,span_id) REFERENCES trace_spans(trace_id,span_id)
                );
                CREATE INDEX IF NOT EXISTS investigation_spans_order
                    ON investigation_spans(investigation_id,position);
                CREATE TABLE IF NOT EXISTS investigation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, object_type TEXT NOT NULL,
                    object_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS investigation_events_object
                    ON investigation_events(object_type,object_id,id);
                PRAGMA user_version=1;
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

    @contextmanager
    def transaction(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @contextmanager
    def fenced_job(self, run_id: str, phase: str, owner: str):
        """Fence worker writes; ContextVars also propagate through asyncio.to_thread."""
        token = _job_context.set({"run_id": run_id, "phase": phase, "owner": owner})
        try:
            yield
        finally:
            _job_context.reset(token)

    @staticmethod
    def _check_fence(db, run_id: str):
        job = _job_context.get()
        if not job or job["run_id"] != run_id:
            return
        row = db.execute("SELECT owner,status,lease_until FROM jobs WHERE run_id=? AND phase=?",
                         (run_id, job["phase"])).fetchone()
        if not row or row["owner"] != job["owner"] or row["status"] != "running" or row["lease_until"] <= time.time():
            raise LeaseLostError("任务租约已失效；旧 worker 不再允许写入状态或事件")

    def current_lease_valid(self, run_id: str) -> bool:
        try:
            with self.connect() as db:
                self._check_fence(db, run_id)
            return True
        except LeaseLostError:
            return False

    @staticmethod
    def _run(row) -> dict | None:
        if row is None:
            return None
        result = dict(row)
        result["state"] = json.loads(result["state"])
        result.pop("request_hash", None)
        result.pop("idempotency_key", None)
        return result

    @staticmethod
    def _event(db, run_id: str, kind: str, payload: dict) -> dict:
        # Import lazily to keep initialization independent of adapter modules.
        payload = sanitized(payload)
        now = utcnow()
        cursor = db.execute("INSERT INTO events(run_id,kind,payload,created_at) VALUES(?,?,?,?)",
                            (run_id, kind, encode(payload), now))
        return {"id": cursor.lastrowid, "run_id": run_id, "kind": kind, "payload": payload, "created_at": now}

    def get_project(self, project_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT data FROM projects WHERE id=?", (project_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def list_projects(self) -> list[dict]:
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM projects ORDER BY created_at DESC")]

    def create_project(self, data: dict) -> dict:
        result = {**data, "id": uuid.uuid4().hex, "created_at": utcnow()}
        with self.transaction() as db:
            db.execute("INSERT INTO projects VALUES(?,?,?)", (result["id"], encode(result), result["created_at"]))
        return result

    def create_run(self, data: dict, idempotency_key: str | None = None) -> dict:
        from .retrieval import redact
        data = {**data, "query": redact(data["query"])}
        request_hash = hashlib.sha256(encode(data).encode()).hexdigest()
        with self.transaction() as db:
            if idempotency_key:
                previous = db.execute("SELECT * FROM runs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if previous:
                    if previous["request_hash"] != request_hash:
                        raise ConflictError("Idempotency-Key 已用于不同的请求")
                    return self._run(previous)
            run_id, now = uuid.uuid4().hex, utcnow()
            db.execute("""INSERT INTO runs(id,project_id,title,query,mode,status,state,created_at,updated_at,
                       idempotency_key,request_hash) VALUES(?,?,?,?,?,'queued',?,?,?,?,?)""",
                       (run_id, data["project_id"], data["title"], data["query"], data["mode"], encode({"swarm_branches": data["swarm_branches"]} if data.get("swarm_branches") else {}), now, now,
                        idempotency_key, request_hash))
            self._event(db, run_id, "run.created", {"mode": data["mode"], "status": "queued", "swarm_branches": data.get("swarm_branches")})
            db.execute("INSERT INTO jobs(run_id,phase) VALUES(?,'investigate')", (run_id,))
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def get_run(self, run_id: str) -> dict | None:
        with self.connect() as db:
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def report_snapshot(self, run_id: str) -> dict | None:
        """Read state and its event boundary from one WAL snapshot, without a write lock."""
        with self.connect() as db:
            db.execute("BEGIN")
            try:
                run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
                if run is None:
                    return None
                project = db.execute("SELECT data FROM projects WHERE id=?", (run["project_id"],)).fetchone()
                # A portable report never needs arbitrary event payloads or the
                # entire historical event table in memory. Keep the latest boundary.
                rows = db.execute("SELECT id,kind,created_at FROM events WHERE run_id=? "
                                  "ORDER BY id DESC LIMIT 1001", (run_id,)).fetchall()
                return {"run": run, "project": json.loads(project[0]) if project else {},
                        "events": [dict(row) for row in reversed(rows[:1000])],
                        "events_truncated": len(rows) > 1000}
            finally:
                db.rollback()

    def list_runs(self) -> list[dict]:
        with self.connect() as db:
            return [self._run(row) for row in db.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 200")]

    def update_run(self, run_id: str, *, status: str | None = None, state: dict | None = None,
                   error: str | None = None, audit: tuple[str, dict] | None = None) -> dict:
        from .retrieval import redact
        with self.transaction() as db:
            self._check_fence(db, run_id)
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not run:
                raise KeyError(run_id)
            if run["status"] in TERMINAL:
                return run
            old_status = run["status"]
            if status and status != old_status and status not in TRANSITIONS.get(old_status, set()):
                raise ConflictError(f"非法状态转换：{old_status} -> {status}")
            merged = {**run["state"], **(state or {})}
            # Avoid writing secrets included in model/tool output.
            merged = sanitized(merged)
            now = utcnow()
            db.execute("UPDATE runs SET status=?,state=?,error=?,updated_at=? WHERE id=?",
                       (status or old_status, encode(merged), redact(error) if error else run["error"], now, run_id))
            if audit:
                self._event(db, run_id, *audit)
            if status and status != old_status:
                self._event(db, run_id, "run.status", {"from": old_status, "to": status})
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def add_event(self, run_id: str, kind: str, payload: dict) -> dict:
        with self.transaction() as db:
            self._check_fence(db, run_id)
            return self._event(db, run_id, kind, payload)

    def events(self, run_id: str, after: int = 0) -> list[dict]:
        with self.connect() as db:
            return [{**dict(r), "payload": json.loads(r["payload"])} for r in db.execute(
                "SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT 1000", (run_id, after))]

    def decide(self, run_id: str, decision: str, digest: str) -> dict:
        with self.transaction() as db:
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not run:
                raise KeyError(run_id)
            state = run["state"]
            if run["status"] != "awaiting_approval":
                raise ConflictError("任务当前不在等待审批状态")
            diagnosis = state.get("diagnosis", {})
            seen = state.get("seen_evidence_ids", [])
            if state.get("swarm"):
                candidate = next((row for row in state["swarm"]["candidates"] if row["patch_digest"] == digest), None)
                if candidate is None:
                    raise ConflictError("补丁摘要不一致，请刷新后重新审阅")
                diagnosis = candidate["diagnosis"]
                branch = next(row for row in state["swarm"]["branches"] if row["id"] == candidate["branch_id"])
                seen = branch["evidence_ids"]
            elif digest != state.get("patch_digest"):
                raise ConflictError("补丁摘要不一致，请刷新后重新审阅")
            patches = diagnosis.get("patches", [])
            if not patches or digest != patch_digest(patches):
                raise ConflictError("补丁摘要不一致，请刷新后重新审阅")
            now = utcnow()
            state = {**state, "diagnosis": diagnosis, "seen_evidence_ids": seen, "patch_digest": digest,
                     "approval": {"decision": decision, "patch_digest": digest, "approved_at": now}}
            status = "verifying" if decision == "approve" else "rejected"
            db.execute("UPDATE runs SET status=?,state=?,updated_at=? WHERE id=?", (status, encode(state), now, run_id))
            self._event(db, run_id, "approval.decided", {"decision": decision, "patch_digest": digest})
            self._event(db, run_id, "run.status", {"from": run["status"], "to": status})
            if decision == "approve":
                db.execute("INSERT OR IGNORE INTO jobs(run_id,phase) VALUES(?,'verify')", (run_id,))
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def claim_job(self, owner: str, lease_seconds: float = 30) -> dict | None:
        def find_job(db, now):
            return db.execute("""SELECT jobs.* FROM jobs JOIN runs ON runs.id=jobs.run_id
                              WHERE (jobs.status='pending' OR (jobs.status='running' AND jobs.lease_until<?))
                              AND ((jobs.phase='investigate' AND runs.status IN ('queued','investigating'))
                                   OR (jobs.phase='verify' AND runs.status='verifying'))
                              ORDER BY runs.created_at LIMIT 1""", (now,)).fetchone()

        with self.connect() as db:
            if find_job(db, time.time()) is None:
                return None

        with self.transaction() as db:
            # Terminal runs cannot execute orphaned pending work.
            db.execute("""UPDATE jobs SET status='done' WHERE status!='done' AND run_id IN
                       (SELECT id FROM runs WHERE status IN ('completed','failed','cancelled','rejected'))""")
            row = find_job(db, time.time())
            if row is None:
                return None
            result = dict(row)
            now = time.time()
            db.execute("UPDATE jobs SET status='running',owner=?,lease_until=?,attempts=attempts+1 WHERE run_id=? AND phase=?",
                       (owner, now + lease_seconds, row["run_id"], row["phase"]))
            if result["attempts"]:
                self._event(db, row["run_id"], "run.recovered", {"phase": row["phase"], "attempt": result["attempts"] + 1})
            return {**result, "owner": owner, "attempts": result["attempts"] + 1}

    def renew_job(self, run_id: str, phase: str, owner: str, lease_seconds: float = 30) -> bool:
        with self.transaction() as db:
            now = time.time()
            return db.execute("""UPDATE jobs SET lease_until=? WHERE run_id=? AND phase=? AND owner=?
                              AND status='running' AND lease_until>?""",
                              (now + lease_seconds, run_id, phase, owner, now)).rowcount == 1

    def finish_job(self, run_id: str, phase: str, owner: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE jobs SET status='done',lease_until=0 WHERE run_id=? AND phase=? AND owner=? AND lease_until>?",
                       (run_id, phase, owner, time.time()))

    def release_owner(self, owner: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE jobs SET lease_until=0 WHERE owner=? AND status='running'", (owner,))

    def save_memory(self, project_id: str, run_id: str, summary: str, evidence_ids: list[str]) -> None:
        from .retrieval import redact
        with self.transaction() as db:
            self._check_fence(db, run_id)
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not run or run["project_id"] != project_id or run["status"] != "completed" or not run["state"].get(
                    "verification", {}).get("regression_fixed"):
                raise ConflictError("只有已完成且通过修复验证的任务可以保存记忆")
            db.execute("INSERT OR IGNORE INTO memories VALUES(?,?,?,?,?,?)",
                       (uuid.uuid4().hex, project_id, run_id, redact(summary), encode(evidence_ids), utcnow()))

    def complete_verification(self, run_id: str, result: dict) -> dict:
        """Commit the result, completion event and verified memory as one unit."""
        with self.transaction() as db:
            self._check_fence(db, run_id)
            run = self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            if not run:
                raise KeyError(run_id)
            if run["status"] in TERMINAL:
                return run
            if run["status"] != "verifying":
                raise ConflictError("任务尚未进入验证阶段")
            result = sanitized(result)
            state = {**run["state"], "verification": result, "phase": "completed"}
            now = utcnow()
            db.execute("UPDATE runs SET status='completed',state=?,updated_at=? WHERE id=?",
                       (encode(state), now, run_id))
            self._event(db, run_id, "verification.completed", {
                "regression_fixed": result["regression_fixed"], "baseline_exit": result["baseline"]["exit_code"],
                "patched_exit": result["patched"]["exit_code"]})
            self._event(db, run_id, "run.status", {"from": "verifying", "to": "completed"})
            if result["regression_fixed"]:
                diagnosis = state["diagnosis"]
                db.execute("INSERT OR IGNORE INTO memories VALUES(?,?,?,?,?,?)",
                           (uuid.uuid4().hex, run["project_id"], run_id, diagnosis["summary"],
                            encode(diagnosis["evidence_ids"]), now))
            return self._run(db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())

    def memories(self, project_id: str) -> list[dict]:
        with self.connect() as db:
            return [{**dict(r), "evidence_ids": json.loads(r["evidence_ids"])} for r in db.execute(
                "SELECT * FROM memories WHERE project_id=? ORDER BY created_at DESC LIMIT 100", (project_id,))]

    def metrics(self) -> dict:
        with self.connect() as db:
            rows = list(db.execute("SELECT status,state FROM runs"))
        states = [json.loads(r["state"]) for r in rows]
        result = {"total_runs": len(rows), "completed_runs": sum(r["status"] == "completed" for r in rows),
                  "verified_fixes": sum(r["status"] == "completed" and bool(
                      s.get("verification", {}).get("regression_fixed")) for r, s in zip(rows, states, strict=True)),
                  "failed_runs": sum(r["status"] == "failed" for r in rows),
                  "approval_pending": sum(r["status"] == "awaiting_approval" for r in rows)}
        for key in ("provider_calls", "input_tokens", "output_tokens"):
            result[key] = sum(int(s.get("usage", {}).get(key, 0)) for s in states)
        return result

    def import_trace_spans(self, spans: list[dict], summary: dict) -> dict:
        """Persist imported spans and their audit summary in one SQLite transaction."""
        from .request_replay import sanitize_trace_span

        import_id = uuid.uuid4().hex
        created_at = utcnow()
        accepted = int(summary.get("accepted", len(spans)))
        rejected = int(summary.get("rejected", 0))
        safe_spans = [sanitized(sanitize_trace_span(span)) for span in spans]
        safe_summary = sanitized(summary)
        with self.transaction() as db:
            db.execute("INSERT INTO trace_imports VALUES(?,?,?,?,?,?)",
                       (import_id, "trace.imported", created_at, accepted, rejected, encode(safe_summary)))
            db.executemany(
                """INSERT INTO trace_spans(trace_id,span_id,import_id,start_time_unix_nano,data)
                   VALUES(?,?,?,?,?) ON CONFLICT(trace_id,span_id) DO UPDATE SET
                   import_id=excluded.import_id,start_time_unix_nano=excluded.start_time_unix_nano,data=excluded.data""",
                [(span["trace_id"], span["span_id"], import_id, span["start_time_unix_nano"], encode(span))
                 for span in safe_spans],
            )
        return {"import_id": import_id, "created_at": created_at, "accepted": accepted, "rejected": rejected}

    def trace_spans(self) -> list[dict]:
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM trace_spans ORDER BY start_time_unix_nano,trace_id,span_id")]

    def trace_details(self, trace_id: str) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("""SELECT s.data,a.data AS annotation FROM trace_spans s
                LEFT JOIN span_annotations a USING(trace_id,span_id)
                WHERE s.trace_id=? ORDER BY s.start_time_unix_nano,s.span_id""", (trace_id,))
            spans = [{**json.loads(row["data"]), **self._annotation(json.loads(row["annotation"]) if row["annotation"] else None)}
                     for row in rows]
            notes = db.execute("""SELECT span_id,id,trace_id,body,created_at,updated_at FROM span_notes
                WHERE trace_id=? ORDER BY created_at,id""", (trace_id,))
            notes_by_span: dict[str, list[dict]] = {}
            for note in notes:
                notes_by_span.setdefault(note["span_id"], []).append({
                    key: note[key] for key in ("id", "body", "created_at", "updated_at")
                })
            for span in spans:
                span["span_notes"] = notes_by_span.get(span["span_id"], [])
            return spans

    def span_notes(self, trace_id: str, span_id: str) -> list[dict]:
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM trace_spans WHERE trace_id=? AND span_id=?",
                              (trace_id, span_id)).fetchone():
                raise KeyError((trace_id, span_id))
            return [dict(row) for row in db.execute(
                "SELECT id,trace_id,span_id,body,created_at,updated_at FROM span_notes "
                "WHERE trace_id=? AND span_id=? ORDER BY created_at,id", (trace_id, span_id))]

    def create_span_note(self, trace_id: str, span_id: str, body: str) -> dict:
        from .retrieval import redact

        safe_body = redact(body).strip()
        if not safe_body or len(safe_body) > 4000:
            raise ValueError("注释内容必须为 1 至 4000 个字符")
        now = utcnow()
        note = {"id": uuid.uuid4().hex, "trace_id": trace_id, "span_id": span_id,
                "body": safe_body, "created_at": now, "updated_at": now}
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM trace_spans WHERE trace_id=? AND span_id=?",
                              (trace_id, span_id)).fetchone():
                raise KeyError((trace_id, span_id))
            db.execute("INSERT INTO span_notes(id,trace_id,span_id,body,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                       (note["id"], trace_id, span_id, safe_body, now, now))
            self._investigation_event(db, "span", f"{trace_id}/{span_id}", "span.note.created", note)
        return note

    def update_span_note(self, trace_id: str, span_id: str, note_id: str, body: str) -> dict:
        from .retrieval import redact

        safe_body = redact(body).strip()
        if not safe_body or len(safe_body) > 4000:
            raise ValueError("注释内容必须为 1 至 4000 个字符")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM span_notes WHERE id=? AND trace_id=? AND span_id=?",
                             (note_id, trace_id, span_id)).fetchone()
            if not row:
                raise KeyError(note_id)
            previous = dict(row)
            if safe_body == previous["body"]:
                return previous
            now = utcnow()
            db.execute("UPDATE span_notes SET body=?,updated_at=? WHERE id=?",
                       (safe_body, now, note_id))
            updated = {**previous, "body": safe_body, "updated_at": now}
            self._investigation_event(db, "span", f"{trace_id}/{span_id}", "span.note.updated",
                                      {"before": previous, "after": updated})
        return updated

    def delete_span_note(self, trace_id: str, span_id: str, note_id: str) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM span_notes WHERE id=? AND trace_id=? AND span_id=?",
                             (note_id, trace_id, span_id)).fetchone()
            if not row:
                raise KeyError(note_id)
            previous = dict(row)
            db.execute("DELETE FROM span_notes WHERE id=?", (note_id,))
            self._investigation_event(db, "span", f"{trace_id}/{span_id}", "span.note.deleted", previous)

    def bookmarked_trace_spans(self) -> list[tuple[dict, dict]]:
        with self.connect() as db:
            rows = db.execute("""SELECT s.data AS span, a.data AS annotation
                FROM trace_spans s JOIN span_annotations a USING(trace_id,span_id)
                ORDER BY s.start_time_unix_nano DESC,s.trace_id,s.span_id""")
            return [(json.loads(row["span"]), json.loads(row["annotation"])) for row in rows]

    @staticmethod
    def _annotation(data: dict | None) -> dict:
        return data or {"bookmarked": False, "labels": [], "note": "", "severity": "medium"}

    @staticmethod
    def _span_reference(value: dict) -> tuple[str, str]:
        return str(value["trace_id"]).lower(), str(value["span_id"]).lower()

    @staticmethod
    def _investigation_event(db, object_type: str, object_id: str, kind: str, payload: dict) -> None:
        now = utcnow()
        db.execute("INSERT INTO investigation_events(object_type,object_id,kind,payload,created_at) VALUES(?,?,?,?,?)",
                   (object_type, object_id, kind, encode(sanitized(payload)), now))

    def set_span_annotation(self, trace_id: str, span_id: str, data: dict) -> dict:
        from .retrieval import redact

        annotation = {
            "bookmarked": bool(data.get("bookmarked", False)),
            "labels": [redact(str(label)).strip()[:80] for label in data.get("labels", []) if str(label).strip()][:20],
            "note": redact(str(data.get("note", "")))[:4000],
            "severity": data.get("severity", "medium"),
        }
        now = utcnow()
        with self.transaction() as db:
            span = db.execute("SELECT 1 FROM trace_spans WHERE trace_id=? AND span_id=?", (trace_id, span_id)).fetchone()
            if not span:
                raise KeyError((trace_id, span_id))
            row = db.execute("SELECT data FROM span_annotations WHERE trace_id=? AND span_id=?",
                             (trace_id, span_id)).fetchone()
            previous = self._annotation(json.loads(row[0]) if row else None)
            if previous == annotation:
                return annotation
            db.execute("""INSERT INTO span_annotations(trace_id,span_id,data,created_at,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(trace_id,span_id) DO UPDATE SET
                data=excluded.data,updated_at=excluded.updated_at""",
                       (trace_id, span_id, encode(annotation), now, now))
            self._investigation_event(db, "span", f"{trace_id}/{span_id}", "span.annotation.updated",
                                      {"before": previous, "after": annotation})
            workspaces = db.execute("SELECT investigation_id FROM investigation_spans WHERE trace_id=? AND span_id=?",
                                    (trace_id, span_id)).fetchall()
            db.execute("UPDATE investigations SET updated_at=? WHERE id IN "
                       "(SELECT investigation_id FROM investigation_spans WHERE trace_id=? AND span_id=?)",
                       (now, trace_id, span_id))
            for workspace in workspaces:
                self._investigation_event(db, "investigation", workspace["investigation_id"],
                                          "investigation.span_annotation.updated",
                                          {"trace_id": trace_id, "span_id": span_id, "annotation": annotation})
        return annotation

    def _investigation(self, db, investigation_id: str, filters: dict | None = None) -> dict | None:
        row = db.execute("SELECT * FROM investigations WHERE id=?", (investigation_id,)).fetchone()
        if not row:
            return None
        spans = []
        selected_ids = []
        sql = """SELECT s.data, a.data AS annotation FROM investigation_spans i
                 JOIN trace_spans s USING(trace_id,span_id)
                 LEFT JOIN span_annotations a USING(trace_id,span_id)
                 WHERE i.investigation_id=? ORDER BY i.position,i.trace_id,i.span_id"""
        for span_row in db.execute(sql, (investigation_id,)):
            span = {**json.loads(span_row["data"]), **self._annotation(json.loads(span_row["annotation"]) if span_row["annotation"] else None)}
            # HTTP payload fields are retained internally for explicit repro
            # generation, but remain absent from investigation responses.
            span.pop("http_attributes", None)
            selected_ids.append({"trace_id": span["trace_id"], "span_id": span["span_id"]})
            span["duration_ns"] = span["end_time_unix_nano"] - span["start_time_unix_nano"]
            span["status"] = span.get("error_message") or span.get("status_code")
            span["source_url"] = f"/api/traces/{span['trace_id']}"
            if filters:
                label = filters.get("label")
                severity = filters.get("severity")
                errors_only = filters.get("errors_only", False)
                if label and label.casefold() not in {item.casefold() for item in span["labels"]}:
                    continue
                if severity and span["severity"] != severity:
                    continue
                if errors_only and not span.get("error"):
                    continue
            spans.append(span)
        return {"id": row["id"], "title": row["title"], "owner": row["owner"],
                "span_ids": selected_ids,
                "spans": spans, "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def list_investigations(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT id FROM investigations ORDER BY updated_at DESC,id")
            result = []
            for row in rows:
                investigation = self._investigation(db, row["id"])
                result.append({key: investigation[key] for key in ("id", "title", "owner", "created_at", "updated_at")}
                              | {"span_count": len(investigation["spans"])})
            return result

    def get_investigation(self, investigation_id: str, *, label: str | None = None,
                          severity: str | None = None, errors_only: bool = False) -> dict | None:
        with self.connect() as db:
            return self._investigation(db, investigation_id,
                                       {"label": label, "severity": severity, "errors_only": errors_only})

    def create_investigation(self, title: str, owner: str, span_ids: list[dict]) -> dict:
        from .retrieval import redact

        investigation_id, now = uuid.uuid4().hex, utcnow()
        title, owner = redact(title.strip())[:200], redact(owner.strip())[:120]
        references = list(dict.fromkeys(self._span_reference(value) for value in span_ids))
        with self.transaction() as db:
            self._check_spans_exist(db, references)
            db.execute("INSERT INTO investigations VALUES(?,?,?,?,?)", (investigation_id, title, owner, now, now))
            db.executemany("INSERT INTO investigation_spans VALUES(?,?,?,?)",
                           [(investigation_id, trace_id, span_id, position)
                            for position, (trace_id, span_id) in enumerate(references)])
            self._investigation_event(db, "investigation", investigation_id, "investigation.created",
                                      {"title": title, "owner": owner, "span_ids": span_ids})
            return self._investigation(db, investigation_id)

    @staticmethod
    def _check_spans_exist(db, references: list[tuple[str, str]]) -> None:
        for trace_id, span_id in references:
            if not db.execute("SELECT 1 FROM trace_spans WHERE trace_id=? AND span_id=?",
                              (trace_id, span_id)).fetchone():
                raise KeyError((trace_id, span_id))

    def update_investigation(self, investigation_id: str, title: str, owner: str,
                             span_ids: list[dict]) -> dict | None:
        from .retrieval import redact

        title, owner = redact(title.strip())[:200], redact(owner.strip())[:120]
        references = list(dict.fromkeys(self._span_reference(value) for value in span_ids))
        now = utcnow()
        with self.transaction() as db:
            current = db.execute("SELECT id FROM investigations WHERE id=?", (investigation_id,)).fetchone()
            if not current:
                return None
            self._check_spans_exist(db, references)
            db.execute("UPDATE investigations SET title=?,owner=?,updated_at=? WHERE id=?",
                       (title, owner, now, investigation_id))
            db.execute("DELETE FROM investigation_spans WHERE investigation_id=?", (investigation_id,))
            db.executemany("INSERT INTO investigation_spans VALUES(?,?,?,?)",
                           [(investigation_id, trace_id, span_id, position)
                            for position, (trace_id, span_id) in enumerate(references)])
            self._investigation_event(db, "investigation", investigation_id, "investigation.updated",
                                      {"title": title, "owner": owner, "span_ids": span_ids})
            return self._investigation(db, investigation_id)

    def investigation_events(self, investigation_id: str) -> list[dict]:
        with self.connect() as db:
            return [{**dict(row), "payload": json.loads(row["payload"])} for row in db.execute(
                "SELECT * FROM investigation_events WHERE object_id=? OR object_id LIKE ? ORDER BY id",
                (investigation_id, f"%/{investigation_id}"))]
