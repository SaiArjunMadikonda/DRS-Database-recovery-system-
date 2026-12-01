from lab.checks import run_prechecks
from lab.model import seg_name

T = "2026-11-25T10:04:59Z"


def by_key(pc):
    return {c.key: c for c in pc.checks}


def test_valid_backup_and_logs_pass(ledger, backups, archived, now):
    pc = run_prechecks(T, "lab-restore", ledger, backups, archived, now)
    assert pc.ok, [c for c in pc.checks if not c.ok]
    assert pc.plan["expected_count"] == 115
    assert pc.plan["backup_label"] == ledger["backup"]["label"]


def test_target_before_any_backup_is_explained(ledger, backups, archived, now):
    pc = run_prechecks("2026-11-25T10:00:50Z", "lab-restore", ledger, backups, archived, now)
    c = by_key(pc)["backup"]
    assert not c.ok and "after the target" in c.detail
    assert not pc.can_proceed(allow_wal_gap=True)


def test_no_backups_at_all(ledger, archived, now):
    pc = run_prechecks(T, "lab-restore", ledger, [], archived, now)
    assert "No backups" in by_key(pc)["backup"].detail


def test_missing_wal_segment_is_reported_and_overridable(ledger, backups, archived, now):
    gap = seg_name(1, 6)
    pc = run_prechecks(T, "lab-restore", ledger, backups, archived - {gap}, now)
    c = by_key(pc)["wal"]
    assert not c.ok and gap in c.detail and c.overridable
    assert not pc.can_proceed(allow_wal_gap=False)
    assert pc.can_proceed(allow_wal_gap=True)
    assert pc.plan["missing_segments"] == [gap]


def test_segment_after_needed_range_does_not_matter(ledger, backups, archived, now):
    pc = run_prechecks(T, "lab-restore", ledger, backups, archived - {seg_name(1, 9)}, now)
    assert pc.ok


def test_invalid_time_rejected(ledger, backups, archived, now):
    pc = run_prechecks("10:04:59", "lab-restore", ledger, backups, archived, now)
    assert not pc.ok and pc.checks[0].key == "target"


def test_future_target_rejected(ledger, backups, archived, now):
    pc = run_prechecks("2026-11-25T11:00:00Z", "lab-restore", ledger, backups, archived, now)
    assert "future" in by_key(pc)["target"].detail


def test_target_inside_event_window_is_ambiguous(ledger, backups, archived, now):
    pc = run_prechecks("2026-11-25T10:05:00.050Z", "lab-restore", ledger, backups, archived, now)
    assert "ambiguous" in by_key(pc)["target"].detail


def test_target_after_last_archived_commit_rejected(ledger, backups, archived, now):
    pc = run_prechecks("2026-11-25T10:08:00Z", "lab-restore", ledger, backups, archived, now)
    assert "last archived commit" in by_key(pc)["target"].detail


def test_original_database_is_refused_as_destination(ledger, backups, archived, now):
    pc = run_prechecks(T, "lab-primary", ledger, backups, archived, now)
    assert not by_key(pc)["dest_lab"].ok
    assert not pc.can_proceed(allow_wal_gap=True)


def test_unknown_destination_is_refused(ledger, backups, archived, now):
    pc = run_prechecks(T, "prod-db", ledger, backups, archived, now)
    assert not by_key(pc)["dest_lab"].ok


def test_no_scenario(backups, archived, now):
    pc = run_prechecks(T, "lab-restore", None, backups, archived, now)
    assert not pc.ok and pc.checks[0].key == "scenario"
