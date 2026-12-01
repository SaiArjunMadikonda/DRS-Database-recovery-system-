from lab.checks import Observed, verify
from lab.drill import _add_impact
from lab.model import expected_state, parse_target

T = parse_target("2026-11-25T10:04:59Z")


def good_obs(ledger, target=T, **kw):
    base = dict(reachable=True, in_recovery=False, ids=sorted(expected_state(ledger, target)["ids"]),
                timeline=2, system_id="7400", primary_reachable=True, primary_count=78,
                primary_timeline=1, primary_system_id="7400")
    base.update(kw)
    return Observed(**base)


def failed(checks):
    return {c.key for c in checks if not c.ok}


def test_correct_recovery_passes_all_checks(ledger):
    checks = verify(ledger, T, good_obs(ledger))
    assert failed(checks) == set()
    assert len(checks) == 7


def test_unexpected_later_records_reported(ledger):
    obs = good_obs(ledger)
    obs.ids = obs.ids + [116, 117]
    assert {"count", "later"} <= failed(verify(ledger, T, obs))


def test_missing_deleted_records_reported(ledger):
    obs = good_obs(ledger)
    obs.ids = [i for i in obs.ids if not 21 <= i <= 30]
    assert {"count", "present", "incident"} <= failed(verify(ledger, T, obs))


def test_primary_changed_means_not_separate(ledger):
    assert "separate" in failed(verify(ledger, T, good_obs(ledger, primary_count=115)))


def test_same_timeline_means_not_separate(ledger):
    assert "separate" in failed(verify(ledger, T, good_obs(ledger, timeline=1)))


def test_unreachable_restore(ledger):
    checks = verify(ledger, T, Observed(reachable=False))
    assert [c.key for c in checks] == ["accessible"] and not checks[0].ok


def test_still_in_recovery(ledger):
    assert "accessible" in failed(verify(ledger, T, good_obs(ledger, in_recovery=True)))


def test_target_after_incident_expects_rows_gone(ledger):
    t = parse_target("2026-11-25T10:05:30Z")
    checks = verify(ledger, t, good_obs(ledger, target=t))
    assert failed(checks) == set()
    assert next(c for c in checks if c.key == "incident").label.startswith("Incident is included")


def test_report_explains_later_changes(ledger):
    report = {"plan": {"excluded_events": ["delete40", "insert3"]}}
    _add_impact(report, ledger, T)
    assert [e["key"] for e in report["excluded_changes"]] == ["delete40", "insert3"]
    assert report["needs_reconciliation"] == [
        {"label": "3 new orders after the incident", "rows": 3, "ids": [116, 117, 118]}]
    assert report["rpo"]["target_to_incident_s"] == 1.0


def test_evidence_drops_probe_noise_keeps_real_fatal():
    from lab.drill import _evidence
    log = "\n".join([
        "LOG:  starting point-in-time recovery to 2026-12-01 17:44:39+00",
        "FATAL:  the database system is starting up",
        "FATAL:  the database system is not yet accepting connections",
        "LOG:  recovery stopping before commit of transaction 760",
        "FATAL:  recovery ended before configured recovery target was reached",
        "LOG:  checkpoint starting: time",
    ])
    assert _evidence(log) == [
        "LOG:  starting point-in-time recovery to 2026-12-01 17:44:39+00",
        "LOG:  recovery stopping before commit of transaction 760",
        "FATAL:  recovery ended before configured recovery target was reached",
    ]
