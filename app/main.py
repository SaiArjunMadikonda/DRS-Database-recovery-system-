"""FastAPI layer between the dashboard and the recovery controller."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from lab import config
from lab.docker_ops import Lab
from lab.drill import DRILL_STEPS, live_precheck, run_drill
from lab.jobs import JobManager
from lab.model import load_ledger, parse_ts, required_segments
from lab.scenario import SCENARIO_STEPS, build_incident, hide_segment, restore_hidden_segments

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Database Recovery Time Machine")
jobs = JobManager()


@app.middleware("http")
async def no_stale_assets(request, call_next):
    """Always revalidate the dashboard files so UI updates show up without a hard refresh."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class TargetRequest(BaseModel):
    target: str
    destination: str = config.DEFAULT_DESTINATION
    allow_wal_gap: bool = False


def _lab_or_503() -> Lab:
    lab = Lab()
    ok, detail = lab.docker_available()
    if not ok:
        raise HTTPException(503, f"Docker is not available: {detail}")
    return lab


def _busy_guard() -> None:
    if jobs.active():
        raise HTTPException(409, "Another lab job is running. Wait for it to finish.")


@app.get("/api/overview")
def overview() -> dict:
    lab = Lab()
    docker_ok, docker_detail = lab.docker_available()
    out: dict = {"docker": {"ok": docker_ok, "detail": docker_detail}, "database": config.DB_NAME,
                 "primary": None, "restore": None, "backups": [], "quarantined": [],
                 "ledger": load_ledger(config.LEDGER_PATH),
                 "active_job": jobs.active().id if jobs.active() else None,
                 "objectives": {"rto_s": config.RTO_OBJECTIVE_S, "rpo_s": config.RPO_OBJECTIVE_S}}
    if docker_ok:
        p = lab.state(config.PRIMARY)
        r = lab.state(config.DEFAULT_DESTINATION)
        out["primary"] = vars(p)
        out["restore"] = vars(r)
        if p.status == "running" and lab.is_ready(config.PRIMARY):
            try:
                out["backups"] = lab.backup_info()
                out["quarantined"] = lab.quarantined_segments()
                out["primary_count"] = int(lab.scalar(config.PRIMARY, "select count(*) from orders"))
            except Exception as exc:  # e.g. stanza/table not created yet
                out["primary_note"] = str(exc).splitlines()[0]
    return out


@app.get("/api/timeline")
def timeline() -> dict:
    ledger = load_ledger(config.LEDGER_PATH)
    if not ledger:
        raise HTTPException(404, "No scenario recorded yet.")
    lab = Lab()
    archived: set[str] = set()
    if lab.docker_available()[0] and lab.state(config.PRIMARY).status == "running":
        archived = set(lab.archived_segments())
    segs = required_segments(ledger, parse_ts(ledger["suggested_target"]))
    return {"ledger": ledger, "archived": sorted(archived),
            "suggested_required_segments": segs}


@app.post("/api/scenario")
def create_scenario() -> dict:
    _busy_guard()
    lab = _lab_or_503()
    if lab.state(config.PRIMARY).status != "running":
        raise HTTPException(409, "lab-primary is not running. Start it with: docker compose up -d --build")
    job = jobs.start("scenario", SCENARIO_STEPS,
                     lambda j: {"ledger": build_incident(Lab(j.log), j.step)})
    return {"job_id": job.id}


@app.post("/api/precheck")
def precheck(req: TargetRequest) -> dict:
    lab = _lab_or_503()
    return live_precheck(lab, req.target, req.destination).to_dict()


@app.post("/api/drills")
def start_drill(req: TargetRequest) -> dict:
    _busy_guard()
    _lab_or_503()
    job = jobs.start("drill", DRILL_STEPS,
                     lambda j: run_drill(j, req.target, req.destination, req.allow_wal_gap))
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str, since: int = 0) -> dict:
    job = jobs.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown job")
    return job.to_dict(since)


@app.get("/api/reports")
def list_reports() -> list[dict]:
    if not config.REPORTS_DIR.exists():
        return []
    items = []
    for p in sorted(config.REPORTS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        r = json.loads(p.read_text(encoding="utf-8"))
        items.append({k: r.get(k) for k in ("drill_id", "started", "target", "result",
                                            "recovered_count", "elapsed_s", "forced_past_wal_check")})
    return items


@app.get("/api/reports/{drill_id}")
def get_report(drill_id: str) -> dict:
    if not drill_id.isalnum():
        raise HTTPException(400, "bad id")
    p = config.REPORTS_DIR / f"{drill_id}.json"
    if not p.exists():
        raise HTTPException(404, "No such report")
    return json.loads(p.read_text(encoding="utf-8"))


class FaultRequest(BaseModel):
    segment: str | None = None


@app.post("/api/faults/missing-wal")
def fault_missing_wal(req: FaultRequest) -> dict:
    """Hide one WAL segment the suggested recovery needs (moved, not deleted)."""
    _busy_guard()
    lab = _lab_or_503()
    ledger = load_ledger(config.LEDGER_PATH)
    if not ledger:
        raise HTTPException(409, "Run the scenario first.")
    segment = req.segment
    if not segment:
        # The segment holding the last commit before the suggested target.
        before = [e for e in ledger["events"]
                  if parse_ts(e["end"]) < parse_ts(ledger["suggested_target"]) and e["key"] != "seed"]
        segment = before[-1]["wal_segment"]
    path = hide_segment(lab, segment)
    return {"hidden": segment, "from": path, "quarantine": config.QUARANTINE_PATH}


@app.post("/api/faults/restore-wal")
def fault_restore_wal() -> dict:
    _busy_guard()
    return {"restored": restore_hidden_segments(_lab_or_503())}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
