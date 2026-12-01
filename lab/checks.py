"""Pre-checks (before restore) and verification (after restore). Pure logic."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from . import config
from .model import (TargetError, event_containing, expected_state, iso, parse_target, parse_ts,
                    recoverable_window, required_segments)


@dataclass
class Check:
    key: str
    label: str
    ok: bool
    detail: str = ""
    # Overridable checks may be bypassed to observe a real recovery failure.
    overridable: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Precheck:
    ok: bool
    checks: list[Check]
    target: datetime | None = None
    plan: dict[str, Any] = field(default_factory=dict)

    @property
    def blocking(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and not c.overridable]

    def can_proceed(self, allow_wal_gap: bool) -> bool:
        return not self.blocking and (self.ok or allow_wal_gap)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "target": iso(self.target) if self.target else None,
            "checks": [c.to_dict() for c in self.checks],
            "plan": self.plan,
        }


def run_prechecks(
    target_raw: str,
    destination_name: str,
    ledger: dict | None,
    backups: list[dict],
    archived: set[str] | dict,
    server_now: datetime,
) -> Precheck:
    checks: list[Check] = []

    # 1. target
    try:
        target = parse_target(target_raw)
    except TargetError as exc:
        return Precheck(False, [Check("target", "Recovery target is valid", False, str(exc))])

    if ledger is None:
        return Precheck(False, [Check("scenario", "A recorded incident scenario exists", False,
                                      "No scenario has been run yet. Create the incident first.")], target)

    if target > server_now:
        checks.append(Check("target", "Recovery target is valid", False,
                            f"{iso(target)} is in the future (database clock: {iso(server_now)})."))
    elif (inside := event_containing(ledger, target)) is not None:
        checks.append(Check("target", "Recovery target is valid", False,
                            f"Target falls inside the commit window of '{inside['label']}' "
                            f"({inside['start']} - {inside['end']}); the outcome would be ambiguous. "
                            "Pick a time between events."))
    else:
        earliest, latest = recoverable_window(ledger)
        if target > latest:
            checks.append(Check("target", "Recovery target is valid", False,
                                f"Target is after the last archived commit ({iso(latest)}). Recovery could "
                                "not confirm it reached the target, so PostgreSQL would stop with an error."))
        else:
            checks.append(Check("target", "Recovery target is valid", True, f"{iso(target)} (UTC)"))

    # 2. backup finished before target
    label = ledger["backup"]["label"]
    known = {b["label"]: b for b in backups}
    suitable = [b for b in backups
                if b["timestamp"]["stop"] + 1 <= target.timestamp()]
    if not suitable:
        first = min((b["timestamp"]["stop"] for b in backups), default=None)
        why = ("No backups exist in the repository." if first is None else
               f"The earliest backup finished at {iso(datetime.fromtimestamp(first + 1, target.tzinfo))}, "
               "after the target. A backup can only roll forward, never backward.")
        checks.append(Check("backup", "A backup finished before the target", False, why))
        chosen = None
    else:
        chosen = max(suitable, key=lambda b: b["timestamp"]["stop"])
        if chosen["label"] != label or label not in known:
            checks.append(Check("backup", "A backup finished before the target", False,
                                f"Selected backup {chosen['label']} is not the one recorded for this scenario "
                                f"({label}); re-run the scenario."))
        else:
            checks.append(Check("backup", "A backup finished before the target", True,
                                f"{label}, finished {ledger['backup']['stop']}"))

    # 3. WAL coverage
    needed: list[str] = []
    missing: list[str] = []
    if chosen is not None:
        needed = required_segments(ledger, target)
        missing = [s for s in needed if s not in archived]
        if missing:
            checks.append(Check("wal", "Required archived WAL is available", False,
                                f"Missing {len(missing)} of {len(needed)} segments: {', '.join(missing)}. "
                                "Replay cannot reach the target past this gap.", overridable=True))
        else:
            checks.append(Check("wal", "Required archived WAL is available", True,
                                f"{len(needed)} contiguous segments {needed[0]} .. {needed[-1]}"))
    else:
        checks.append(Check("wal", "Required archived WAL is available", False,
                            "Not evaluated: no usable backup."))

    # 4/5. destination
    dest = config.RESTORE_DESTINATIONS.get(destination_name)
    if dest is None or destination_name == config.PRIMARY:
        checks.append(Check("dest_lab", "Destination is a designated test instance", False,
                            f"{destination_name!r} is not on the restore allow-list "
                            f"({', '.join(config.RESTORE_DESTINATIONS)})."))
        checks.append(Check("dest_separate", "Destination is separate from the original", False,
                            "Not evaluated: destination refused."))
    else:
        checks.append(Check("dest_lab", "Destination is a designated test instance", True,
                            f"{dest.name} (label {config.ROLE_LABEL}=restore-target)"))
        overlap = (dest.volume in (config.PRIMARY_VOLUME, config.REPO_VOLUME)
                   or dest.host_port == config.PRIMARY_HOST_PORT)
        checks.append(Check("dest_separate", "Destination is separate from the original", not overlap,
                            "overlaps the original's volume or port" if overlap else
                            f"own volume {dest.volume}, port {dest.host_port}; "
                            f"original {config.PRIMARY} is never written to"))

    exp = expected_state(ledger, target)
    plan = {
        "backup_label": chosen["label"] if chosen else None,
        "required_segments": needed,
        "missing_segments": missing,
        "expected_count": exp["count"],
        "included_events": exp["included"],
        "excluded_events": exp["excluded"],
        "destination": destination_name,
    }
    return Precheck(all(c.ok for c in checks), checks, target, plan)


@dataclass
class Observed:
    reachable: bool
    in_recovery: bool | None = None
    ids: list[int] = field(default_factory=list)
    timeline: int | None = None
    system_id: str | None = None
    primary_reachable: bool = False
    primary_count: int | None = None
    primary_timeline: int | None = None
    primary_system_id: str | None = None


def verify(ledger: dict, target: datetime, obs: Observed) -> list[Check]:
    exp = expected_state(ledger, target)
    expected = exp["ids"]
    got = set(obs.ids)
    by_key = {e["key"]: e for e in ledger["events"]}
    incident = by_key[ledger["incident_key"]]
    incident_before_target = parse_ts(incident["end"]) < target
    checks: list[Check] = []

    checks.append(Check("accessible", "Recovered database is accessible and promoted",
                        obs.reachable and obs.in_recovery is False,
                        "accepting connections, read-write" if obs.reachable and obs.in_recovery is False
                        else "not reachable" if not obs.reachable else "still in recovery"))
    if not obs.reachable:
        return checks

    checks.append(Check("count", "Record count matches the expected state at the target",
                        len(got) == len(expected), f"expected {len(expected)}, found {len(got)}"))

    missing = sorted(expected - got)
    checks.append(Check("present", "Expected pre-target records are present", not missing,
                        "all present" if not missing else f"{len(missing)} missing, e.g. {missing[:10]}"))

    deleted = set(incident["ids"])
    if incident_before_target:
        back = sorted(deleted & got)
        checks.append(Check("incident", "Incident is included (target is after it)", not back,
                            "target is after the deletion, so the deleted rows are correctly absent"
                            if not back else f"{len(back)} deleted rows unexpectedly present"))
    else:
        restored = deleted & got
        checks.append(Check("incident", "Accidental deletion is absent from the recovered copy",
                            restored == deleted,
                            f"{len(restored)} of {len(deleted)} deleted orders are back"))

    later_ids: set[int] = set()
    for key in exp["excluded"]:
        e = by_key[key]
        if e["kind"] == "insert":
            later_ids |= set(e["ids"])
    leaked = sorted(later_ids & got)
    unexpected = sorted(got - expected - later_ids)
    checks.append(Check("later", "Changes after the target are not in the recovered copy",
                        not leaked and not unexpected,
                        f"{len(later_ids)} later-created orders correctly absent" if not leaked and not unexpected
                        else f"later rows present: {leaked[:10]}; unknown rows: {unexpected[:10]}"))

    separate = (obs.primary_reachable and obs.primary_count == ledger["final_count"]
                and obs.timeline is not None and obs.primary_timeline is not None
                and obs.timeline != obs.primary_timeline)
    checks.append(Check("separate", "Original demonstration database remains separate", separate,
                        f"original still has {obs.primary_count} orders on timeline {obs.primary_timeline}; "
                        f"recovered copy is on timeline {obs.timeline}"))

    same_cluster = obs.system_id is not None and obs.system_id == obs.primary_system_id
    checks.append(Check("lineage", "Recovered copy comes from this database's backup", same_cluster,
                        f"system identifier {obs.system_id}"))
    return checks
