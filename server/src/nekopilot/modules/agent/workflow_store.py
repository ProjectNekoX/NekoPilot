"""Lightweight SQLite persistence for M2 workflow tasks, step checkpoints, idempotency keys, and events."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from nekopilot.modules.agent.models import WorkflowStep, WorkflowTask, utc_iso_now


class WorkflowStore:
    """Thread-safe SQLite store persisting task state, idempotency ledger, and step audit events."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0.0,
                    message TEXT NOT NULL DEFAULT '',
                    current_step_index INTEGER NOT NULL DEFAULT 0,
                    steps_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    deadline_at REAL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);

                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    idempotency_key TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    executed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'INFO',
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_task_events_tid ON task_events(task_id, id DESC);

                CREATE TABLE IF NOT EXISTS agent_plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    goal TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'rule',
                    plan_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_agent_plans_tid ON agent_plans(task_id, version DESC);
                """
            )
            task_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "deadline_duration_sec" not in task_columns:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN deadline_duration_sec REAL")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def save_task(self, task: WorkflowTask) -> None:
        steps_json = json.dumps([s.model_dump() for s in task.steps], ensure_ascii=False)
        meta_json = json.dumps(task.metadata or {}, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    task_id, name, task_type, status, progress, message,
                    current_step_index, steps_json, metadata_json, error,
                    deadline_at, deadline_duration_sec, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    name=excluded.name,
                    task_type=excluded.task_type,
                    status=excluded.status,
                    progress=excluded.progress,
                    message=excluded.message,
                    current_step_index=excluded.current_step_index,
                    steps_json=excluded.steps_json,
                    metadata_json=excluded.metadata_json,
                    error=excluded.error,
                    deadline_at=excluded.deadline_at,
                    deadline_duration_sec=excluded.deadline_duration_sec,
                    updated_at=excluded.updated_at
                """,
                (
                    task.task_id,
                    task.name,
                    task.task_type,
                    task.status,
                    float(task.progress),
                    task.message,
                    int(task.current_step_index),
                    steps_json,
                    meta_json,
                    task.error,
                    task.deadline_at,
                    task.deadline_duration_sec,
                    task.created_at,
                    task.updated_at,
                ),
            )
            self._conn.commit()

    def _row_to_task(self, row: sqlite3.Row) -> WorkflowTask:
        raw_steps = json.loads(row["steps_json"] or "[]")
        steps = [WorkflowStep.model_validate(s) for s in raw_steps]
        metadata = json.loads(row["metadata_json"] or "{}")
        return WorkflowTask(
            task_id=row["task_id"],
            name=row["name"],
            task_type=row["task_type"],
            status=row["status"],
            progress=float(row["progress"]),
            message=row["message"],
            current_step_index=int(row["current_step_index"]),
            steps=steps,
            metadata=metadata if isinstance(metadata, dict) else {},
            error=row["error"] or "",
            deadline_at=row["deadline_at"],
            deadline_duration_sec=row["deadline_duration_sec"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_task(self, task_id: str) -> WorkflowTask | None:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,))
            row = cur.fetchone()
            return self._row_to_task(row) if row is not None else None

    def list_tasks(
        self,
        *,
        status: str = "",
        limit: int = 50,
    ) -> list[WorkflowTask]:
        cap = max(1, min(int(limit), 200))
        with self._lock:
            if status and status.strip():
                cur = self._conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status.strip().upper(), cap),
                )
            else:
                cur = self._conn.execute(
                    "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?",
                    (cap,),
                )
            rows = cur.fetchall()
            return [self._row_to_task(r) for r in rows]

    def get_idempotency(self, idempotency_key: str) -> dict[str, Any] | None:
        key = (idempotency_key or "").strip()
        if not key:
            return None
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM idempotency_keys WHERE idempotency_key = ?",
                (key,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return {
                "idempotency_key": row["idempotency_key"],
                "task_id": row["task_id"],
                "step_id": row["step_id"],
                "status": row["status"],
                "result": json.loads(row["result_json"]) if row["result_json"] else None,
                "executed_at": row["executed_at"],
            }

    def record_idempotency(
        self,
        idempotency_key: str,
        *,
        task_id: str,
        step_id: str,
        status: str,
        result: dict[str, Any] | None = None,
    ) -> None:
        key = (idempotency_key or "").strip()
        if not key:
            return
        res_json = json.dumps(result, ensure_ascii=False) if result is not None else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO idempotency_keys (
                    idempotency_key, task_id, step_id, status, result_json, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key) DO UPDATE SET
                    task_id=excluded.task_id,
                    step_id=excluded.step_id,
                    status=excluded.status,
                    result_json=excluded.result_json,
                    executed_at=excluded.executed_at
                """,
                (key, task_id, step_id, status, res_json, utc_iso_now()),
            )
            self._conn.commit()

    def append_event(
        self,
        task_id: str,
        event_type: str,
        message: str,
        *,
        level: str = "INFO",
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO task_events (task_id, timestamp, level, event_type, message, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    utc_iso_now(),
                    level.upper(),
                    event_type,
                    message,
                    json.dumps(payload or {}, ensure_ascii=False),
                ),
            )
            self._conn.commit()

    def list_events(self, task_id: str, limit: int = 50) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit), 200))
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM task_events WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                (task_id, cap),
            )
            rows = cur.fetchall()
            out: list[dict[str, Any]] = []
            for r in reversed(rows):
                out.append(
                    {
                        "id": int(r["id"]),
                        "task_id": r["task_id"],
                        "timestamp": r["timestamp"],
                        "level": r["level"],
                        "event_type": r["event_type"],
                        "message": r["message"],
                        "payload": json.loads(r["payload_json"] or "{}"),
                    }
                )
            return out

    def save_plan(
        self,
        *,
        plan_id: str,
        task_id: str,
        version: int,
        goal: str,
        source: str,
        plan_dict: dict[str, Any],
        created_at: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO agent_plans (plan_id, task_id, version, goal, source, plan_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    task_id,
                    int(version),
                    goal,
                    source,
                    json.dumps(plan_dict, ensure_ascii=False),
                    created_at or utc_iso_now(),
                ),
            )
            self._conn.commit()

    def get_latest_plan(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM agent_plans WHERE task_id = ? ORDER BY version DESC, id DESC LIMIT 1",
                (task_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return json.loads(row["plan_json"] or "{}")

    def list_plans(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM agent_plans WHERE task_id = ? ORDER BY version ASC, id ASC",
                (task_id,),
            )
            rows = cur.fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "plan_id": r["plan_id"],
                        "task_id": r["task_id"],
                        "version": int(r["version"]),
                        "goal": r["goal"],
                        "source": r["source"],
                        "created_at": r["created_at"],
                        "plan": json.loads(r["plan_json"] or "{}"),
                    }
                )
            return out

    def list_trace_events(
        self,
        task_id: str,
        *,
        limit: int = 100,
        phase: str = "",
    ) -> list[dict[str, Any]]:
        events = self.list_events(task_id, limit=max(1, min(int(limit), 200)))
        p = (phase or "").strip().upper()
        if not p:
            return events
        return [
            ev
            for ev in events
            if str(ev.get("event_type") or "").upper().startswith(p)
            or str((ev.get("payload") or {}).get("phase") or "").upper() == p
        ]
