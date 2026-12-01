"""Pure helpers: timestamps, WAL segment arithmetic, ledger interpretation.

No I/O here, so everything is unit-testable without Docker.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SEG_RE = re.compile(r"^([0-9A-F]{8})([0-9A-F]{8})([0-9A-F]{8})$")
SEGS_PER_LOG = 0x100  # 16 MB WAL segments (PostgreSQL default)


class TargetError(ValueError):
    pass


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse_target(raw: str) -> datetime:
    """Parse a user-supplied recovery target. A time zone is mandatory."""
    if not raw or not raw.strip():
        raise TargetError("Enter a recovery target time.")
    text = raw.strip().replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise TargetError(
            f"{raw!r} is not a valid timestamp. Use ISO-8601, e.g. 2026-11-25T10:04:59.500Z"
        ) from None
    if dt.tzinfo is None:
        raise TargetError("The recovery target must include a time zone (for example Z or +00:00).")
    return dt.astimezone(timezone.utc)


def pg_target(dt: datetime) -> str:
    """Format for PostgreSQL recovery_target_time (explicit UTC offset)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f+00")


# ---------- WAL segments ----------
def seg_parts(name: str) -> tuple[int, int]:
    m = SEG_RE.match(name)
    if not m:
        raise ValueError(f"not a WAL segment name: {name!r}")
    tli, log, seg = (int(g, 16) for g in m.groups())
    return tli, log * SEGS_PER_LOG + seg


def seg_name(tli: int, number: int) -> str:
    return f"{tli:08X}{number // SEGS_PER_LOG:08X}{number % SEGS_PER_LOG:08X}"


def seg_range(first: str, last: str) -> list[str]:
    tli1, a = seg_parts(first)
    tli2, b = seg_parts(last)
    if tli1 != tli2:
        raise ValueError("segment range crosses timelines")
    return [seg_name(tli1, n) for n in range(a, b + 1)]


# ---------- ledger ----------
def load_ledger(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")


def order_events(ledger: dict) -> list[dict]:
    """Scenario events that changed the orders table, in order."""
    return [e for e in ledger["events"] if e["kind"] in ("insert", "delete")]


def recoverable_window(ledger: dict) -> tuple[datetime, datetime]:
    """(earliest, latest) target this scenario's backup + WAL can reach.

    Earliest: after the base backup finished (PostgreSQL must replay past the
    backup's end to be consistent). Latest: before the final marker commit,
    because recovery stops only when it sees a commit later than the target.
    """
    backup_stop = parse_ts(ledger["backup"]["stop"])
    marker = next(e for e in ledger["events"] if e["kind"] == "marker")
    return backup_stop, parse_ts(marker["start"])


def event_containing(ledger: dict, target: datetime) -> dict | None:
    for e in ledger["events"]:
        if parse_ts(e["start"]) <= target <= parse_ts(e["end"]):
            return e
    return None


def expected_state(ledger: dict, target: datetime) -> dict[str, Any]:
    """Which order IDs must exist in a copy recovered to `target`."""
    ids: set[int] = set()
    included, excluded = [], []
    for e in order_events(ledger):
        if parse_ts(e["end"]) < target:
            included.append(e["key"])
            if e["kind"] == "insert":
                ids |= set(e["ids"])
            else:
                ids -= set(e["ids"])
        else:
            excluded.append(e["key"])
    return {"ids": ids, "count": len(ids), "included": included, "excluded": excluded}


def required_segments(ledger: dict, target: datetime) -> list[str]:
    """WAL needed to replay from the backup to the first commit after target."""
    first = ledger["backup"]["archive_start"]
    after = [e for e in ledger["events"] if parse_ts(e["start"]) > target and e.get("wal_segment")]
    last = after[0]["wal_segment"] if after else ledger["events"][-1]["wal_segment"]
    if seg_parts(last)[1] < seg_parts(first)[1]:
        return [first]
    return seg_range(first, last)


def suggested_target(ledger: dict) -> datetime:
    """Midpoint between the event before the incident and the incident."""
    events = ledger["events"]
    idx = next(i for i, e in enumerate(events) if e["key"] == ledger["incident_key"])
    before, incident = events[idx - 1], events[idx]
    a, b = parse_ts(before["end"]), parse_ts(incident["start"])
    return a + (b - a) / 2
