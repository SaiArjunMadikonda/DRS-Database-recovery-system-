"""Fixed names for the lab resources. The controller only ever touches these."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LAB_DATA_DIR", ROOT / "data"))
LEDGER_PATH = DATA_DIR / "ledger.json"
REPORTS_DIR = DATA_DIR / "reports"

IMAGE = "recoverylab-pg:16"
STANZA = "demo"
DB_NAME = "orders_demo"
PGDATA = "/var/lib/postgresql/data"
REPO_PATH = "/var/lib/pgbackrest"
QUARANTINE_PATH = f"{REPO_PATH}/lab-quarantine"
ROLE_LABEL = "recoverylab.role"

PRIMARY = "lab-primary"
PRIMARY_VOLUME = "recoverylab-primary-data"
PRIMARY_HOST_PORT = 55432
REPO_VOLUME = "recoverylab-pgbackrest-repo"


@dataclass(frozen=True)
class Destination:
    """A designated, disposable restore instance."""

    name: str
    volume: str
    host_port: int


# Allow-list of restore destinations. Anything not listed here is refused.
RESTORE_DESTINATIONS: dict[str, Destination] = {
    "lab-restore": Destination("lab-restore", "recoverylab-restore-data", 55433),
}
DEFAULT_DESTINATION = "lab-restore"

# Drill objectives (seconds). These are lab targets, not production promises.
RTO_OBJECTIVE_S = int(os.environ.get("LAB_RTO_OBJECTIVE_S", "900"))
RPO_OBJECTIVE_S = int(os.environ.get("LAB_RPO_OBJECTIVE_S", "300"))

# Seconds between scenario events, so a target can sit cleanly between them.
EVENT_GAP_S = float(os.environ.get("LAB_EVENT_GAP_S", "2.5"))
RECOVERY_TIMEOUT_S = int(os.environ.get("LAB_RECOVERY_TIMEOUT_S", "180"))
