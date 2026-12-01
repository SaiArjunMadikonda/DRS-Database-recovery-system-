"""Runs external commands and records exactly what ran and what came back.

Every status shown in the dashboard is derived from these real results.
"""
from __future__ import annotations

import shlex
import subprocess
import threading
from datetime import datetime, timezone

MAX_LOG_LINES = 5000


class CommandError(RuntimeError):
    def __init__(self, cmd: list[str], code: int, output: str):
        self.cmd = cmd
        self.code = code
        self.output = output
        tail = "\n".join(output.strip().splitlines()[-8:])
        super().__init__(f"command failed (exit {code}): {shlex.join(cmd)}\n{tail}")


class Log:
    """Thread-safe, append-only log of commands and their output."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._lock = threading.Lock()

    def write(self, text: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        with self._lock:
            for line in str(text).splitlines() or [""]:
                self._lines.append(f"{stamp}  {line}")
            if len(self._lines) > MAX_LOG_LINES:
                del self._lines[: len(self._lines) - MAX_LOG_LINES]

    def lines(self, since: int = 0) -> list[str]:
        with self._lock:
            return self._lines[since:]

    def __len__(self) -> int:
        with self._lock:
            return len(self._lines)


def run(
    cmd: list[str],
    log: Log | None = None,
    *,
    timeout: float = 300,
    check: bool = True,
    input: str | None = None,
    quiet: bool = False,
) -> str:
    """Run a command, log it, and return stdout. Raises CommandError on failure."""
    if log is not None:
        log.write("$ " + shlex.join(cmd))
    try:
        proc = subprocess.run(
            cmd,
            input=input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        if log is not None:
            log.write(f"! {exc}")
        raise CommandError(cmd, 127, str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        if log is not None:
            log.write(f"! timed out after {timeout}s")
        raise CommandError(cmd, 124, f"timed out after {timeout}s") from exc

    combined = (proc.stdout or "") + (proc.stderr or "")
    if log is not None and combined.strip():
        if quiet and proc.returncode == 0:
            log.write(f"  ({len(proc.stdout.splitlines())} lines of output)")
        else:
            log.write(combined.rstrip())
    if check and proc.returncode != 0:
        raise CommandError(cmd, proc.returncode, combined)
    return proc.stdout or ""
