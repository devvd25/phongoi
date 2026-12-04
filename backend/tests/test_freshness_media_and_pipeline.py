import os

os.environ["DATABASE_URL"] = "sqlite:///./test_phongoi.db"
os.environ["LLM_PROVIDER"] = "none"

from datetime import timedelta  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

from app import seed  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import SessionLocal, utcnow  # noqa: E402
from app.extract import extract_rule  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    CrawlRun,
    CrawlSource,
    Listing,
    ListingMediaBlob,
    ListingPriceHistory,
    ListingSource,
    CrawlRawSnapshot,
    User,
)
from app.pipeline import RawPost, process_raw  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    tok = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_process_raw_enforces_max_post_age_30_days(client):
    assert settings.max_post_age_days == 30
    db = SessionLocal()
    try:
        stale_post = RawPost(
            source_name="Test 30d Gate",
            url="https://example.com/phong-cu-35-ngay",
            text="Cho thuê phòng trọ 20m2 đường Ngô Sĩ Liên, Liên Chiểu, Đà Nẵng. Giá 2tr2, WC riêng, giờ giấc tự do.",
            posted_at=utcnow() - timedelta(days=35),
        )
        res_stale = process_raw(db, stale_post)
        assert res_stale["status"] == "rejected"
        assert res_stale["stage"] == "clean"
        assert "30 ngày" in res_stale["reason"]

        fresh_ts = utcnow() - timedelta(days=9)
        fresh_post = RawPost(
            source_name="Test 30d Gate",
            url="https://example.com/phong-moi-9-ngay",
            text="Cho thuê phòng trọ mới sơn 23m2 tại đường Tô Hiệu, Liên Chiểu, Đà Nẵng. Giá 2tr6/tháng, có máy lạnh, WC riêng, cọc 1 tháng.",
            posted_at=fresh_ts,
        )
        res_fresh = process_raw(db, fresh_post)
        assert res_fresh["status"] == "new"
        created = db.get(Listing, res_fresh["listing_id"])
        assert created is not None
        assert abs((created.posted_at - fresh_ts).total_seconds()) < 5
    finally:
        db.close()


def test_archive_expired_listings_hides_stale_and_expired_crawled_only(client):
    from app.pipeline import archive_expired_listings

    db = SessionLocal()
    try:
        landlord = db.query(User).filter_by(email="chutro@phongoi.vn").first()
        stale_crawled = seed.add_listing(
            db,
            __import__("random").Random(101),
            9001,
            posted=utcnow() - timedelta(days=36),
            status="active",
            owner=None,
            title="Tin crawl quá 30 ngày cần ẩn",
        )
        expired_text_crawled = seed.add_listing(
            db,
            __import__("random").Random(102),
            9002,
            posted=utcnow() - timedelta(days=3),
            status="active",
            owner=None,
            title="Phòng trọ đã cho thuê hết phòng Liên Chiểu",
        )
        fresh_crawled = seed.add_listing(
            db,
            __import__("random").Random(103),
            9003,
            posted=utcnow() - timedelta(days=7),
            status="active",
            owner=None,
            title="Phòng trọ mới đường Âu Cơ còn phòng trống",
        )
        old_landlord = seed.add_listing(
            db,
            __import__("random").Random(104),
            9004,
            posted=utcnow() - timedelta(days=50),
            status="active",
            owner=landlord,
            title="Phòng chính chủ đăng lâu vẫn giữ active",
        )
        db.commit()

        summary = archive_expired_listings(db, max_age_days=30, reindex=False)
        assert summary["archived"] >= 2
        db.refresh(stale_crawled)
        db.refresh(expired_text_crawled)
        db.refresh(fresh_crawled)
        db.refresh(old_landlord)
        assert stale_crawled.status == "hidden"
        assert expired_text_crawled.status == "hidden"
        assert fresh_crawled.status == "active"
        assert old_landlord.status == "active"
    finally:
        db.close()


def test_archive_expired_listings_dead_url_verifier_hides_404_and_410(client):
    from app.pipeline import archive_expired_listings

    db = SessionLocal()
    try:
        target = seed.add_listing(
            db,
            __import__("random").Random(105),
            9005,
            posted=utcnow() - timedelta(days=2),
            status="active",
            owner=None,
            title="Phòng kiểm tra link chết HTTP 410",
            sources=[("phongtro123.com", "https://example.invalid/tin-da-xoa-410")],
        )
        db.commit()

        def fake_checker(url: str) -> tuple[int, str]:
            if "tin-da-xoa-410" in url:
                return 410, "Tin đã hết hạn"
            return 200, "Phòng trọ còn trống"

        summary = archive_expired_listings(db, max_age_days=30, verify_live_urls=True, url_checker=fake_checker, reindex=False)
        assert summary["dead_urls"] >= 1
        db.refresh(target)
        assert target.status == "hidden"
    finally:
        db.close()


def test_extract_rule_handles_out_of_bounds_numbers_gracefully():
    noisy = (
        "Cho thuê phòng trọ sạch đẹp tại đường Ngô Sĩ Liên, Liên Chiểu, Đà Nẵng. "
        "Tổng diện tích khu đất 500m2, đặt cọc 12 tháng hoặc 0 tháng, nước 900k/người, "
        "điện 25000/số, sức chứa 99 người, giá 2tr4/tháng."
    )
    ex = extract_rule(noisy)
    assert ex.price == 2_400_000
    assert ex.area is None
    assert ex.deposit_months is None
    assert ex.water_price is None
    assert ex.electricity_price is None
    assert ex.max_people is None


def test_ingest_counts_filtered_separately_and_reaper_cleans_stale_runs(client):
    from app.worker import reap_stale_running_runs

    db = SessionLocal()
    try:
        src = CrawlSource(name="Nguồn đếm filtered", kind="scrapy", start_url="https://example.com/list", enabled=True, status="ok")
        db.add(src)
        db.commit()
        db.refresh(src)
        run = CrawlRun(source_id=src.id, status="running", started_at=utcnow() - timedelta(minutes=2))
        stale_run = CrawlRun(source_id=src.id, status="running", started_at=utcnow() - timedelta(minutes=25))
        db.add_all([run, stale_run])
        db.commit()
        db.refresh(run)
        db.refresh(stale_run)
        run_id = run.id
        stale_id = stale_run.id
    finally:
        db.close()

    headers = {"x-ingest-token": settings.ingest_token}
    # Rejected because no price (filtered, not scraper error)
    r1 = client.post(
        f"/api/admin/ingest?run_id={run_id}",
        headers=headers,
        json={
            "source_name": "Nguồn đếm filtered",
            "url": "https://example.com/item-no-price",
            "text": "Cho thuê phòng trọ đường Âu Cơ, Liên Chiểu, Đà Nẵng, có máy lạnh, WC riêng, liên hệ xem phòng trực tiếp.",
        },
    )
    assert r1.status_code == 200 and r1.json()["status"] == "rejected"

    db = SessionLocal()
    try:
        r_obj = db.get(CrawlRun, run_id)
        assert r_obj.filtered_count == 1
        assert r_obj.error_count == 0
        reaped = reap_stale_running_runs(db, stale_minutes=15)
        assert reaped >= 1
        db.refresh(r_obj)
        s_obj = db.get(CrawlRun, stale_id)
        assert r_obj.status == "running"
        assert s_obj.status == "error"
    finally:
        db.close()


def test_worker_partial_scrapy_run_keeps_ok_status_when_items_collected():
    from app.worker import finalize_scrapy_run

    db = SessionLocal()
    try:
        src = CrawlSource(name="Nguồn partial ok", kind="scrapy", start_url="https://example.com/p", enabled=True, status="ok")
        db.add(src)
        db.commit()
        db.refresh(src)
        run = CrawlRun(source_id=src.id, status="running", new_count=5, dup_count=2, filtered_count=4, error_count=0)
        db.add(run)
        db.commit()
        db.refresh(run)

        status, msg = finalize_scrapy_run(
            run=run,
            source=src,
            returncode=0,
            output="INFO: 'downloader/exception_count': 1",
        )
        assert status == "partial"
        assert src.status == "ok"
        assert run.finished_at is not None

        empty_run = CrawlRun(source_id=src.id, status="running", new_count=0, dup_count=0, filtered_count=0, error_count=0)
        db.add(empty_run)
        db.commit()
        db.refresh(empty_run)
        status_fail, _ = finalize_scrapy_run(
            run=empty_run,
            source=src,
            returncode=1,
            output="INFO: 'downloader/exception_count': 3",
        )
        assert status_fail == "error"
        assert src.status == "error"
    finally:
        db.close()


def test_es_ids_requests_at_least_5000_results(monkeypatch):
    from app import search
    from app.query_parser import SearchFilters

    captured = {}

    class FakeES:
        def search(self, *, index, query, size, source):
            captured["size"] = size
            return {"hits": {"hits": [{"_id": "1"}]}}

    monkeypatch.setattr(search, "es", lambda: FakeES())
    ids = search._es_ids(SearchFilters(), None)
    assert ids == [1]
    assert captured["size"] >= 5000


def test_media_blob_cache_and_price_history_and_raw_snapshot(client):
    from app.media_store import cache_remote_images, save_raw_snapshot

    fake_jpeg = b"\xff\xd8\xff\xe0" + (b"A" * 2048)
    db = SessionLocal()
    try:
        src = CrawlSource(name="Nguồn ảnh snapshot", kind="scrapy", start_url="https://example.com/snap", enabled=True, status="ok")
        db.add(src)
        db.commit()
        db.refresh(src)

        p1 = RawPost(
            source_name="Nguồn ảnh snapshot",
            url="https://example.com/room-media-history-1",
            text="Cho thuê phòng trọ full nội thất kiệt 88 Phan Tứ, Ngũ Hành Sơn, Đà Nẵng. Diện tích 26m2, giá 3tr2/tháng, điện 3k5, nước 80k, cọc 1 tháng.",
        )
        r1 = process_raw(db, p1)
        assert r1["status"] == "new"
        listing = db.get(Listing, r1["listing_id"])
        hist_1 = db.query(ListingPriceHistory).filter_by(listing_id=listing.id).all()
        assert len(hist_1) == 1 and hist_1[0].price == 3_200_000

        # Duplicate with changed price records price history update
        p2 = RawPost(
            source_name="Nguồn ảnh snapshot 2",
            url="https://example.com/room-media-history-2",
            text="Cho thuê phòng trọ full nội thất kiệt 88 Phan Tứ, Ngũ Hành Sơn, Đà Nẵng. Diện tích 26m2, giá 3tr1/tháng, điện 3k5, nước 80k, cọc 1 tháng.",
        )
        r2 = process_raw(db, p2)
        assert r2["status"] == "duplicate"
        hist_2 = db.query(ListingPriceHistory).filter_by(listing_id=listing.id).order_by(ListingPriceHistory.id).all()
        assert [h.price for h in hist_2] == [3_200_000, 3_100_000]

        def fake_fetch(url: str) -> tuple[bytes, str]:
            return fake_jpeg, "image/jpeg"

        cached_urls = cache_remote_images(
            db,
            listing,
            ["https://scontent.fhan2.fbcdn.net/v/test1.jpg?oe=999", "https://scontent.fhan2.fbcdn.net/v/test2.jpg?oe=999"],
            fetcher=fake_fetch,
        )
        assert len(cached_urls) == 1  # identical bytes deduplicated via sha256!
        assert cached_urls[0].startswith("/api/media/")
        blob_id = int(cached_urls[0].rsplit("/", 1)[-1])
        assert db.get(ListingMediaBlob, blob_id) is not None
        assert listing.images == cached_urls

        snap1 = save_raw_snapshot(db, source_id=src.id, url="https://example.com/snap", payload="<html>room</html>")
        snap2 = save_raw_snapshot(db, source_id=src.id, url="https://example.com/snap", payload="<html>room</html>")
        assert snap1.id == snap2.id
        assert db.query(CrawlRawSnapshot).filter_by(source_id=src.id).count() == 1
    finally:
        db.close()

    resp = client.get(f"/api/media/{blob_id}")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/jpeg")
    assert resp.content == fake_jpeg
    assert client.get("/api/media/99999999").status_code == 404


def test_cache_remote_images_handles_concurrent_sha256_integrity_error(client):
    from sqlalchemy import event
    from app.media_store import cache_remote_images

    concurrent_bytes = b"\xff\xd8\xff\xe0" + (b"RACE" * 600)
    db1 = SessionLocal()
    try:
        r1 = process_raw(
            db1,
            RawPost(
                source_name="RaceSrc",
                url="https://example.com/race-1",
                text="Cho thuê phòng trọ giá 2tr8 gần Bách Khoa Liên Chiểu Đà Nẵng 24m2 sạch sẽ.",
            ),
        )
        r2 = process_raw(
            db1,
            RawPost(
                source_name="RaceSrc",
                url="https://example.com/race-2",
                text="Cho thuê phòng trọ giá 3tr2 gần Kinh Tế Ngũ Hành Sơn Đà Nẵng 28m2 thoáng mát.",
            ),
        )
        assert r1["status"] == "new" and r2["status"] == "new"
        lst1 = db1.get(Listing, r1["listing_id"])
        lst2 = db1.get(Listing, r2["listing_id"])

        raced = {"done": False}

        def inject_concurrent_blob(session, flush_context, instances):
            if raced["done"]:
                return
            for obj in session.new:
                if isinstance(obj, ListingMediaBlob):
                    raced["done"] = True
                    db2 = SessionLocal()
                    try:
                        db2.add(
                            ListingMediaBlob(
                                listing_id=lst1.id,
                                source_url="https://cdn.example.com/concurrent.jpg",
                                sha256=obj.sha256,
                                content_type="image/jpeg",
                                size_bytes=len(concurrent_bytes),
                                data=concurrent_bytes,
                            )
                        )
                        db2.commit()
                    finally:
                        db2.close()
                    break

        event.listen(db1, "before_flush", inject_concurrent_blob)
        try:
            urls = cache_remote_images(
                db1,
                lst2,
                ["https://cdn.example.com/concurrent.jpg"],
                fetcher=lambda _u: (concurrent_bytes, "image/jpeg"),
            )
        finally:
            event.remove(db1, "before_flush", inject_concurrent_blob)

        assert raced["done"] is True
        assert len(urls) == 1
        assert urls[0].startswith("/api/media/")
        # Session remains clean for subsequent ORM queries
        assert db1.query(Listing).filter_by(id=lst2.id).first() is not None
    finally:
        db1.close()


def test_crawl_source_recovers_session_after_db_error_and_skips_running(client, monkeypatch):
    from app import worker

    db = SessionLocal()
    try:
        src_err = CrawlSource(
            name="ErrRecoverSrc",
            kind="manual",
            connector_type="chotot_gateway",
            start_url="https://gateway.chotot.com/v1/public/ad-listing?region_v2=3017&cg=1050",
            enabled=True,
            status="ok",
        )
        src_running = CrawlSource(
            name="AlreadyRunningSrc",
            kind="manual",
            connector_type="chotot_gateway",
            start_url="https://gateway.chotot.com/v1/public/ad-listing?region_v2=3017&cg=1010",
            enabled=True,
            status="running",
            last_run_at=utcnow() - timedelta(hours=3),
        )
        db.add_all([src_err, src_running])
        db.commit()
        db.refresh(src_err)
        db.refresh(src_running)
        err_id = src_err.id
        run_id = src_running.id
    finally:
        db.close()

    def broken_fetch(*args, **kwargs):
        # Simulate poisoned session state before raising (like PendingRollbackError)
        sess = SessionLocal()
        try:
            from sqlalchemy import text
            sess.execute(text("SELECT 1"))
        finally:
            sess.close()
        raise RuntimeError("Simulated mid-transaction failure")

    # Force a real SQL error inside crawl_source by failing inside _ingest_raw_posts after poisoning session
    orig_ingest = worker._ingest_raw_posts

    def poison_and_fail(db_sess, run_obj, src_obj, posts):
        db_sess.add(CrawlSource(name="DupPK"))  # NULL kind constraint failure on flush triggers PendingRollbackError
        db_sess.flush()

    monkeypatch.setattr(worker, "fetch_chotot_gateway", lambda *a, **kw: [RawPost(source_name="x", url="https://example.com/1", text="t")])
    monkeypatch.setattr(worker, "_ingest_raw_posts", poison_and_fail)
    out = worker.crawl_source(err_id)
    assert out["status"] == "error"

    monkeypatch.setattr(worker.crawl_source, "delay", lambda sid: None)
    due_ids = worker.crawl_due_sources()
    assert run_id not in due_ids


def test_cache_new_scrapy_images_joins_listing_sources(client, monkeypatch):
    from app import media_store, worker

    fake_img = b"\xff\xd8\xff\xe0" + (b"SCRAPY" * 400)
    db = SessionLocal()
    try:
        res = process_raw(
            db,
            RawPost(
                source_name="ScrapyCacheSrc",
                url="https://example.com/scrapy-img-1",
                text="Cho thuê phòng trọ giá 2tr9 đường Trần Đại Nghĩa, Ngũ Hành Sơn, Đà Nẵng 25m2 sạch đẹp.",
                images=["https://cdn.example.com/scrapy-room.jpg"],
            ),
        )
        assert res["status"] == "new"
        lst_id = res["listing_id"]
        src = CrawlSource(name="ScrapyCacheSrc", kind="scrapy", start_url="https://example.com", enabled=True, status="ok")
        db.add(src)
        db.commit()
        db.refresh(src)
        run = CrawlRun(source_id=src.id, status="running", started_at=utcnow())
        db.add(run)
        db.commit()
        db.refresh(run)

        monkeypatch.setattr(media_store, "_default_image_fetcher", lambda url, cookies=None: (fake_img, "image/jpeg"))
        # Verify the SQL generated for Postgres does NOT emit SELECT DISTINCT on listings.* (JSON equality error)
        from sqlalchemy.dialects import postgresql
        from sqlalchemy import select
        executed_sql = []
        orig_query = db.query

        class SpyQuery:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                val = getattr(self._inner, name)
                if callable(val):
                    def wrapped(*a, **kw):
                        res = val(*a, **kw)
                        if hasattr(res, "statement"):
                            return SpyQuery(res)
                        if name == "all":
                            executed_sql.append(str(self._inner.statement.compile(dialect=postgresql.dialect())))
                        return res
                    return wrapped
                return val

        monkeypatch.setattr(db, "query", lambda *a, **kw: SpyQuery(orig_query(*a, **kw)))
        worker._cache_new_scrapy_images(db, run, "ScrapyCacheSrc")
        monkeypatch.undo()
        assert executed_sql and "SELECT DISTINCT" not in executed_sql[0].upper()

        lst = db.get(Listing, lst_id)
        assert lst is not None
        assert len(lst.images) == 1
        assert lst.images[0].startswith("/api/media/")
    finally:
        db.close()


def test_cookies_for_storage_reads_multi_account_pool_format(tmp_path):
    import json
    from app.media_store import _cookies_for_storage

    pool_file = tmp_path / "fb-auth.json"
    pool_file.write_text(
        json.dumps(
            {
                "version": 2,
                "accounts": [
                    {
                        "id": "acc_dead",
                        "live_status": "die",
                        "storage_state": {"cookies": [{"name": "c_user", "value": "999"}, {"name": "xs", "value": "dead_xs"}]},
                    },
                    {
                        "id": "acc_live",
                        "live_status": "live",
                        "storage_state": {"cookies": [{"name": "c_user", "value": "1000"}, {"name": "xs", "value": "live_xs"}]},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    cookies = _cookies_for_storage(str(pool_file))
    assert cookies["c_user"] == "1000"
    assert cookies["xs"] == "live_xs"


def test_record_post_result_duplicate_caches_additional_gallery_images(monkeypatch):
    from app import media_store, worker
    from app.pipeline import process_raw

    fake_img_1 = b"\xff\xd8\xff\xe0" + (b"1" * 1600)
    fake_img_2 = b"\xff\xd8\xff\xe0" + (b"2" * 1700)

    db = SessionLocal()
    try:
        res1 = process_raw(
            db,
            RawPost(
                source_name="DupImgSrc",
                url="https://example.com/dup-gallery-1",
                text="Cho thuê phòng trọ 2tr6 đường Ngô Sĩ Liên, Liên Chiểu, Đà Nẵng 24m2 sạch sẽ thoáng mát.",
                images=["https://cdn.example.com/p1.jpg"],
            ),
        )
        assert res1["status"] == "new"
        listing = db.get(Listing, res1["listing_id"])
        assert listing is not None

        monkeypatch.setattr(
            media_store,
            "_default_image_fetcher",
            lambda url, cookies=None: (fake_img_2 if "p2" in url else fake_img_1, "image/jpeg"),
        )
        media_store.cache_remote_images(db, listing, ["https://cdn.example.com/p1.jpg"])
        db.refresh(listing)
        assert len(listing.images) == 1
        first_media_url = listing.images[0]

        src = CrawlSource(name="DupImgSrc", kind="fb_group", start_url="https://www.facebook.com/groups/123", enabled=True, status="ok")
        db.add(src)
        db.commit()
        db.refresh(src)
        run = CrawlRun(source_id=src.id, status="running", started_at=utcnow())
        db.add(run)
        db.commit()
        db.refresh(run)

        worker._record_post_result(
            db,
            run,
            {"status": "duplicate", "listing_id": listing.id},
            raw_images=["https://cdn.example.com/p2.jpg"],
            cache_media=True,
        )
        db.refresh(listing)
        assert first_media_url in listing.images
        assert len(listing.images) == 2
        assert all(img.startswith("/api/media/") for img in listing.images)
    finally:
        db.close()

