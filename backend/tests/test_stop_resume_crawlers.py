"""TDD tests for stopping and resuming all crawl sources (/api/admin/sources/stop-all & resume-all)."""

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.models import CrawlRun, CrawlSource


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_stop_all_disables_sources_aborts_running_runs_and_resume_restores_exact_set(client: TestClient):
    headers = _admin_headers(client)

    with SessionLocal() as db:
        crawlable = (
            db.query(CrawlSource)
            .filter(CrawlSource.kind.in_(["scrapy", "playwright"]))
            .order_by(CrawlSource.id)
            .limit(3)
            .all()
        )
        assert len(crawlable) >= 2
        s_on_1, s_on_2 = crawlable[0], crawlable[1]
        orig_states = [(s.id, s.enabled, s.status) for s in crawlable]

        s_on_1.enabled = True
        s_on_1.status = "running"
        s_on_1.integration_status = "ready"
        s_on_2.enabled = True
        s_on_2.status = "ok"
        s_on_2.integration_status = "ready"
        if len(crawlable) >= 3:
            crawlable[2].enabled = False
            crawlable[2].status = "paused"

        in_flight = CrawlRun(source_id=s_on_1.id, status="running")
        db.add(in_flight)
        db.commit()
        run_id = in_flight.id
        enabled_before = {s.id for s in db.query(CrawlSource).filter(CrawlSource.enabled.is_(True)).all() if s.kind in ("scrapy", "playwright")}

    try:
        stop_resp = client.post("/api/admin/sources/stop-all", headers=headers, json={"scope": "all"})
        assert stop_resp.status_code == 200
        sbody = stop_resp.json()
        assert sbody["paused"] is True
        assert sbody["stopped_sources"] >= 2
        assert sbody["aborted_runs"] >= 1
        assert sbody["restorable_count"] >= 2

        # Double-clicking stop-all must NOT lose the saved snapshot of previously enabled sources
        stop_again = client.post("/api/admin/sources/stop-all", headers=headers, json={"scope": "all"})
        assert stop_again.status_code == 200
        assert stop_again.json()["restorable_count"] >= len(enabled_before)

        with SessionLocal() as db:
            still_enabled = [
                s.id
                for s in db.query(CrawlSource).filter(CrawlSource.enabled.is_(True)).all()
                if s.kind in ("scrapy", "playwright")
            ]
            assert still_enabled == []
            refreshed_run = db.get(CrawlRun, run_id)
            assert refreshed_run is not None
            assert refreshed_run.status != "running"
            assert refreshed_run.finished_at is not None

        ov = client.get("/api/admin/overview", headers=headers)
        assert ov.status_code == 200
        assert ov.json()["crawler_control"]["paused"] is True
        assert ov.json()["crawler_control"]["restorable_count"] >= len(enabled_before)

        resume_resp = client.post("/api/admin/sources/resume-all", headers=headers, json={"scope": "all"})
        assert resume_resp.status_code == 200
        rbody = resume_resp.json()
        assert rbody["paused"] is False
        assert rbody["restored_count"] >= 2

        with SessionLocal() as db:
            assert db.get(CrawlSource, s_on_1.id).enabled is True
            assert db.get(CrawlSource, s_on_2.id).enabled is True
            if len(crawlable) >= 3:
                assert db.get(CrawlSource, crawlable[2].id).enabled is False
    finally:
        with SessionLocal() as db:
            r = db.get(CrawlRun, run_id)
            if r:
                db.delete(r)
            for sid, en, st in orig_states:
                src = db.get(CrawlSource, sid)
                if src:
                    src.enabled = en
                    src.status = st
            db.commit()
