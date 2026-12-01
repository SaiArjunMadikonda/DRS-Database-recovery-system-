"""End-to-end drills against real containers. Run with:  pytest -m docker

Requires `docker compose up -d --build` first. Each test creates a fresh scenario.
"""
import pytest

from lab import config
from lab.docker_ops import Lab
from lab.drill import DRILL_STEPS, live_precheck, run_drill
from lab.jobs import JobManager
from lab.model import load_ledger
from lab.scenario import SCENARIO_STEPS, build_incident, hide_segment, restore_hidden_segments

pytestmark = pytest.mark.docker


@pytest.fixture(scope="module")
def scenario():
    jm = JobManager()
    job = jm.run_sync("scenario", SCENARIO_STEPS, lambda j: {"ledger": build_incident(Lab(j.log), j.step)})
    print("\n".join(job.log.lines()))
    assert job.status == "succeeded", job.error
    return job.result["ledger"]


def drill(target, force=False):
    jm = JobManager()
    job = jm.run_sync("drill", DRILL_STEPS, lambda j: run_drill(j, target, "lab-restore", force))
    print("\n".join(job.log.lines()))
    return job


def test_recover_to_just_before_deletion(scenario):
    job = drill(scenario["suggested_target"])
    r = job.result
    assert r["result"] == "successful", r.get("failure")
    assert r["recovered_count"] == 115
    assert all(c["ok"] for c in r["verification"])
    assert any("recovery stopping before commit" in ln for ln in r["recovery_log"])
    # the original is untouched
    assert int(Lab().scalar(config.PRIMARY, "select count(*) from orders")) == 78


def test_original_refused_as_destination(scenario):
    pc = live_precheck(Lab(), scenario["suggested_target"], "lab-primary")
    assert not pc.can_proceed(allow_wal_gap=True)


def test_missing_wal_detected_then_fails_for_real(scenario):
    ledger = load_ledger(config.LEDGER_PATH)
    insert10 = next(e for e in ledger["events"] if e["key"] == "insert10")
    lab = Lab()
    hide_segment(lab, insert10["wal_segment"])
    try:
        pc = live_precheck(lab, ledger["suggested_target"], "lab-restore")
        assert pc.plan["missing_segments"] == [insert10["wal_segment"]]
        job = drill(ledger["suggested_target"], force=True)
        assert job.result["result"] == "failed"
        assert "recovery ended before configured recovery target" in job.result["failure"]
        assert "rpo" not in job.result
        assert any("recovery ended before configured recovery target" in ln
                   for ln in job.result["recovery_log"])
    finally:
        restore_hidden_segments(lab)
