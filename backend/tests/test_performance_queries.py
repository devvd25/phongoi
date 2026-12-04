"""Kiểm thử hồi quy ngăn lỗi N+1 SQL và nghẽn hàng đợi Celery trên kết nối DB WAN."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_phongoi.db")
os.environ.setdefault("LLM_PROVIDER", "none")

from contextlib import contextmanager  # noqa: E402
from datetime import timedelta  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import event  # noqa: E402

from app import seed, worker  # noqa: E402
from app.db import SessionLocal, engine, utcnow  # noqa: E402
from app.main import app  # noqa: E402
from app.models import CrawlRun, CrawlSource, Listing, ListingSource, Report  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


@contextmanager
def _count_queries():
    counter = {"count": 0}

    def _before_exec(conn, cursor, statement, parameters, context, executemany):
        sql = statement.strip().upper()
        if sql.startswith(("SELECT", "INSERT", "UPDATE", "DELETE", "WITH")):
            counter["count"] += 1

    event.listen(engine, "before_cursor_execute", _before_exec)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _before_exec)


def test_admin_overview_and_sources_avoid_n_plus_one_queries(client: TestClient):
    adm = _login_headers(client, "admin@phongoi.vn", "Admin@2026")
    with SessionLocal() as db:
        src_count = db.query(CrawlSource).count()
        assert src_count >= 50

    with _count_queries() as q_ov:
        resp_ov = client.get("/api/admin/overview", headers=adm)
    assert resp_ov.status_code == 200
    assert len(resp_ov.json()["sources"]) == src_count
    assert q_ov["count"] <= 16, f"/api/admin/overview ran too many queries: {q_ov['count']}"

    with _count_queries() as q_src:
        resp_src = client.get("/api/admin/sources", headers=adm)
    assert resp_src.status_code == 200
    assert len(resp_src.json()) == src_count
    assert q_src["count"] <= 8, f"/api/admin/sources ran too many queries: {q_src['count']}"


def test_admin_moderation_and_reports_batch_queries(client: TestClient):
    adm = _login_headers(client, "admin@phongoi.vn", "Admin@2026")
    created_listing_ids: list[int] = []
    created_report_ids: list[int] = []
    try:
        with SessionLocal() as db:
            for idx in range(12):
                lst = Listing(
                    title=f"Phòng kiểm thử N+1 #{idx}",
                    price=2_500_000,
                    area=20.0,
                    district="Liên Chiểu",
                    room_type="phong_tro",
                    status="active",
                    risk_level="high",
                    risk_score=75,
                    risk_reasons=["test_n1"],
                    posted_at=utcnow(),
                )
                db.add(lst)
                db.flush()
                created_listing_ids.append(lst.id)
                db.add(ListingSource(listing_id=lst.id, source_name="TestWeb", url=f"https://example.com/{idx}"))
                rep = Report(
                    listing_id=lst.id,
                    reason="fake_photo",
                    reporter_label="tester",
                    description="check batch",
                    status="new",
                    created_at=utcnow(),
                )
                db.add(rep)
                db.flush()
                created_report_ids.append(rep.id)
            db.commit()

        with _count_queries() as q_mod:
            resp_mod = client.get("/api/admin/moderation", headers=adm)
        assert resp_mod.status_code == 200
        assert len(resp_mod.json()["items"]) >= 12
        assert q_mod["count"] <= 16, f"/api/admin/moderation ran too many queries: {q_mod['count']}"

        with _count_queries() as q_rep:
            resp_rep = client.get("/api/admin/reports", headers=adm)
        assert resp_rep.status_code == 200
        assert len(resp_rep.json()["items"]) >= 12
        assert q_rep["count"] <= 8, f"/api/admin/reports ran too many queries: {q_rep['count']}"
    finally:
        with SessionLocal() as db:
            if created_report_ids:
                db.query(Report).filter(Report.id.in_(created_report_ids)).delete(synchronize_session=False)
            if created_listing_ids:
                db.query(ListingSource).filter(ListingSource.listing_id.in_(created_listing_ids)).delete(synchronize_session=False)
                db.query(Listing).filter(Listing.id.in_(created_listing_ids)).delete(synchronize_session=False)
            db.commit()


def test_admin_database_uses_batched_table_counts(client: TestClient):
    adm = _login_headers(client, "admin@phongoi.vn", "Admin@2026")
    with _count_queries() as q_db:
        resp = client.get("/api/admin/database", headers=adm)
    assert resp.status_code == 200
    assert q_db["count"] <= 16, f"/api/admin/database ran too many queries: {q_db['count']}"


def test_crawl_due_sources_caps_and_dedupes_queued_sources(monkeypatch):
    queued_web: list[int] = []
    queued_fb: list[tuple[int, int]] = []
    acquired: set[int] = set()
    created_ids: list[int] = []

    def _fake_acquire(source_id: int, ttl_s: int) -> bool:
        if source_id in acquired:
            return False
        acquired.add(source_id)
        return True

    with SessionLocal() as db:
        for i in range(8):
            s = CrawlSource(
                name=f"Perf Web Cap {i}",
                kind="scrapy",
                connector_type="rest_api",
                integration_status="ready",
                start_url=f"https://helprentdanang.com/perf-{i}",
                frequency_minutes=30,
                max_pages=1,
                enabled=True,
                status="ok",
                last_run_at=None,
                approved_at=utcnow(),
                config={"terms_checked": True},
            )
            db.add(s)
            db.flush()
            created_ids.append(s.id)
        db.commit()

    monkeypatch.setattr(worker, "_acquire_source_queue_slot", _fake_acquire)
    monkeypatch.setattr(worker.crawl_source, "delay", lambda sid: queued_web.append(sid))
    monkeypatch.setattr(worker.crawl_source, "apply_async", lambda args, countdown=0: queued_fb.append((args[0], countdown)))

    old_max = worker.MAX_WEB_SOURCES_PER_BEAT
    worker.MAX_WEB_SOURCES_PER_BEAT = 5
    try:
        first_batch = worker.crawl_due_sources()
        assert len(queued_web) == 5
        assert len(first_batch) == len(queued_web) + len(queued_fb)
        # Nhịp thứ 2 không được đẩy trùng nguồn đã giữ slot trong Redis
        queued_web.clear()
        second_batch = worker.crawl_due_sources()
        assert set(queued_web).isdisjoint(set(first_batch))
        assert len(queued_web) >= 3
        assert len(second_batch) == len(queued_web) + len(queued_fb)
    finally:
        worker.MAX_WEB_SOURCES_PER_BEAT = old_max
        with SessionLocal() as db:
            if created_ids:
                db.query(CrawlSource).filter(CrawlSource.id.in_(created_ids)).delete(synchronize_session=False)
                db.commit()


def test_landlord_stats_and_student_compare_avoid_loop_queries(client: TestClient):
    ll = _login_headers(client, "chutro@phongoi.vn", "Chutro@2026")
    with _count_queries() as q_dash:
        r_dash = client.get("/api/landlord/dashboard", headers=ll)
    assert r_dash.status_code == 200
    assert q_dash["count"] <= 10, f"/api/landlord/dashboard ran too many queries: {q_dash['count']}"

    with _count_queries() as q_stats:
        r_stats = client.get("/api/landlord/stats?days=30", headers=ll)
    assert r_stats.status_code == 200
    assert len(r_stats.json()["daily"]) == 30
    assert q_stats["count"] <= 8, f"/api/landlord/stats?days=30 ran too many queries: {q_stats['count']}"

    stu = _login_headers(client, "sinhvien@phongoi.vn", "Sinhvien@2026")
    with SessionLocal() as db:
        lids = [str(r[0]) for r in db.query(Listing.id).filter(Listing.status == "active").limit(4).all()]
    with _count_queries() as q_cmp:
        r_cmp = client.get(f"/api/me/compare?ids={','.join(lids)}", headers=stu)
    assert r_cmp.status_code == 200
    assert len(r_cmp.json()["columns"]) == len(lids)
    assert q_cmp["count"] <= 8, f"/api/me/compare ran too many queries: {q_cmp['count']}"


def test_search_wide_result_avoids_massive_in_clause(client: TestClient):
    max_params = {"n": 0}

    def _inspect_params(conn, cursor, statement, parameters, context, executemany):
        if "listing_sources" in statement.lower() and isinstance(parameters, (dict, list, tuple)):
            max_params["n"] = max(max_params["n"], len(parameters))

    event.listen(engine, "before_cursor_execute", _inspect_params)
    try:
        resp = client.post("/api/search", json={"filters": {}})
    finally:
        event.remove(engine, "before_cursor_execute", _inspect_params)

    assert resp.status_code == 200
    assert resp.json()["total"] > 300
    assert max_params["n"] <= 300, f"listing_sources IN clause too large: {max_params['n']} params"


def test_home_relaxes_strict_needs_profile_instead_of_returning_empty_featured(client: TestClient):
    from app.models import NeedsProfile, User

    stu_headers = _login_headers(client, "sinhvien@phongoi.vn", "Sinhvien@2026")
    with SessionLocal() as db:
        stu = db.query(User).filter(User.email == "sinhvien@phongoi.vn").one()
        np = db.get(NeedsProfile, stu.id)
        prev = (
            (np.budget_max, np.max_distance_km, list(np.amenities or []), list(np.room_types or []))
            if np
            else None
        )
        if np is None:
            np = NeedsProfile(user_id=stu.id)
            db.add(np)
        np.school_id = 5
        np.budget_max = 500_000
        np.max_distance_km = 0.05
        np.amenities = ["gac_lung", "may_lanh", "may_giat", "ban_cong", "van_tay", "gio_tu_do"]
        db.commit()

    try:
        resp = client.get("/api/home", headers=stu_headers)
        assert resp.status_code == 200
        assert len(resp.json()["featured"]) >= 1
    finally:
        with SessionLocal() as db:
            stu = db.query(User).filter(User.email == "sinhvien@phongoi.vn").one()
            np = db.get(NeedsProfile, stu.id)
            if prev is None and np is not None:
                db.delete(np)
            elif prev is not None and np is not None:
                np.budget_max, np.max_distance_km, np.amenities, np.room_types = prev
            db.commit()


def test_es_search_with_many_hits_avoids_massive_in_clause(client: TestClient, monkeypatch):
    from app import search as search_mod

    with SessionLocal() as db:
        real_ids = [r[0] for r in db.query(Listing.id).filter(Listing.status == "active").limit(50).all()]
    fake_es_ids = real_ids + list(range(900_000, 900_450))
    monkeypatch.setattr(search_mod, "_es_ids", lambda f, school: fake_es_ids)

    max_params = {"n": 0}

    def _inspect_params(conn, cursor, statement, parameters, context, executemany):
        if "from listings" in statement.lower() and isinstance(parameters, (dict, list, tuple)):
            max_params["n"] = max(max_params["n"], len(parameters))

    event.listen(engine, "before_cursor_execute", _inspect_params)
    try:
        resp = client.post("/api/search", json={"filters": {}})
    finally:
        event.remove(engine, "before_cursor_execute", _inspect_params)

    assert resp.status_code == 200
    body = resp.json()
    assert body["engine"] == "elasticsearch"
    assert body["total"] > 0
    assert max_params["n"] <= 300, f"listings IN clause too large with ES hits: {max_params['n']} params"


def test_es_search_medium_hits_uses_integer_literal_in_instead_of_bind_params(client: TestClient, monkeypatch):
    """TiDB PG Preview bị chậm 5-6s khi truyền hàng trăm bind params vào IN ($1..$N)."""
    from app import search as search_mod

    with SessionLocal() as db:
        real_ids = [r[0] for r in db.query(Listing.id).filter(Listing.status == "active").limit(45).all()]
    assert len(real_ids) >= 10
    monkeypatch.setattr(search_mod, "_es_ids", lambda f, school: real_ids)

    in_bind_counts: list[int] = []

    def _inspect_in_params(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        if ("from listings" in sql or "from listing_sources" in sql) and " in (" in sql:
            n_params = len(parameters) if isinstance(parameters, (dict, list, tuple)) else 0
            in_bind_counts.append(n_params)

    event.listen(engine, "before_cursor_execute", _inspect_in_params)
    try:
        resp = client.post("/api/search", json={"filters": {}})
    finally:
        event.remove(engine, "before_cursor_execute", _inspect_in_params)

    assert resp.status_code == 200
    body = resp.json()
    assert body["engine"] == "elasticsearch"
    assert body["total"] > 0
    assert in_bind_counts and max(in_bind_counts) == 0, f"Expected 0 bind params on IN (...), got {in_bind_counts}"

