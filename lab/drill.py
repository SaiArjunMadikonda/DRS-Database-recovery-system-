"""The recovery drill: pre-check -> restore into an isolated instance -> verify -> report."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

from . import config
from .checks import Observed, Precheck, run_prechecks, verify
from .docker_ops import Lab
from .model import iso, load_ledger, parse_ts, pg_target

DRILL_STEPS = [
    ("precheck", "Pre-checks passed"),
    ("backup", "Backup selected"),
    ("target", "Recovery target configured"),
    ("isolate", "Isolated destination prepared"),
    ("restore", "pgBackRest restore into isolated volume"),
    ("start", "Database started and replayed WAL to the target"),
    ("verify", "Verification"),
]

# PostgreSQL log lines worth showing as evidence of where recovery stopped.
EVIDENCE = re.compile(
    r"(starting point-in-time recovery|restored log file|recovery stopping|"
    r"last completed transaction|redo done|selected new timeline|archive recovery complete|"
    r"ready to accept connections|recovery ended before|FATAL|PANIC|could not)",
    re.I,
)


PROBE_NOISE = re.compile(r"the database system is (starting up|not yet accepting connections)")


def _evidence(pg_log: str) -> list[str]:
    """Recovery-relevant log lines, minus our own readiness probes hitting a starting server."""
    return [ln for ln in pg_log.splitlines()
            if EVIDENCE.search(ln) and not PROBE_NOISE.search(ln)][-60:]


def live_precheck(lab: Lab, target_raw: str, destination: str) -> Precheck:
    ledger = load_ledger(config.LEDGER_PATH)
    backups = lab.backup_info() if ledger else []
    archived = lab.archived_segments() if ledger else {}
    now = datetime.fromisoformat(lab.server_time()) if ledger else datetime.now(timezone.utc)
    return run_prechecks(target_raw, destination, ledger, backups, archived, now)


def _observe(lab: Lab, dest: config.Destination) -> Observed:
    obs = Observed(reachable=lab.is_ready(dest.name))
    if obs.reachable:
        obs.in_recovery = lab.scalar(dest.name, "select pg_is_in_recovery()") == "t"
        obs.ids = [int(r[0]) for r in lab.psql(dest.name, "select id from orders order by id", quiet=True)]
        obs.timeline = int(lab.scalar(dest.name, "select timeline_id from pg_control_checkpoint()"))
        obs.system_id = lab.scalar(dest.name, "select system_identifier from pg_control_system()")
    obs.primary_reachable = lab.is_ready(config.PRIMARY)
    if obs.primary_reachable:
        obs.primary_count = int(lab.scalar(config.PRIMARY, "select count(*) from orders"))
        obs.primary_timeline = int(lab.scalar(config.PRIMARY, "select timeline_id from pg_control_checkpoint()"))
        obs.primary_system_id = lab.scalar(config.PRIMARY, "select system_identifier from pg_control_system()")
    return obs


def _wait_for_promotion(lab: Lab, dest: config.Destination) -> tuple[bool, str]:
    """Wait until the restored instance has replayed to the target and promoted.

    Returns (ok, reason). Fails if the container exits (e.g. a FATAL because
    recovery ended before the target) or the timeout passes.
    """
    deadline = time.monotonic() + config.RECOVERY_TIMEOUT_S
    while time.monotonic() < deadline:
        st = lab.state(dest.name)
        if not st.exists or st.status in ("exited", "dead"):
            return False, f"restored instance stopped (exit code {st.exit_code})"
        if lab.is_ready(dest.name):
            try:
                if lab.scalar(dest.name, "select pg_is_in_recovery()") == "f":
                    return True, "promoted after reaching the recovery target"
            except Exception:
                pass
        time.sleep(1)
    return False, f"not promoted within {config.RECOVERY_TIMEOUT_S}s"


def run_drill(job, target_raw: str, destination: str, allow_wal_gap: bool = False) -> dict:
    lab = Lab(job.log)
    t0 = time.monotonic()
    started = datetime.now(timezone.utc)
    ledger = load_ledger(config.LEDGER_PATH)
    report: dict = {
        "drill_id": job.id, "started": iso(started), "requested_target": target_raw,
        "destination": destination, "scenario_id": ledger["scenario_id"] if ledger else None,
        "objectives": {"rto_s": config.RTO_OBJECTIVE_S, "rpo_s": config.RPO_OBJECTIVE_S},
        "forced_past_wal_check": False,
    }

    def finish(result: str, failure: str | None = None) -> dict:
        report["result"] = result
        report["failure"] = failure
        report["completed"] = iso(datetime.now(timezone.utc))
        report["elapsed_s"] = round(time.monotonic() - t0, 2)
        report["steps"] = [s.to_dict() for s in job.steps]
        config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        (config.REPORTS_DIR / f"{job.id}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        report["failed"] = result != "successful"
        return report

    # -- pre-check
    try:
        with job.step("precheck") as s:
            pc = live_precheck(lab, target_raw, destination)
            report["precheck"] = pc.to_dict()
            if not pc.can_proceed(allow_wal_gap):
                bad = [c for c in pc.checks if not c.ok]
                s.detail = "; ".join(f"{c.label}: {c.detail}" for c in bad)
                raise RuntimeError(s.detail)
            if not pc.ok:
                report["forced_past_wal_check"] = True
                s.detail = "WAL gap detected; continuing by request to observe the real failure"
            else:
                s.detail = f"{len(pc.checks)} checks passed"
    except Exception as exc:
        return finish("blocked", str(exc))

    target = pc.target
    plan = pc.plan
    dest = config.RESTORE_DESTINATIONS[destination]
    report["target"] = iso(target)
    report["plan"] = plan

    try:
        with job.step("backup") as s:
            report["backup"] = ledger["backup"]
            s.detail = f"{plan['backup_label']} (finished {ledger['backup']['stop']})"

        with job.step("target") as s:
            s.detail = f"--type=time --target='{pg_target(target)}' --target-action=promote"

        with job.step("isolate") as s:
            lab.reset_destination(dest)
            s.detail = f"fresh volume {dest.volume}; original {config.PRIMARY} untouched"

        with job.step("restore") as s:
            lab.run_restore(dest, plan["backup_label"], pg_target(target))
            s.detail = "base backup files restored, recovery settings written"

        with job.step("start") as s:
            lab.start_restored(dest, job.id)
            ok, reason = _wait_for_promotion(lab, dest)
            pg_log = lab.logs(dest.name)
            report["recovery_log"] = _evidence(pg_log)
            s.detail = reason
            if not ok:
                fatal = [ln.split("FATAL:", 1)[1].strip() for ln in report["recovery_log"] if "FATAL:" in ln]
                if fatal:
                    reason = f"{reason}: PostgreSQL reported \"{fatal[-1]}\""
                    s.detail = reason
                raise RuntimeError(reason)

        with job.step("verify") as s:
            obs = _observe(lab, dest)
            checks = verify(ledger, target, obs)
            report["verification"] = [c.to_dict() for c in checks]
            report["recovered_count"] = len(obs.ids)
            report["original_count"] = obs.primary_count
            failed = [c for c in checks if not c.ok]
            s.detail = f"{len(checks) - len(failed)}/{len(checks)} checks passed"
            if failed:
                raise RuntimeError("verification mismatch: " + "; ".join(c.label for c in failed))
    except Exception as exc:
        report.setdefault("recovery_log", _evidence(lab.logs(dest.name)))
        _add_impact(report, ledger, target)
        report.pop("rpo", None)  # no recovered copy, so no data-loss result to claim
        return finish("failed", str(exc).splitlines()[0])

    _add_impact(report, ledger, target)
    report["rto"] = {"measured_s": round(time.monotonic() - t0, 2), "objective_s": config.RTO_OBJECTIVE_S}
    report["rto"]["met"] = report["rto"]["measured_s"] <= config.RTO_OBJECTIVE_S
    return finish("successful")


def _add_impact(report: dict, ledger: dict, target) -> None:
    """What the recovered copy does NOT contain, and the resulting data-loss window."""
    by_key = {e["key"]: e for e in ledger["events"]}
    excluded = [by_key[k] for k in report.get("plan", {}).get("excluded_events", [])]
    incident = by_key[ledger["incident_key"]]
    later_valid = [e for e in excluded if e["key"] != ledger["incident_key"]]
    last_change = max((parse_ts(e["end"]) for e in excluded), default=None)
    report["excluded_changes"] = [
        {"key": e["key"], "label": e["label"], "at": e["end"], "rows": len(e["ids"]),
         "is_incident": e["key"] == ledger["incident_key"]} for e in excluded
    ]
    report["needs_reconciliation"] = [
        {"label": e["label"], "rows": len(e["ids"]), "ids": e["ids"]} for e in later_valid
    ]
    window = (last_change - target).total_seconds() if last_change else 0.0
    report["rpo"] = {
        "data_loss_window_s": round(window, 3),
        "objective_s": config.RPO_OBJECTIVE_S,
        "met": window <= config.RPO_OBJECTIVE_S,
        "target_to_incident_s": round((parse_ts(incident["start"]) - target).total_seconds(), 3),
    }
