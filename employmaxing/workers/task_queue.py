"""
employmaxing/workers/queue.py - Durable, Crash-Recoverable SQLite Task Queue.
Features:
  - Transactional task claiming with expiring leases (`lease_expires_at`).
  - Automatic lease reclamation if a worker stops/crashes mid-task (Scenario G!).
  - Idempotent enqueueing (deduplicates active `queued`/`running` tasks with identical type+payload).
  - Exponential backoff with jitter and optional `Retry-After` support.
Licensed under GNU GPL v3.0.
"""

import json
import random
import sqlite3
import uuid
from datetime import datetime, timedelta

from employmaxing.store import EmploymaxingStore


def _fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def enqueue_task(
    store: EmploymaxingStore,
    task_type: str,
    payload: dict | None = None,
    priority: int = 100,
    delay_seconds: int = 0,
    max_attempts: int = 5,
    deduplicate: bool = True,
) -> dict:
    payload_str = json.dumps(payload or {}, sort_keys=True)
    now_dt = datetime.now()
    now_str = _fmt_ts(now_dt)
    run_after_str = _fmt_ts(now_dt + timedelta(seconds=max(0, delay_seconds)))

    with store._conn() as conn:
        if deduplicate:
            existing = conn.execute(
                "SELECT * FROM tasks WHERE task_type=? AND payload_json=? AND status IN ('queued', 'running')",
                (task_type, payload_str),
            ).fetchone()
            if existing:
                return _hydrate_task(dict(existing))

        tid = f"task-{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO tasks (
                id, task_type, payload_json, status, priority, attempt_count, max_attempts,
                run_after, created_at, updated_at
            ) VALUES (?, ?, ?, 'queued', ?, 0, ?, ?, ?, ?)
            """,
            (tid, task_type, payload_str, int(priority), int(max_attempts), run_after_str, now_str, now_str),
        )
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return _hydrate_task(dict(row))


def reclaim_expired_leases(store: EmploymaxingStore) -> int:
    """
    Find any `running` tasks whose worker lease has expired and move them safely to `retry_wait`
    (or `failed` if `attempt_count >= max_attempts`) so no task is ever stuck after a crash/restart.
    """
    now_str = _fmt_ts(datetime.now())
    with store._conn() as conn:
        expired = conn.execute(
            "SELECT id, attempt_count, max_attempts FROM tasks WHERE status='running' AND lease_expires_at != '' AND lease_expires_at <= ?",
            (now_str,),
        ).fetchall()
        for r in expired:
            if int(r["attempt_count"]) >= int(r["max_attempts"]):
                conn.execute(
                    "UPDATE tasks SET status='failed', locked_at='', locked_by='', lease_expires_at='', last_error='Worker lease expired after max attempts', updated_at=? WHERE id=?",
                    (now_str, r["id"]),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET status='retry_wait', run_after=?, locked_at='', locked_by='', lease_expires_at='', last_error='Reclaimed expired worker lease', updated_at=? WHERE id=?",
                    (now_str, now_str, r["id"]),
                )
        return len(expired)


def claim_next_task(store: EmploymaxingStore, worker_id: str, lease_seconds: int = 120) -> dict | None:
    """Atomically reclaim expired leases and claim the next eligible task."""
    reclaim_expired_leases(store)
    now_dt = datetime.now()
    now_str = _fmt_ts(now_dt)
    lease_str = _fmt_ts(now_dt + timedelta(seconds=max(5, lease_seconds)))

    conn = sqlite3.connect(str(store.db_path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM tasks
            WHERE status IN ('queued', 'retry_wait') AND run_after <= ?
            ORDER BY priority ASC, run_after ASC, created_at ASC
            LIMIT 1
            """,
            (now_str,),
        ).fetchone()
        if not row:
            conn.execute("COMMIT")
            return None

        tid = row["id"]
        attempts = int(row["attempt_count"]) + 1
        conn.execute(
            """
            UPDATE tasks SET
                status='running',
                attempt_count=?,
                locked_at=?,
                locked_by=?,
                lease_expires_at=?,
                updated_at=?
            WHERE id=?
            """,
            (attempts, now_str, worker_id, lease_str, now_str, tid),
        )
        updated = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        conn.execute("COMMIT")
        return _hydrate_task(dict(updated))
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def complete_task(store: EmploymaxingStore, task_id: str, result: dict | None = None):
    now_str = _fmt_ts(datetime.now())
    with store._conn() as conn:
        conn.execute(
            """
            UPDATE tasks SET
                status='succeeded',
                locked_at='',
                locked_by='',
                lease_expires_at='',
                result_json=?,
                updated_at=?
            WHERE id=?
            """,
            (json.dumps(result or {}), now_str, task_id),
        )


def fail_or_retry_task(store: EmploymaxingStore, task_id: str, error_msg: str, retry_after_seconds: int | None = None):
    now_dt = datetime.now()
    now_str = _fmt_ts(now_dt)
    with store._conn() as conn:
        row = conn.execute("SELECT attempt_count, max_attempts FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return
        attempts = int(row["attempt_count"])
        max_att = int(row["max_attempts"])
        if attempts >= max_att:
            conn.execute(
                """
                UPDATE tasks SET
                    status='failed',
                    locked_at='',
                    locked_by='',
                    lease_expires_at='',
                    last_error=?,
                    updated_at=?
                WHERE id=?
                """,
                (error_msg[:500], now_str, task_id),
            )
        else:
            backoff = retry_after_seconds if retry_after_seconds is not None else min(3600, (2 ** attempts) * 10 + random.randint(1, 7))
            next_run = _fmt_ts(now_dt + timedelta(seconds=max(1, int(backoff))))
            conn.execute(
                """
                UPDATE tasks SET
                    status='retry_wait',
                    run_after=?,
                    locked_at='',
                    locked_by='',
                    lease_expires_at='',
                    last_error=?,
                    updated_at=?
                WHERE id=?
                """,
                (next_run, error_msg[:500], now_str, task_id),
            )


def cancel_task(store: EmploymaxingStore, task_id: str) -> bool:
    now_str = _fmt_ts(datetime.now())
    with store._conn() as conn:
        cur = conn.execute(
            "UPDATE tasks SET status='cancelled', locked_at='', locked_by='', lease_expires_at='', updated_at=? WHERE id=? AND status IN ('queued', 'retry_wait')",
            (now_str, task_id),
        )
        return cur.rowcount > 0


def list_tasks(store: EmploymaxingStore, status: str | None = None, limit: int = 50) -> list[dict]:
    q = "SELECT * FROM tasks"
    params: list = []
    if status:
        q += " WHERE status = ?"
        params.append(status)
    q += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with store._conn() as conn:
        return [_hydrate_task(dict(r)) for r in conn.execute(q, params).fetchall()]


def get_task(store: EmploymaxingStore, task_id: str) -> dict | None:
    with store._conn() as conn:
        r = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return _hydrate_task(dict(r)) if r else None


def _hydrate_task(d: dict) -> dict:
    for k, out in (("payload_json", "payload"), ("result_json", "result")):
        try:
            d[out] = json.loads(d.get(k) or "{}")
        except Exception:
            d[out] = {}
    return d
