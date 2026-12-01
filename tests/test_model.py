from datetime import datetime, timezone

import pytest

from lab.model import (TargetError, expected_state, parse_target, pg_target, required_segments, seg_name,
                       seg_parts, seg_range, suggested_target)


def test_parse_target_requires_timezone():
    with pytest.raises(TargetError, match="time zone"):
        parse_target("2026-11-25 10:04:59")


@pytest.mark.parametrize("bad", ["", "   ", "yesterday", "2026-13-40T99:00:00Z"])
def test_parse_target_rejects_invalid(bad):
    with pytest.raises(TargetError):
        parse_target(bad)


def test_parse_target_normalises_to_utc():
    dt = parse_target("2026-11-25T05:04:59.5-05:00")
    assert dt == datetime(2026, 11, 25, 10, 4, 59, 500000, tzinfo=timezone.utc)
    assert pg_target(dt) == "2026-11-25 10:04:59.500000+00"


def test_segment_arithmetic_crosses_log_boundary():
    assert seg_name(1, 0xFF) == "0000000100000000000000FF"
    assert seg_name(1, 0x100) == "000000010000000100000000"
    assert seg_parts("000000010000000100000000") == (1, 0x100)
    assert seg_range("0000000100000000000000FE", "000000010000000100000001") == [
        "0000000100000000000000FE", "0000000100000000000000FF",
        "000000010000000100000000", "000000010000000100000001"]


def test_expected_state_before_deletion_is_115(ledger):
    st = expected_state(ledger, parse_target("2026-11-25T10:04:59Z"))
    assert st["count"] == 115
    assert set(range(21, 61)) <= st["ids"]
    assert st["excluded"] == ["delete40", "insert3"]


def test_expected_state_after_deletion(ledger):
    st = expected_state(ledger, parse_target("2026-11-25T10:05:30Z"))
    assert st["count"] == 75
    assert not set(range(21, 61)) & st["ids"]


def test_required_segments_reach_first_commit_after_target(ledger):
    segs = required_segments(ledger, parse_target("2026-11-25T10:04:59Z"))
    assert segs == [seg_name(1, n) for n in range(3, 8)]  # backup start .. delete's segment


def test_suggested_target_sits_between_insert10_and_delete(ledger):
    t = suggested_target(ledger)
    assert parse_target("2026-11-25T10:04:00.100Z") < t < parse_target("2026-11-25T10:05:00Z")
