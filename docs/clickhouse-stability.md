# ClickHouse stability and trace durability (Phase 59, audit A-P38-11)

## Evidence (collected read-only on 2026-12-03; nothing was restarted)

| Source | Finding |
|---|---|
| `docker inspect stagehand-clickhouse` | `RestartCount=16`; last exit 05:29:36Z with **`OOMKilled=true`** (A-P38-11 had recorded `false` at 00:17Z) |
| VM kernel log (`colima ssh -- sudo dmesg -T`) | Four **global** OOM kills (`constraint=CONSTRAINT_NONE`, `global_oom`) at 00:27 VM time, which is 05:27 UTC (the VM clock is about 2 min off): `clickhouse-serv` twice (anon RSS 238 MB and 133 MB), and two `postgres` backends of `stagehand-postgres`. Earlier kills had rotated out of the ring buffer. |
| `stagehand-postgres` log | 05:29:39Z "database system was not properly shut down; automatic recovery in progress". Recovery finished; the postmaster stayed up. |
| ClickHouse server log | "Unclean restart" starts at 00:17, 02:31, 02:52, 05:00 and 05:29 (twice) UTC. A crash loop of 11 starts at 20:48–20:50 UTC on 2026-12-02. |
| VM | 2.9 GB of RAM, **no swap**. It runs Stagehand (3 containers), Veylattice (13 containers) and the other projects' image builds and tests. |
| ClickHouse config | Already capped at 1 GiB (`infra/clickhouse/config.d/low-memory.xml`, Phase 28), with system logs off. |

## Conclusion

- **Proven.** At least the 05:27 UTC restarts were kernel OOM kills of the
  whole VM. They were not ClickHouse exceeding its own limit: it held 238 MB
  when it was killed, well under its 1 GiB cap. ClickHouse is chosen because
  it is usually the largest process with a normal OOM score. The same event
  killed Postgres backends.
- **Correlation, not proof.**
  - The 00:17 UTC restart (A-P38-11) falls in the same minutes as the
    Stagehand image builds (both images were created at 00:22 UTC).
  - The Onboard.dev images are timestamped 04:41 and 05:37–05:45 UTC.
  - The workload that pushed the VM over at 05:27 UTC is **not identified**,
    and no other project is blamed without evidence.
- **Cause class:** total memory demand inside a small shared VM with no swap.
  Container memory limits do not stop a *global* OOM. Only lower total demand
  or a larger VM would, and both are host-level decisions outside this
  project. The VM was not resized and nothing was restarted.

## What changed (so an outage costs nothing)

- **No trace loss (59a, 5ac754a).**
  - Batches ClickHouse refuses spill to Postgres `trace_event_spill` and are
    drained back later.
  - Run reads merge both stores and de-duplicate by `event_id`.
  - A circuit breaker keeps runs fast while ClickHouse is down.
  - A worker that started during an outage reconnects by itself.
  - See [observability.md](observability.md).
- **Retention.**
  - `TRACE_RETENTION_DAYS` sets a ClickHouse TTL and deletes old Postgres
    trace rows.
  - The default is 0 (keep everything), so no local data is removed by
    upgrading.
  - The cloud profile uses 30 days.
- **Cloud sizing.**
  - The cloud profile keeps ClickHouse, which is part of the target
    architecture.
  - The 1 GiB server cap and the low-memory settings stay.
  - The container gets a 1.5 GiB limit, so a runaway query fails inside
    ClickHouse instead of starving the VM.
  - The host has swap.
  - See [deployment/cloud.md](deployment/cloud.md).

## Verified

- The worker keeps running and no events are lost while ClickHouse refuses
  writes. Fault injection is in `apps/worker/tests/test_trace_spill.py`: spill,
  retry buffer, breaker, lazy client, a real drain against Postgres, and a
  drain refused while ClickHouse is still down.
- Run history is merged and de-duplicated:
  `apps/api/tests/test_trace_spill_read.py`.

## Remaining limitations

- ClickHouse analytics (cost and latency dashboards) do not include spilled
  events until they are drained, about 30 s after ClickHouse recovers.
- A crash between a drain's insert and its delete can store an event twice
  in ClickHouse. Run reads hide the duplicate; aggregates can count it twice.
- If Postgres is down too, up to 20,000 events per worker wait in memory. A
  worker crash during that double outage loses them.
- Not done: a live ClickHouse kill test on the shared machine. Restarting
  shared infrastructure was out of bounds, so the outage was simulated with
  test doubles.
