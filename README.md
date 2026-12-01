# Database Recovery Time Machine

A lab that demonstrates **PostgreSQL point-in-time recovery (PITR)** end to end:
a fictional `orders_demo` database suffers a controlled accidental deletion, and the lab
restores a copy to just before it in a **separate, disposable instance**, verifies the
recovered rows, and reports what was recovered and how long it took.

PostgreSQL and pgBackRest do the backup and replay. This project adds the repeatable
incident, the pre-checks, the safe isolated restore workflow, verification, reporting,
a dashboard, and tests for successful and failed recoveries.

## The scenario

All times are read from the database server clock (UTC) and recorded in `data/ledger.json`.

| Step | Event | Orders |
|---|---|---|
| 1 | 100 fictional orders created | 100 |
| 2 | Full pgBackRest base backup | 100 |
| 3 | +5 orders | 105 |
| 4 | +10 orders | 115 |
| 5 | **40 orders accidentally deleted** | 75 |
| 6 | +3 orders | 78 |
| 7 | Marker commit (gives recovery a later commit to stop at) | 78 |

Events are ~2.5 s apart rather than minutes apart, and each is forced into its own WAL
segment, so the timeline shows which segment holds which change. Recovering to a time between
steps 4 and 5 should give **115** orders. The deleted 40 are back, and the 3 later orders
are not in the copy; the report lists them for separate reconciliation.

## How it works

```
lab-primary (PostgreSQL 16)  --archive_command-->  pgBackRest repo volume
        |                                                   |
        |  never written to by a drill                      |  base backup + WAL
        v                                                   v
  verification compares <--------  lab-restore (new container, own volume)
                                   pgbackrest restore --type=time --target=...
                                   --target-action=promote, archive_mode=off
```

1. **Pre-check** (`lab/checks.py`): the target must be valid, timezone-qualified, not in the
   future, not inside an event's commit window, and before the last archived commit. A backup
   must have finished before the target. Every WAL segment from the backup start up to the first
   commit after the target must exist in the archive. The destination must be on the allow-list,
   with its own volume and port.
2. **Restore** (`lab/drill.py`, `lab/docker_ops.py`): the controller deletes and recreates only a
   container labelled `recoverylab.role=restore-target`, restores into a fresh volume, and
   starts PostgreSQL. PostgreSQL then replays archived WAL up to the target and promotes.
3. **Verify**: compares the order IDs in the restored copy with the IDs the ledger says
   existed at the target. It also checks that the deleted rows are back, that later rows are
   absent, and that the original still has 78 rows on timeline 1 while the copy is on a new
   timeline. Finally it checks that both share a system identifier, which shows the copy came
   from this database's backup.
4. **Report** (`data/reports/<id>.json`): records the target, the backup used, the result,
   start and finish times, measured drill time compared with the RTO objective, and the
   data-loss window compared with the RPO objective. It also includes the changes excluded
   from the copy, any missing WAL, and the PostgreSQL log lines showing where recovery stopped.

The status shown in the dashboard comes from real command exits and PostgreSQL logs. The full
command log is shown under *Recovery status*.

## Running it (Windows)

Requirements: **Docker Desktop** (uses WSL 2) and **Python 3.11+**. With 8 GB of RAM it runs
comfortably: two small PostgreSQL instances with `shared_buffers` of 64 MB and 32 MB.

```powershell
docker compose up -d --build
```
```powershell
python -m venv .venv
```
```powershell
.\.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
```
```powershell
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000, then **Create incident scenario**, then **Run pre-check**, then
**Start recovery drill**.

Without the dashboard:

```powershell
.\.venv\Scripts\python -m lab.cli scenario
```
```powershell
.\.venv\Scripts\python -m lab.cli drill
```

`drill` with no argument uses the suggested target, just before the deletion. You can also
pass an ISO time such as `2026-11-25T10:04:59.500Z`.

### Controlled failures

* **Missing WAL:** *Hide a required WAL segment* moves one segment into a quarantine folder. The
  pre-check reports the gap. If you tick "attempt anyway", PostgreSQL stops with
  `recovery ended before configured recovery target was reached` and the report records the
  failure. *Put hidden segments back* undoes it.
* **Target before the backup**, **invalid time**, and **original database as destination** are
  all refused by the pre-check with an explanation.

## Tests

```powershell
.\.venv\Scripts\python -m pytest
```
Unit tests (no Docker needed) cover target validation, WAL gap detection, backup selection,
the destination guard, verification mismatches, and the report's "later changes" section.

```powershell
.\.venv\Scripts\python -m pytest -m docker -s
```
End-to-end tests (Docker required): a real scenario, restore to before the deletion (expects 115),
refusal of the original as destination, and a real recovery failure with a hidden WAL segment.
GitHub Actions (`.github/workflows/ci.yml`) runs both suites on every push and uploads the drill
reports as an artifact.

## Test matrix

| Test | Expected behaviour | Where |
|---|---|---|
| Valid backup and logs | Recovers to target, verification passes | `test_drill_integration.py` |
| Target before any backup | Refused with explanation | `test_precheck.py` |
| Required WAL segment missing | Detected in pre-check; forced attempt fails, failure recorded | both |
| Invalid recovery time | Rejected | `test_model.py`, `test_precheck.py` |
| Unexpected records in restore | Verification reports the mismatch | `test_verify.py` |
| Destination is not the lab instance | Blocked | `test_precheck.py`, `test_guard.py` |
| Later valid changes exist | Report lists them as outside the copy | `test_verify.py` |
| Recovery completes | Drill time and checks recorded | `test_drill_integration.py` |

## Scope and honesty notes

* This is a lab with a fictional database on one machine. Drill times are measured here and
  say nothing about production recovery times.
* The repository keeps one full backup (`repo1-retention-full=1`), so the archive always
  matches the recorded scenario.
* The restored instance runs with `archive_mode=off` so it can never write into the original's
  WAL archive. The controller has no code path that overwrites the original database.
* PostgreSQL is used for the demonstration. Backups, transaction logs, recovery targets and
  verification apply across database systems, but SQL Server's tools and procedures differ.

## Layout

```
docker/            Dockerfile (postgres:16 + pgbackrest), pgbackrest.conf, restore entrypoint
docker-compose.yml lab-primary with WAL archiving to the pgBackRest repo volume
lab/               controller: scenario, checks, drill, docker ops, jobs, CLI
app/               FastAPI + static dashboard (screens A–E)
tests/             unit tests + Docker end-to-end tests
```
