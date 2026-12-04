"""Đảm bảo số liệu giữa các trang Admin (Tổng quan, Pipeline, Kiểm duyệt) dùng chung một nguồn và khớp nhau."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_phongoi.db")
os.environ.setdefault("LLM_PROVIDER", "none")

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

from app import seed  # noqa: E402
from app.db import SessionLocal, utcnow  # noqa: E402
from app.llm import llm_available  # noqa: E402
from app.main import app  # noqa: E402
from app.models import CrawlRun, CrawlSource, PipelineRun  # noqa: E402
from app.search import es  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


@pytest.fixture(scope="module")
def admin_headers(client):
    resp = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


@pytest.fixture()
def fresh_run():
    """Một lượt chạy trong 24 giờ qua với đủ 4 loại kết quả để KPI chắc chắn > 0."""
    with SessionLocal() as db:
        src = db.query(CrawlSource).order_by(CrawlSource.id.asc()).first()
        run = CrawlRun(
            source_id=src.id,
            started_at=utcnow(),
            finished_at=utcnow(),
            status="partial",
            new_count=3,
            dup_count=5,
            filtered_count=2,
            error_count=1,
        )
        db.add(run)
        db.commit()
        run_id, src_id, src_name = run.id, src.id, src.name
    yield {"id": run_id, "source_id": src_id, "source_name": src_name}
    with SessionLocal() as db:
        db.query(CrawlRun).filter(CrawlRun.id == run_id).delete()
        db.commit()


def test_overview_kpis_partition_collected_into_new_dup_filtered(client, admin_headers, fresh_run):
    data = client.get("/api/admin/overview", headers=admin_headers).json()
    k = data["kpis"]
    assert k["collected_24h"] > 0
    assert k["valid_24h"] + k["merged_24h"] + k["filtered_24h"] == k["collected_24h"]
    assert abs(k["valid_rate"] + k["merged_rate"] + k["filtered_rate"] - 100) <= 0.3


def test_overview_funnel_is_monotonic_and_reflects_real_services(client, admin_headers, fresh_run):
    data = client.get("/api/admin/overview", headers=admin_headers).json()
    services = data["services"]
    assert services["elasticsearch"] == bool(es())
    assert services["llm"] == llm_available()

    pipe = data["pipeline"]
    assert pipe["scope"] == "24h"
    counts = [s["count"] for s in pipe["stages"]]
    assert counts == sorted(counts, reverse=True), f"Phễu phải giảm dần: {counts}"
    assert counts[0] == data["kpis"]["collected_24h"]

    stages = {s["key"]: s for s in pipe["stages"]}
    assert stages["dedupe"]["count"] == data["kpis"]["valid_24h"]
    assert stages["dedupe"]["merged"] == data["kpis"]["merged_24h"]
    assert stages["clean"]["count"] == data["kpis"]["collected_24h"] - data["kpis"]["filtered_24h"]
    if not services["elasticsearch"]:
        assert "elasticsearch" not in stages["index"]["tool"].lower()
    if not services["llm"]:
        assert "llm" not in stages["extract"]["tool"].lower()
        assert "llm" not in stages["extract"]["label"].lower()


def test_pipeline_page_uses_same_24h_window_as_overview(client, admin_headers, fresh_run):
    ov = client.get("/api/admin/overview", headers=admin_headers).json()
    pipe = client.get("/api/admin/pipeline", headers=admin_headers).json()
    win = pipe["window"]
    for key in ("collected", "new", "dup", "filtered", "errors", "runs"):
        assert win[key] == ov["window"][key], key
    assert win["by_group"]["website"]["collected"] + win["by_group"]["fb_group"]["collected"] == win["collected"]
    assert [s["count"] for s in pipe["funnel"]["stages"]] == [s["count"] for s in ov["pipeline"]["stages"]]


def test_pipeline_recent_runs_link_back_to_sources(client, admin_headers, fresh_run):
    pipe = client.get("/api/admin/pipeline", headers=admin_headers).json()
    runs = pipe["recent_runs"]
    assert runs, "Cần có danh sách lượt chạy gần nhất"
    match = next(r for r in runs if r["id"] == fresh_run["id"])
    assert match["source_id"] == fresh_run["source_id"]
    assert match["source_name"] == fresh_run["source_name"]
    assert match["source_group"] in ("website", "fb_group")
    assert (match["new"], match["dup"], match["filtered"], match["errors"]) == (3, 5, 2, 1)
    assert match["collected"] == 11


def test_overview_moderation_counts_match_moderation_page(client, admin_headers):
    ov = client.get("/api/admin/overview", headers=admin_headers).json()
    mod = client.get("/api/admin/moderation", headers=admin_headers).json()
    rep = client.get("/api/admin/reports", headers=admin_headers).json()
    assert ov["moderation"]["ai_flagged"] == mod["counts"]["ai"]
    assert ov["moderation"]["queue"] == mod["counts"]["queue"]
    assert ov["moderation"]["pending"] == mod["counts"]["pending"]
    assert ov["moderation"]["reports_new"] == rep["kpis"]["new"]


def test_single_run_flow_uses_same_funnel_semantics():
    from app.routes_admin import pipeline_out

    run = PipelineRun(started_at=utcnow(), duration_s=30, collected=10, cleaned=8, extracted=8, deduped=3, scored=3, indexed=3, status="success")
    out = pipeline_out(run)
    counts = [s["count"] for s in out["stages"]]
    assert counts == sorted(counts, reverse=True), counts
    stages = {s["key"]: s for s in out["stages"]}
    assert stages["dedupe"]["count"] == 3
    assert stages["dedupe"]["merged"] == 5
    assert out["scope"] == "run"
