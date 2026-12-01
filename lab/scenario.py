"""Builds the repeatable fictional incident on the demo primary.

Timeline (gaps of EVENT_GAP_S seconds, times read from the DB server clock):
  seed 100 orders -> full base backup -> +5 -> +10 -> DELETE 40 -> +3 -> marker
Each event's commit window and WAL segment are recorded in the ledger, which is
later used for pre-checks and verification.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from . import config
from .docker_ops import GuardError, Lab
from .model import iso, save_ledger, suggested_target

SCENARIO_STEPS = [
    ("primary", "Demo database reachable"),
    ("stanza", "pgBackRest stanza and WAL archiving verified"),
    ("seed", "100 fictional orders created"),
    ("backup", "Full base backup completed"),
    ("incident", "Incident replayed (+5, +10, delete 40, +3)"),
    ("archive", "WAL for the whole timeline archived"),
]

SEED_SQL = """
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS lab_marker;
CREATE TABLE orders (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_name text          NOT NULL,
    amount        numeric(10,2) NOT NULL,
    status        text          NOT NULL,
    created_at    timestamptz   NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE lab_marker (id serial PRIMARY KEY, note text, at timestamptz DEFAULT clock_timestamp());
"""

CUSTOMERS = (
    "'Avery Finch','Blake Moreno','Casey Lund','Devon Hale','Emery Stone','Frankie Ito',"
    "'Gray Okafor','Harper Vance','Indigo Reyes','Jules Novak','Kai Brennan','Lane Duarte'"
)


def insert_sql(n: int, offset: int) -> str:
    return (
        "INSERT INTO orders (customer_name, amount, status) "
        f"SELECT (ARRAY[{CUSTOMERS}])[1 + ((g + {offset}) % 12)], "
        f"round((12 + ((g + {offset}) * 37) % 480)::numeric + 0.99, 2), "
        f"(ARRAY['pending','paid','shipped'])[1 + ((g + {offset}) % 3)] "
        f"FROM generate_series(1, {n}) AS g RETURNING id"
    )


# The "accidental" cleanup: meant to remove a handful of test orders, but the
# filter matched 40 real ones.
DELETE_SQL = (
    "DELETE FROM orders WHERE id IN "
    "(SELECT id FROM orders ORDER BY id OFFSET 20 LIMIT 40) RETURNING id"
)


def _record(lab: Lab, key: str, kind: str, label: str, sql: str) -> dict:
    p = config.PRIMARY
    start = lab.server_time(p)
    rows = lab.psql(p, sql, quiet=True)
    end = lab.server_time(p)
    segment = lab.scalar(p, "select pg_walfile_name(pg_current_wal_lsn())")
    lab.scalar(p, "select pg_switch_wal()")  # one segment per event: clearer timeline
    count = int(lab.scalar(p, "select count(*) from orders"))
    ids = sorted(int(r[0]) for r in rows if r and r[0].isdigit())
    if lab.log:
        lab.log.write(f"  event {key}: {len(ids)} rows, commit between {start} and {end}, WAL {segment}")
    return {
        "key": key, "kind": kind, "label": label, "start": start, "end": end,
        "ids": ids, "wal_segment": segment, "count_after": count,
    }


def build_incident(lab: Lab, step) -> dict:
    events: list[dict] = []

    with step("primary") as s:
        st = lab.state(config.PRIMARY)
        if not st.exists or st.status != "running":
            raise RuntimeError("lab-primary is not running. Start it with: docker compose up -d --build")
        if st.role != "primary":
            raise GuardError("lab-primary is missing the recoverylab.role=primary label")
        lab.wait_ready(config.PRIMARY)
        s.detail = f"server time {lab.server_time()}"

    with step("stanza") as s:
        lab.pgbackrest("stanza-create")
        lab.pgbackrest("check")
        s.detail = "archive_command pushes WAL to the pgBackRest repository"

    with step("seed") as s:
        lab.psql_script(config.PRIMARY, SEED_SQL)
        events.append(_record(lab, "seed", "insert", "100 existing orders", insert_sql(100, 0)))
        s.detail = f"{events[-1]['count_after']} orders"

    with step("backup") as s:
        lab.pgbackrest("--type=full", "backup", timeout=900)
        backups = lab.backup_info()
        if not backups:
            raise RuntimeError("pgBackRest reported no backups after the backup command")
        b = backups[-1]
        backup = {
            "label": b["label"],
            "type": b["type"],
            "start": iso(datetime.fromtimestamp(b["timestamp"]["start"], timezone.utc)),
            # pgBackRest stores whole seconds; round the stop time up so the
            # "backup finished before target" check is never optimistic.
            "stop": iso(datetime.fromtimestamp(b["timestamp"]["stop"] + 1, timezone.utc)),
            "archive_start": b["archive"]["start"],
            "archive_stop": b["archive"]["stop"],
        }
        s.detail = f"{backup['label']} (WAL {backup['archive_start']}..{backup['archive_stop']})"

    with step("incident") as s:
        plan = [
            ("insert5", "insert", "5 new orders", insert_sql(5, 100)),
            ("insert10", "insert", "10 more orders", insert_sql(10, 105)),
            ("delete40", "delete", "40 orders accidentally deleted", DELETE_SQL),
            ("insert3", "insert", "3 new orders after the incident", insert_sql(3, 115)),
        ]
        for key, kind, label, sql in plan:
            time.sleep(config.EVENT_GAP_S)
            events.append(_record(lab, key, kind, label, sql))
        s.detail = " -> ".join(str(e["count_after"]) for e in events)

    with step("archive") as s:
        time.sleep(config.EVENT_GAP_S)
        # A final commit gives recovery a "later" transaction to stop at, so any
        # target up to this point can be confirmed as reached.
        events.append(_record(lab, "marker", "marker", "drill marker commit",
                              "INSERT INTO lab_marker (note) VALUES ('end of scenario') RETURNING id"))
        lab.pgbackrest("check")  # forces a WAL switch and waits for it to be archived
        segs = lab.archived_segments()
        missing = [e["wal_segment"] for e in events if e["wal_segment"] not in segs and e["key"] != "seed"]
        if missing:
            raise RuntimeError(f"WAL segments not archived: {', '.join(missing)}")
        s.detail = f"{len(segs)} segments in archive"

    ledger = {
        "scenario_id": uuid.uuid4().hex[:8],
        "created_at": iso(datetime.now(timezone.utc)),
        "database": config.DB_NAME,
        "stanza": config.STANZA,
        "backup": backup,
        "events": events,
        "incident_key": "delete40",
        "final_count": events[-2]["count_after"],
    }
    ledger["suggested_target"] = iso(suggested_target(ledger))
    save_ledger(config.LEDGER_PATH, ledger)
    return ledger


# ---------- controlled faults ----------
def hide_segment(lab: Lab, segment: str) -> str:
    segs = lab.archived_segments()
    if segment not in segs:
        raise RuntimeError(f"segment {segment} is not in the archive")
    lab.docker("exec", "-u", "postgres", config.PRIMARY, "mkdir", "-p", config.QUARANTINE_PATH)
    lab.docker("exec", "-u", "postgres", config.PRIMARY, "mv", segs[segment], config.QUARANTINE_PATH + "/")
    return segs[segment]


def restore_hidden_segments(lab: Lab) -> int:
    """Move quarantined segments back to where pgBackRest expects them."""
    moved = 0
    for path in lab.quarantined_segments():
        base = path.rsplit("/", 1)[-1]
        name = base.split("-", 1)[0]
        # archive/<stanza>/<archive-id>/<first 16 chars>/<file>
        archive_ids = lab.docker("exec", "-u", "postgres", config.PRIMARY,
                                 "ls", f"{config.REPO_PATH}/archive/{config.STANZA}").split()
        archive_id = sorted(a for a in archive_ids if "-" in a)[-1]
        dest = f"{config.REPO_PATH}/archive/{config.STANZA}/{archive_id}/{name[:16]}/"
        lab.docker("exec", "-u", "postgres", config.PRIMARY, "mkdir", "-p", dest)
        lab.docker("exec", "-u", "postgres", config.PRIMARY, "mv", path, dest)
        moved += 1
    return moved
