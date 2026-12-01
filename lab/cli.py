"""Command-line entry point: python -m lab.cli scenario | drill [TARGET] | precheck [TARGET]"""
from __future__ import annotations

import json
import sys

from . import config
from .docker_ops import Lab
from .drill import DRILL_STEPS, live_precheck, run_drill
from .jobs import JobManager
from .model import load_ledger
from .scenario import SCENARIO_STEPS, build_incident


def _target(args: list[str]) -> str:
    if args:
        return args[0]
    ledger = load_ledger(config.LEDGER_PATH)
    if not ledger:
        sys.exit("No scenario yet: run `python -m lab.cli scenario` first.")
    return ledger["suggested_target"]


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("scenario", "precheck", "drill"):
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    jm = JobManager()
    if cmd == "scenario":
        job = jm.run_sync("scenario", SCENARIO_STEPS, lambda j: {"ledger": build_incident(Lab(j.log), j.step)})
    elif cmd == "precheck":
        print(json.dumps(live_precheck(Lab(), _target(rest), config.DEFAULT_DESTINATION).to_dict(), indent=2))
        return 0
    else:
        force = "--allow-wal-gap" in rest
        rest = [a for a in rest if not a.startswith("--")]
        job = jm.run_sync("drill", DRILL_STEPS,
                          lambda j: run_drill(j, _target(rest), config.DEFAULT_DESTINATION, force))
    print("\n".join(job.log.lines()))
    for s in job.steps:
        print(f"[{s.status:>7}] {s.label}  {s.detail}")
    if job.kind == "drill" and job.result:
        print(f"\nResult: {job.result['result']}  recovered={job.result.get('recovered_count')}  "
              f"elapsed={job.result['elapsed_s']}s  report=data/reports/{job.id}.json")
    if job.error:
        print("ERROR:", job.error)
    return 0 if job.status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
