import pytest

from lab import config
from lab.docker_ops import GuardError, Lab
from lab.runner import CommandError


def fake_runner(inspect_output: str | None):
    calls = []

    def run(cmd, log=None, **kw):
        calls.append(cmd)
        if cmd[:2] == ["docker", "inspect"]:
            if inspect_output is None:
                raise CommandError(cmd, 1, "No such object")
            return inspect_output
        return ""

    return run, calls


def test_refuses_container_without_restore_label():
    run, calls = fake_runner("running|0|primary")
    with pytest.raises(GuardError, match="not labelled"):
        Lab(runner=run).reset_destination(config.RESTORE_DESTINATIONS["lab-restore"])
    assert not any(c[:2] == ["docker", "rm"] for c in calls)


def test_refuses_destination_not_on_allow_list():
    run, _ = fake_runner(None)
    with pytest.raises(GuardError):
        Lab(runner=run).guard_destination(config.Destination("lab-restore", config.PRIMARY_VOLUME, 55433))
    with pytest.raises(GuardError):
        Lab(runner=run).guard_destination(config.Destination("lab-primary", "x", 1))


def test_resets_labelled_restore_target():
    run, calls = fake_runner("exited|1|restore-target")
    Lab(runner=run).reset_destination(config.RESTORE_DESTINATIONS["lab-restore"])
    assert ["docker", "rm", "-f", "lab-restore"] in calls
    assert ["docker", "volume", "rm", "-f", "recoverylab-restore-data"] in calls


def test_restore_never_mounts_primary_data():
    run, calls = fake_runner(None)
    lab = Lab(runner=run)
    dest = config.RESTORE_DESTINATIONS["lab-restore"]
    lab.run_restore(dest, "20261125-100100F", "2026-11-25 10:04:59.000000+00")
    lab.start_restored(dest, "abc")
    for c in calls:
        assert not any(config.PRIMARY_VOLUME in part for part in c)
    start = next(c for c in calls if c[:3] == ["docker", "run", "-d"])
    assert "archive_mode=off" in start
