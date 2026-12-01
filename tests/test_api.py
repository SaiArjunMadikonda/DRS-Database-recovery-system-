from fastapi.testclient import TestClient

import app.main as main


def test_overview_without_docker(monkeypatch, tmp_path):
    monkeypatch.setattr(main.Lab, "docker_available", lambda self: (False, "docker not found"))
    monkeypatch.setattr(main.config, "LEDGER_PATH", tmp_path / "ledger.json")
    c = TestClient(main.app)
    r = c.get("/api/overview")
    assert r.status_code == 200
    assert r.json()["docker"] == {"ok": False, "detail": "docker not found"}
    assert c.post("/api/precheck", json={"target": "2026-11-25T10:04:59Z"}).status_code == 503
    assert c.get("/").status_code == 200


def test_report_id_is_validated():
    c = TestClient(main.app)
    assert c.get("/api/reports/..%2Fsecret").status_code in (400, 404)
