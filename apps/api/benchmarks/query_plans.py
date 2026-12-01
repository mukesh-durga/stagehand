"""EXPLAIN ANALYZE of Stagehand's hot queries on a seeded synthetic dataset.

Seeds two users (500 workflows, 50k runs, 250k checkpoints, 150k usage events,
300k trace rows), runs each query 3x with EXPLAIN (ANALYZE, BUFFERS), records the
median execution time and the plan's top node types, then deletes everything it
seeded. Use ``--keep`` to keep the data between "before" and "after" runs.

Usage (from apps/api):
  .venv/bin/python benchmarks/query_plans.py --label before --keep
  .venv/bin/alembic upgrade head
  .venv/bin/python benchmarks/query_plans.py --label after
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.db.postgres import SessionLocal

OUT = Path(__file__).resolve().parents[2] / "worker" / "benchmarks" / "results"
PERF_EMAIL = "perf-a@example.invalid"
OTHER_EMAIL = "perf-b@example.invalid"

SEED_SQL = [
    """INSERT INTO users (id, name, email, password_hash)
       VALUES (gen_random_uuid(), 'perf-a', :a, 'x'), (gen_random_uuid(), 'perf-b', :b, 'x')""",
    """INSERT INTO workflows (id, name, owner_id)
       SELECT gen_random_uuid(), 'perf-wf-' || g,
              (SELECT id FROM users WHERE email = CASE WHEN g % 2 = 0 THEN :a ELSE :b END)
       FROM generate_series(1, 500) g""",
    """INSERT INTO workflow_versions (id, workflow_id, version_number, graph_json)
       SELECT gen_random_uuid(), w.id, 1, '{"nodes": [], "edges": []}'::jsonb
       FROM workflows w WHERE w.name LIKE 'perf-wf-%'""",
    """UPDATE workflows w SET current_version_id = v.id FROM workflow_versions v
       WHERE v.workflow_id = w.id AND w.name LIKE 'perf-wf-%'""",
    """INSERT INTO workflow_runs (id, workflow_id, workflow_version_id, status, input_json,
              created_at, started_at, completed_at, total_latency_ms, attempt_count, dispatched_at)
       SELECT gen_random_uuid(), w.id, w.current_version_id,
              CASE WHEN g % 500 = 0 THEN 'queued' WHEN g % 499 = 0 THEN 'running'
                   WHEN g % 20 = 0 THEN 'failed' ELSE 'completed' END,
              '{}'::jsonb,
              clock_timestamp() - (g % 43200) * interval '1 minute',
              clock_timestamp() - (g % 43200) * interval '1 minute' + interval '2 seconds',
              clock_timestamp() - (g % 43200) * interval '1 minute' + interval '9 seconds',
              7000 + (g % 5000), 1 + (g % 50 = 0)::int,
              clock_timestamp() - (g % 43200) * interval '1 minute'
       FROM generate_series(1, 50000) g
       JOIN LATERAL (SELECT id, current_version_id FROM workflows
                     WHERE name = 'perf-wf-' || (1 + g % 500)) w ON true""",
    """INSERT INTO node_executions (id, run_id, workflow_version_id, node_id, node_type,
              invocation_id, status, attempt_count)
       SELECT gen_random_uuid(), r.id, r.workflow_version_id, 'n' || k, 'agent',
              r.id || '-n' || k, 'completed', 1
       FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id AND w.name LIKE 'perf-wf-%'
       CROSS JOIN generate_series(1, 5) k""",
    """INSERT INTO usage_events (id, run_id, workflow_id, workflow_version_id, event_type,
              model_name, input_tokens, output_tokens, total_tokens, estimated_cost_usd, quantity,
              metadata_json, created_at)
       SELECT gen_random_uuid(), r.id, r.workflow_id, r.workflow_version_id,
              (ARRAY['model_usage','tool_usage','run_completed'])[k], 'mock-cheap',
              10, 5, 15, 0.0001, 1, '{}'::jsonb, r.created_at
       FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id AND w.name LIKE 'perf-wf-%'
       CROSS JOIN generate_series(1, 3) k""",
    """INSERT INTO trace_events_pg (event_id, run_id, workflow_id, workflow_version_id, node_id,
              event_type, status, timestamp, latency_ms, model_name, input_tokens, output_tokens,
              estimated_cost_usd, tool_name, retry_count, error_message, metadata_json)
       SELECT gen_random_uuid()::text, r.id, r.workflow_id, r.workflow_version_id, 'n' || (k % 3),
              (ARRAY['run_started','node_started','model_called','model_completed',
                     'node_completed','run_completed'])[k], 'success',
              r.created_at + k * interval '1 second', 300 + k, 'mock-cheap', 10, 5, 0.0, '', 0, '',
              jsonb_build_object('seq', k)
       FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id AND w.name LIKE 'perf-wf-%'
       CROSS JOIN generate_series(1, 6) k""",
    "ANALYZE",
]

# name -> SQL (parameters :owner, :wf, :run bound below)
QUERIES = {
    "runs_list_by_owner": """
        SELECT r.* FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
        WHERE w.owner_id = :owner ORDER BY r.created_at DESC LIMIT 50""",
    "runs_list_by_workflow": """
        SELECT * FROM workflow_runs WHERE workflow_id = :wf ORDER BY created_at DESC LIMIT 50""",
    "checkpoints_by_run": "SELECT * FROM node_executions WHERE run_id = :run",
    "trace_by_run": "SELECT * FROM trace_events_pg WHERE run_id = :run ORDER BY timestamp",
    "admission_global": "SELECT count(*) FROM workflow_runs WHERE status IN ('queued', 'running')",
    "admission_per_workflow": """
        SELECT count(*) FROM workflow_runs WHERE status IN ('queued','running') AND workflow_id = :wf""",
    "admission_per_user": """
        SELECT count(*) FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
        WHERE r.status IN ('queued','running') AND w.owner_id = :owner""",
    "sweeper_candidates": """
        SELECT id FROM workflow_runs
        WHERE (status = 'queued' AND ((dispatched_at IS NULL AND created_at < clock_timestamp() - interval '10 s')
                                      OR dispatched_at < clock_timestamp() - interval '300 s'))
           OR (status = 'running' AND attempt_count > 0
               AND (lease_expires_at IS NULL OR lease_expires_at < clock_timestamp() - interval '5 s')
               AND (dispatched_at IS NULL OR dispatched_at < clock_timestamp() - interval '45 s'))
        ORDER BY created_at LIMIT 100""",
    "overview_owner_24h": """
        SELECT count(*), percentile_cont(0.95) WITHIN GROUP (ORDER BY total_latency_ms)
        FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
        WHERE w.owner_id = :owner AND r.created_at > now() - interval '24 hours'""",
    "provider_stats_owner_24h": """
        SELECT e.model_name, count(*), avg(e.latency_ms)
        FROM trace_events_pg e JOIN workflows w ON w.id = e.workflow_id
        WHERE w.owner_id = :owner AND e.event_type = 'model_completed'
          AND e.timestamp > now() - interval '24 hours'
        GROUP BY e.model_name""",
    "usage_summary_owner": """
        SELECT count(*) FROM usage_events
        WHERE event_type = 'run_completed'
          AND workflow_id IN (SELECT id FROM workflows WHERE owner_id = :owner)""",
}


def _seeded(db: Any) -> bool:
    return bool(db.execute(text("SELECT 1 FROM users WHERE email = :a"), {"a": PERF_EMAIL}).first())


def seed(db: Any) -> float:
    start = time.monotonic()
    for sql in SEED_SQL:
        db.execute(text(sql), {"a": PERF_EMAIL, "b": OTHER_EMAIL})
    db.commit()
    return time.monotonic() - start


def cleanup(db: Any) -> None:
    wf = "SELECT id FROM workflows WHERE name LIKE 'perf-wf-%'"
    db.execute(text(f"DELETE FROM trace_events_pg WHERE workflow_id IN ({wf})"))
    db.execute(text(f"DELETE FROM usage_events WHERE workflow_id IN ({wf})"))
    db.execute(text("DELETE FROM users WHERE email IN (:a, :b)"), {"a": PERF_EMAIL, "b": OTHER_EMAIL})
    db.commit()  # workflows -> runs -> checkpoints cascade from users


def explain(db: Any, sql: str, params: dict[str, Any]) -> dict[str, Any]:
    times, plan = [], None
    for _ in range(3):
        rows = db.execute(text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}"), params).scalar()
        plan = rows[0]
        times.append(plan["Execution Time"])
    root = plan["Plan"]
    nodes: list[str] = []

    def walk(n: dict[str, Any]) -> None:
        label = n["Node Type"] + (f" on {n['Relation Name']}" if "Relation Name" in n else "")
        if "Index Name" in n:
            label += f" using {n['Index Name']}"
        nodes.append(label)
        for child in n.get("Plans", []):
            walk(child)

    walk(root)
    return {
        "median_ms": round(statistics.median(times), 3),
        "plan": nodes,
        "seq_scans": [n for n in nodes if n.startswith("Seq Scan")],
        "shared_hit_blocks": root.get("Shared Hit Blocks"),
        "shared_read_blocks": root.get("Shared Read Blocks"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--keep", action="store_true", help="keep seeded data for a later run")
    args = ap.parse_args()
    with SessionLocal() as db:
        seed_s = None if _seeded(db) else round(seed(db), 1)
        owner = db.execute(text("SELECT id FROM users WHERE email = :a"), {"a": PERF_EMAIL}).scalar()
        wf = db.execute(text("SELECT id FROM workflows WHERE owner_id = :o LIMIT 1"), {"o": owner}).scalar()
        run = db.execute(text("SELECT id FROM workflow_runs WHERE workflow_id = :w LIMIT 1"), {"w": wf}).scalar()
        counts = {
            t: db.execute(text(f"SELECT count(*) FROM {t}")).scalar()
            for t in ("workflow_runs", "node_executions", "usage_events", "trace_events_pg")
        }
        params = {"owner": owner, "wf": wf, "run": run}
        results = {name: explain(db, sql, params) for name, sql in QUERIES.items()}
        if not args.keep:
            cleanup(db)
    report = {"label": args.label, "row_counts": counts, "seed_seconds": seed_s, "queries": results}
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"query-plans-{args.label}.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{'query':28} {'ms':>9}  plan")
    for name, r in results.items():
        plan = " > ".join(re.sub(r"^(\w+ \w+)", r"\1", p) for p in r["plan"][:4])
        print(f"{name:28} {r['median_ms']:9.3f}  {plan[:110]}")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
