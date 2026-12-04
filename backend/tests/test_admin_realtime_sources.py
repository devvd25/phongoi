import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_phongoi.db")
os.environ.setdefault("LLM_PROVIDER", "none")

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

from app import seed, worker  # noqa: E402
from app.db import SessionLocal, utcnow  # noqa: E402
from app.main import app  # noqa: E402
from app.models import CrawlRun, CrawlSource, FbAccountGroup, Listing, ListingSource  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_overview_resolves_real_fb_group_names_and_live_db_counts(client: TestClient):
    headers = _admin_headers(client)
    created_listing_ids: list[int] = []
    fb_src_id = None
    web_src_id = None
    ag_id = None
    run_id = None

    with SessionLocal() as db:
        fb_src = CrawlSource(
            name="AI Bot · FB Phòng Trọ Đà Nẵng #99 (xomtro3t_test)",
            kind="playwright",
            spider="generic",
            start_url="https://www.facebook.com/groups/xomtro3t_test/",
            connector_type="html_playwright",
            integration_status="ready",
            enabled=False,
            status="paused",
        )
        web_src = CrawlSource(
            name="Chợ Tốt Realtime Test Đà Nẵng",
            kind="manual",
            start_url="https://www.nhatot.com/thue-phong-tro-da-nang",
            connector_type="chotot_gateway",
            integration_status="ready",
            enabled=False,
            status="ok",  # even if DB had stale 'ok' while disabled, status must report 'paused'
        )
        db.add_all([fb_src, web_src])
        db.flush()
        fb_src_id, web_src_id = fb_src.id, web_src.id

        ag = FbAccountGroup(
            account_c_user="1000999888777",
            group_id="xomtro3t_test",
            group_name="Thuê Phòng Trọ, Nhà, Căn Hộ Đà Nẵng - Xóm Trọ 3T",
            group_url="https://www.facebook.com/groups/xomtro3t_test/",
            is_rental_relevant=True,
            origin_type="cookie_sync",
            source_id=fb_src.id,
            membership_status="joined",
            posts_crawled_total=64,
            posts_new_total=15,
            last_crawled_at=utcnow(),
        )
        db.add(ag)
        db.flush()
        ag_id = ag.id

        for idx in range(3):
            lst = Listing(
                title=f"Phòng thực tế Chợ Tốt #{idx}",
                price=2_600_000,
                area=22.0,
                district="Hải Châu",
                room_type="phong_tro",
                status="active",
                risk_level="low",
                risk_score=10,
                posted_at=utcnow(),
            )
            db.add(lst)
            db.flush()
            created_listing_ids.append(lst.id)
            db.add(ListingSource(listing_id=lst.id, source_name=web_src.name, url=f"https://www.nhatot.com/{idx}.htm"))

        fb_lst = Listing(
            title="Phòng thực tế Xóm Trọ 3T",
            price=2_300_000,
            area=20.0,
            district="Liên Chiểu",
            room_type="phong_tro",
            status="active",
            risk_level="low",
            risk_score=12,
            posted_at=utcnow(),
        )
        db.add(fb_lst)
        db.flush()
        created_listing_ids.append(fb_lst.id)
        db.add(ListingSource(listing_id=fb_lst.id, source_name=fb_src.name, url="https://www.facebook.com/groups/xomtro3t_test/posts/12345/"))

        crun = CrawlRun(
            source_id=web_src.id,
            started_at=utcnow(),
            finished_at=utcnow(),
            status="success",
            new_count=7,
            dup_count=2,
            filtered_count=1,
            error_count=0,
        )
        db.add(crun)
        db.commit()
        run_id = crun.id

    try:
        resp = client.get("/api/admin/overview", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        by_id = {s["id"]: s for s in body["sources"]}

        fb_out = by_id[fb_src_id]
        # Phải trả về tên Group thật từ FbAccountGroup thay vì chuỗi mẫu #99
        assert fb_out["name"] == "Thuê Phòng Trọ, Nhà, Căn Hộ Đà Nẵng - Xóm Trọ 3T"
        assert fb_out["group_id"] == "xomtro3t_test"
        assert fb_out["active_listings"] == 1
        assert fb_out["total_new"] >= 15
        assert fb_out["posts_crawled"] == 64
        assert fb_out["is_collector"] is True

        web_out = by_id[web_src_id]
        assert web_out["status"] == "paused"
        assert web_out["active_listings"] == 3
        assert web_out["new_24h"] == 7
        assert web_out["is_collector"] is True

        # Các kênh thủ công nội bộ (first_party / partner_feed) phải đánh dấu is_collector = False
        manual_internal = [s for s in body["sources"] if s["connector_type"] in ("first_party", "partner_feed") and s["kind"] == "manual"]
        assert all(s["is_collector"] is False for s in manual_internal)
    finally:
        with SessionLocal() as db:
            if run_id:
                db.query(CrawlRun).filter(CrawlRun.id == run_id).delete()
            if ag_id:
                db.query(FbAccountGroup).filter(FbAccountGroup.id == ag_id).delete()
            if created_listing_ids:
                db.query(ListingSource).filter(ListingSource.listing_id.in_(created_listing_ids)).delete(synchronize_session=False)
                db.query(Listing).filter(Listing.id.in_(created_listing_ids)).delete(synchronize_session=False)
            for sid in (fb_src_id, web_src_id):
                if sid:
                    db.query(CrawlSource).filter(CrawlSource.id == sid).delete()
            db.commit()


def test_worker_crawl_due_sources_ignores_manual_internal_channels(monkeypatch):
    dispatched: list[int] = []
    manual_id = None
    api_id = None

    with SessionLocal() as db:
        m_src = CrawlSource(
            name="Test Manual Internal CSV",
            kind="manual",
            connector_type="first_party",
            integration_status="ready",
            enabled=True,
            status="ok",
            last_run_at=None,
        )
        a_src = CrawlSource(
            name="Test Realtime REST API",
            kind="manual",
            start_url="https://helprentdanang.com/test-realtime",
            connector_type="rest_api",
            integration_status="ready",
            enabled=True,
            status="ok",
            last_run_at=None,
        )
        db.add_all([m_src, a_src])
        db.commit()
        manual_id, api_id = m_src.id, a_src.id

    try:
        monkeypatch.setattr(worker, "is_crawler_paused", lambda: False)
        monkeypatch.setattr(worker, "_acquire_source_queue_slot", lambda sid, ttl: True)
        monkeypatch.setattr(worker.crawl_source, "delay", lambda sid: dispatched.append(sid))
        monkeypatch.setattr(worker.crawl_source, "apply_async", lambda args, countdown=0: dispatched.append(args[0]))

        worker.crawl_due_sources()
        assert manual_id not in dispatched, "Manual first_party channel must never be scheduled as a website crawler!"
        assert api_id in dispatched
    finally:
        with SessionLocal() as db:
            for sid in (manual_id, api_id):
                if sid:
                    db.query(CrawlSource).filter(CrawlSource.id == sid).delete()
            db.commit()


def test_admin_pipeline_computes_realtime_field_coverage_and_engine_telemetry_instead_of_seeded_constants(client: TestClient):
    headers = _admin_headers(client)
    resp = client.get("/api/admin/pipeline", headers=headers)
    assert resp.status_code == 200
    body = resp.json()

    # Phải trả về tổng số phòng thực tế đã kiểm định thay vì hằng số 500 mẫu tĩnh
    assert body.get("evaluated_listings", 0) > 0
    fields = {item["field"]: item for item in body["field_accuracy"]}
    assert "Số điện thoại / Zalo" in fields
    assert "count" in fields["Số điện thoại / Zalo"]
    assert fields["Giá thuê"]["count"] == body["evaluated_listings"]

    # Không còn 3 dòng mẫu cứng 'v1 · Zero-shot', 'v2 · Few-shot', 'v3 · Few-shot + schema'
    version_names = [v["name"] for v in body["prompt_versions"]]
    assert "v1 · Zero-shot" not in version_names
    assert any("Rule-Base" in name or "ML CPU" in name for name in version_names)

