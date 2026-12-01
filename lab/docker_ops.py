"""Thin wrapper over the docker CLI for the lab resources.

All PostgreSQL and pgBackRest work happens inside containers via
`docker exec` / `docker run`, so the host needs only Docker and Python.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Callable

from . import config
from .runner import CommandError, Log, run

Runner = Callable[..., str]


class GuardError(RuntimeError):
    """Raised when an operation would touch something outside the lab."""


@dataclass
class ContainerState:
    exists: bool
    status: str = "missing"  # running / exited / created / missing
    role: str = ""
    exit_code: int | None = None


class Lab:
    def __init__(self, log: Log | None = None, runner: Runner = run):
        self.log = log
        self._run = runner

    # ---------- generic ----------
    def docker(self, *args: str, **kw) -> str:
        return self._run(["docker", *args], self.log, **kw)

    def docker_available(self) -> tuple[bool, str]:
        try:
            out = self._run(["docker", "version", "--format", "{{.Server.Version}}"], None, timeout=15)
            return True, out.strip()
        except CommandError as exc:
            return False, exc.output.strip().splitlines()[-1] if exc.output.strip() else str(exc)

    def state(self, name: str) -> ContainerState:
        fmt = '{{.State.Status}}|{{.State.ExitCode}}|{{index .Config.Labels "%s"}}' % config.ROLE_LABEL
        try:
            out = self._run(["docker", "inspect", "-f", fmt, name], None, timeout=15).strip()
        except CommandError:
            return ContainerState(exists=False)
        status, code, role = (out.split("|") + ["", "", ""])[:3]
        return ContainerState(True, status, role if role != "<no value>" else "", int(code or 0))

    # ---------- postgres ----------
    def psql(self, container: str, sql: str, *, quiet: bool = False, timeout: float = 60) -> list[list[str]]:
        out = self.docker(
            "exec", "-u", "postgres", container,
            "psql", "-X", "-q", "-A", "-t", "-F", "|", "-v", "ON_ERROR_STOP=1",
            "-d", config.DB_NAME, "-c", sql,
            quiet=quiet, timeout=timeout,
        )
        return [line.split("|") for line in out.splitlines() if line != ""]

    def psql_script(self, container: str, script: str) -> None:
        self.docker(
            "exec", "-i", "-u", "postgres", container,
            "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", config.DB_NAME, "-f", "-",
            input=script,
        )

    def scalar(self, container: str, sql: str) -> str:
        rows = self.psql(container, sql)
        return rows[0][0] if rows else ""

    def server_time(self, container: str = config.PRIMARY) -> str:
        """Current time from the database server's clock, as ISO-8601 UTC."""
        return self.scalar(
            container,
            "select to_char(clock_timestamp() at time zone 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"')",
        )

    def is_ready(self, container: str) -> bool:
        try:
            self._run(["docker", "exec", "-u", "postgres", container, "pg_isready", "-q"], None, timeout=15)
            return True
        except CommandError:
            return False

    def wait_ready(self, container: str, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.is_ready(container):
                return
            time.sleep(1)
        raise RuntimeError(f"{container} did not accept connections within {timeout}s")

    # ---------- pgbackrest ----------
    def pgbackrest(self, *args: str, timeout: float = 600) -> str:
        return self.docker(
            "exec", "-u", "postgres", config.PRIMARY,
            "pgbackrest", f"--stanza={config.STANZA}", *args, timeout=timeout,
        )

    def backup_info(self) -> list[dict]:
        out = self._run(
            ["docker", "exec", "-u", "postgres", config.PRIMARY,
             "pgbackrest", f"--stanza={config.STANZA}", "--output=json", "info"],
            None, timeout=60,
        )
        data = json.loads(out or "[]")
        return data[0].get("backup", []) if data else []

    def archived_segments(self) -> dict[str, str]:
        """WAL segment name -> file path, for every segment in the archive."""
        out = self._run(
            ["docker", "exec", "-u", "postgres", config.PRIMARY,
             "find", f"{config.REPO_PATH}/archive/{config.STANZA}", "-type", "f", "-name", "0*"],
            None, timeout=60, check=False,
        )
        segs: dict[str, str] = {}
        for path in out.splitlines():
            base = path.rsplit("/", 1)[-1]
            name = base.split("-", 1)[0]
            if len(name) == 24:  # skip .history / .backup files
                segs[name] = path
        return segs

    def quarantined_segments(self) -> list[str]:
        out = self._run(
            ["docker", "exec", "-u", "postgres", config.PRIMARY,
             "find", config.QUARANTINE_PATH, "-type", "f"],
            None, timeout=30, check=False,
        )
        return [p for p in out.splitlines() if p.strip()]

    # ---------- restore destination ----------
    def guard_destination(self, dest: config.Destination) -> None:
        """Refuse anything that is not a designated, disposable restore target."""
        if dest.name not in config.RESTORE_DESTINATIONS or config.RESTORE_DESTINATIONS[dest.name] != dest:
            raise GuardError(f"{dest.name!r} is not a designated restore destination")
        if dest.name == config.PRIMARY or dest.volume in (config.PRIMARY_VOLUME, config.REPO_VOLUME):
            raise GuardError("restore destination overlaps the original database")
        st = self.state(dest.name)
        if st.exists and st.role != "restore-target":
            raise GuardError(
                f"a container named {dest.name!r} exists but is not labelled "
                f"{config.ROLE_LABEL}=restore-target; refusing to touch it"
            )

    def reset_destination(self, dest: config.Destination) -> None:
        self.guard_destination(dest)
        if self.state(dest.name).exists:
            self.docker("rm", "-f", dest.name)
        job = self.state(f"{dest.name}-job")  # leftover from an interrupted restore
        if job.exists and job.role == "restore-job":
            self.docker("rm", "-f", f"{dest.name}-job")
        self.docker("volume", "rm", "-f", dest.volume)
        self.docker("volume", "create", "--label", f"{config.ROLE_LABEL}=restore-target", dest.volume)

    def run_restore(self, dest: config.Destination, backup_label: str, target_iso: str) -> None:
        self.guard_destination(dest)
        self.docker(
            "run", "--rm",
            "--name", f"{dest.name}-job",
            "--label", f"{config.ROLE_LABEL}=restore-job",
            "-u", "postgres",
            "-v", f"{config.REPO_VOLUME}:{config.REPO_PATH}",
            "-v", f"{dest.volume}:{config.PGDATA}",
            "--entrypoint", "/usr/local/bin/lab-restore.sh",
            config.IMAGE,
            f"--stanza={config.STANZA}",
            f"--set={backup_label}",
            "--type=time",
            f"--target={target_iso}",
            "--target-action=promote",
            "--target-timeline=current",
            "restore",
            timeout=900,
        )

    def start_restored(self, dest: config.Destination, drill_id: str) -> None:
        self.guard_destination(dest)
        self.docker(
            "run", "-d",
            "--name", dest.name,
            "--label", f"{config.ROLE_LABEL}=restore-target",
            "--label", f"recoverylab.drill={drill_id}",
            "-v", f"{config.REPO_VOLUME}:{config.REPO_PATH}",
            "-v", f"{dest.volume}:{config.PGDATA}",
            "-p", f"127.0.0.1:{dest.host_port}:5432",
            config.IMAGE,
            # archive_mode=off: the restored copy must never push WAL into the
            # original database's archive.
            "postgres", "-c", "archive_mode=off", "-c", "shared_buffers=32MB",
        )

    def logs(self, container: str) -> str:
        """Container stdout+stderr (PostgreSQL logs to stderr)."""
        import subprocess

        try:
            proc = subprocess.run(["docker", "logs", container], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"(could not read logs: {exc})"
        return (proc.stdout or "") + (proc.stderr or "")
