"""A ledger shaped exactly like the one lab/scenario.py records (times in UTC)."""
from datetime import datetime, timezone

import pytest

from lab.model import seg_name

DAY = "2026-11-25T"


def ts(hms: str) -> str:
    return f"{DAY}{hms}+00:00"


def _ids(a, b):
    return list(range(a, b + 1))


def make_ledger() -> dict:
    events = [
        dict(key="seed", kind="insert", label="100 existing orders", start=ts("10:00:00.000"), end=ts("10:00:00.200"),
             ids=_ids(1, 100), wal_segment=seg_name(1, 2), count_after=100),
        dict(key="insert5", kind="insert", label="5 new orders", start=ts("10:03:00.000"), end=ts("10:03:00.100"),
             ids=_ids(101, 105), wal_segment=seg_name(1, 5), count_after=105),
        dict(key="insert10", kind="insert", label="10 more orders", start=ts("10:04:00.000"), end=ts("10:04:00.100"),
             ids=_ids(106, 115), wal_segment=seg_name(1, 6), count_after=115),
        dict(key="delete40", kind="delete", label="40 orders accidentally deleted", start=ts("10:05:00.000"),
             end=ts("10:05:00.100"), ids=_ids(21, 60), wal_segment=seg_name(1, 7), count_after=75),
        dict(key="insert3", kind="insert", label="3 new orders after the incident", start=ts("10:06:00.000"),
             end=ts("10:06:00.100"), ids=_ids(116, 118), wal_segment=seg_name(1, 8), count_after=78),
        dict(key="marker", kind="marker", label="drill marker commit", start=ts("10:07:00.000"),
             end=ts("10:07:00.100"), ids=[1], wal_segment=seg_name(1, 9), count_after=78),
    ]
    return {
        "scenario_id": "test0001", "database": "orders_demo", "stanza": "demo",
        "backup": {"label": "20261125-100100F", "type": "full", "start": ts("10:00:30.000000"),
                   "stop": ts("10:01:00.000000"), "archive_start": seg_name(1, 3), "archive_stop": seg_name(1, 4)},
        "events": events, "incident_key": "delete40", "final_count": 78,
        "suggested_target": ts("10:04:30.050000"),
    }


def backups_for(ledger) -> list[dict]:
    stop = datetime.fromisoformat(ledger["backup"]["stop"]).timestamp() - 1
    start = datetime.fromisoformat(ledger["backup"]["start"]).timestamp()
    return [{"label": ledger["backup"]["label"], "type": "full",
             "timestamp": {"start": int(start), "stop": int(stop)},
             "archive": {"start": ledger["backup"]["archive_start"], "stop": ledger["backup"]["archive_stop"]}}]


@pytest.fixture
def ledger():
    return make_ledger()


@pytest.fixture
def backups(ledger):
    return backups_for(ledger)


@pytest.fixture
def archived():
    return {seg_name(1, n) for n in range(3, 10)}


@pytest.fixture
def now():
    return datetime(2026, 11, 25, 10, 30, tzinfo=timezone.utc)
