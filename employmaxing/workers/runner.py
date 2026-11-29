#!/usr/bin/env python3
"""
employmaxing/workers/runner.py - Dedicated Discovery & Matching Worker Process.
- Separate from the HTTP server and mailbox thread so slow job scans never block UI or mail.
- Clearly reports worker liveness (`online`, `paused`, `stopped`) via `worker-status.json`.
- Schedules due `job_sources` according to their `poll_interval_minutes` and executes queued tasks.
Licensed under GNU GPL v3.0.
"""

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from employmaxing.connectors import ConnectorError
from employmaxing.connectors.base import TransportFn
from employmaxing.services.matching import MatchingService
from employmaxing.services.source_registry import SourceRegistryService
from employmaxing.store import EmploymaxingStore
from employmaxing.workers.task_queue import (
    claim_next_task,
    complete_task,
    enqueue_task,
    fail_or_retry_task,
    list_tasks,
)


def _parse_ts(ts_str: str) -> datetime | None:
    if not ts_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(ts_str[:19], fmt)
        except Exception:
            continue
    return None


def get_discovery_control(store: EmploymaxingStore) -> dict:
    p = store.data_dir / "discovery-control.json"
    cfg = {"paused": False}
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg


def set_discovery_paused(store: EmploymaxingStore, paused: bool) -> dict:
    p = store.data_dir / "discovery-control.json"
    cfg = {"paused": bool(paused), "updated_at": store._now()}
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    store.log_event("discovery_state_changed", f"Scheduled discovery {'paused' if paused else 'resumed'}")
    return cfg


def get_worker_status(store: EmploymaxingStore) -> dict:
    hb_file = store.data_dir / "worker-status.json"
    ctrl = get_discovery_control(store)
    tasks = list_tasks(store, limit=100)
    queued_cnt = sum(1 for t in tasks if t["status"] in {"queued", "retry_wait"})
    running_cnt = sum(1 for t in tasks if t["status"] == "running")

    if not hb_file.exists():
        return {
            "online": False,
            "state": "stopped",
            "paused": ctrl["paused"],
            "worker_id": "",
            "last_heartbeat_at": "",
            "heartbeat_age_seconds": None,
            "queue_depth": queued_cnt,
            "running_tasks": running_cnt,
            "note": "Background worker is not running. Start `employmaxing worker` for recurring scheduled scans, or run manual scans anytime.",
        }

    try:
        hb = json.loads(hb_file.read_text(encoding="utf-8"))
        hb_dt = _parse_ts(hb.get("last_heartbeat_at", ""))
        age = int((datetime.now() - hb_dt).total_seconds()) if hb_dt else 999999
        online = bool(hb.get("active", True) and age <= 45)
    except Exception:
        hb, age, online = {}, None, False

    state = "paused" if (online and ctrl["paused"]) else ("running" if online else "stopped")
    return {
        "online": online,
        "state": state,
        "paused": ctrl["paused"],
        "worker_id": hb.get("worker_id", ""),
        "pid": hb.get("pid"),
        "last_heartbeat_at": hb.get("last_heartbeat_at", ""),
        "heartbeat_age_seconds": age,
        "queue_depth": queued_cnt,
        "running_tasks": running_cnt,
        "note": (
            "Background discovery worker is active."
            if state == "running"
            else ("Background discovery is paused." if state == "paused" else "Background worker is stopped (`employmaxing worker` to start).")
        ),
    }


class DiscoveryWorker:
    def __init__(self, store: EmploymaxingStore, transport: TransportFn | None = None, lease_seconds: int = 120):
        self.store = store
        self.transport = transport
        self.lease_seconds = lease_seconds
        self.worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.registry = SourceRegistryService(store, transport=transport)
        self.matcher = MatchingService(store)

    def write_heartbeat(self, active: bool = True):
        hb = {
            "worker_id": self.worker_id,
            "pid": os.getpid(),
            "active": active,
            "last_heartbeat_at": self.store._now(),
        }
        (self.store.data_dir / "worker-status.json").write_text(json.dumps(hb, indent=2), encoding="utf-8")

    def enqueue_due_sources(self) -> list[dict]:
        if get_discovery_control(self.store).get("paused"):
            return []
        now = datetime.now()
        enqueued = []
        for src in self.store.list_job_sources(enabled_only=True):
            last_dt = _parse_ts(src.get("last_checked_at", ""))
            interval = max(15, int(src.get("poll_interval_minutes") or 720))
            if last_dt is None or (now - last_dt) >= timedelta(minutes=interval):
                prio = 50 if src.get("employer_priority") == "high" else (100 if src.get("employer_priority") == "medium" else 150)
                enqueued.append(enqueue_task(self.store, "scan_source", {"source_id": src["id"]}, priority=prio))
        return enqueued

    def process_one_task(self) -> dict | None:
        task = claim_next_task(self.store, self.worker_id, lease_seconds=self.lease_seconds)
        if not task:
            return None

        ttype = task["task_type"]
        payload = task["payload"]
        try:
            if ttype == "scan_source":
                res = self.registry.scan_source(payload["source_id"], match_callback=self.matcher.assess_job)
                if not res["ok"]:
                    err_code = res.get("error_code", "")
                    if err_code in {"timeout", "rate_limit", "server_error", "network_error"}:
                        fail_or_retry_task(self.store, task["id"], res.get("error", err_code))
                        return {"task_id": task["id"], "status": "retry_scheduled", "error": res.get("error")}
                complete_task(self.store, task["id"], res)
                return {"task_id": task["id"], "status": "succeeded", "result": res}

            if ttype == "discovery_run_all":
                sources = self.store.list_job_sources(enabled_only=True)
                runs = []
                for s in sources:
                    r = self.registry.scan_source(s["id"], match_callback=self.matcher.assess_job)
                    runs.append({"source_id": s["id"], "ok": r["ok"], "run_id": (r.get("run") or {}).get("id")})
                complete_task(self.store, task["id"], {"sources_scanned": len(runs), "runs": runs})
                return {"task_id": task["id"], "status": "succeeded", "sources_scanned": len(runs)}

            if ttype == "match_job":
                m = self.matcher.assess_job(payload["job_id"])
                complete_task(self.store, task["id"], {"assessment_id": m["id"], "fit_tier": m["fit_tier"]})
                return {"task_id": task["id"], "status": "succeeded", "assessment_id": m["id"]}

            if ttype == "rematch_all":
                only_unscored = bool(payload.get("only_unscored", False))
                cnt = self.matcher.rematch_jobs(only_unscored=only_unscored)
                complete_task(self.store, task["id"], {"assessed_count": cnt})
                return {"task_id": task["id"], "status": "succeeded", "assessed_count": cnt}

            fail_or_retry_task(self.store, task["id"], f"Unknown task_type: {ttype}")
            return {"task_id": task["id"], "status": "failed"}
        except ConnectorError as ce:
            fail_or_retry_task(self.store, task["id"], str(ce), retry_after_seconds=ce.retry_after_seconds)
            return {"task_id": task["id"], "status": "retry_scheduled", "error": str(ce)}
        except Exception as ex:
            fail_or_retry_task(self.store, task["id"], str(ex))
            return {"task_id": task["id"], "status": "error", "error": str(ex)}

    def drain_once(self, max_tasks: int = 50) -> list[dict]:
        processed = []
        for _ in range(max_tasks):
            out = self.process_one_task()
            if out is None:
                break
            processed.append(out)
        return processed

    def run_forever(self, poll_seconds: float = 5.0):
        print(f"[employmaxing-worker] Started {self.worker_id} (data: {self.store.data_dir})", flush=True)
        try:
            while True:
                self.write_heartbeat(active=True)
                if not get_discovery_control(self.store).get("paused"):
                    self.enqueue_due_sources()
                    self.drain_once(max_tasks=10)
                time.sleep(poll_seconds)
        except KeyboardInterrupt:
            print("\n[employmaxing-worker] Stopping worker.", flush=True)
        finally:
            self.write_heartbeat(active=False)


def run_discovery_once(store: EmploymaxingStore, source_id: str | None = None, transport: TransportFn | None = None) -> dict:
    worker = DiscoveryWorker(store, transport=transport)
    if source_id:
        r = worker.registry.scan_source(source_id, match_callback=worker.matcher.assess_job)
        return {"sources_scanned": 1, "results": [r]}
    sources = store.list_job_sources(enabled_only=True)
    results = [worker.registry.scan_source(s["id"], match_callback=worker.matcher.assess_job) for s in sources]
    return {"sources_scanned": len(results), "results": results}


def main():
    parser = argparse.ArgumentParser(description="Employmaxing v2.0 Durable Discovery Worker")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--once", action="store_true", help="Drain ready tasks once and exit")
    parser.add_argument("--status", action="store_true", help="Print worker status JSON and exit")
    args = parser.parse_args()

    store = EmploymaxingStore(args.data_dir)
    if args.status:
        print(json.dumps(get_worker_status(store), indent=2))
        return
    worker = DiscoveryWorker(store)
    if args.once:
        worker.enqueue_due_sources()
        print(json.dumps({"processed": worker.drain_once()}, indent=2))
        return
    worker.run_forever()


if __name__ == "__main__":
    main()
