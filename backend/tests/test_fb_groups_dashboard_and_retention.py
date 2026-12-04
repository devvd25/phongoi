import json
from datetime import timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect

from app import fb_group_bot, seed
from app.db import SessionLocal, utcnow
from app.main import app
from app.models import (
    CrawlRun,
    CrawlSource,
    Listing,
    ListingMediaBlob,
    ListingPriceHistory,
    ListingSource,
    User,
)
from app.pipeline import RawPost


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _write_pool(path: Path, accounts: list[dict]) -> None:
    path.write_text(json.dumps({"version": 2, "accounts": accounts}, ensure_ascii=False), encoding="utf-8")


def test_alembic_upgrades_include_fb_account_groups_and_crawled_posts(tmp_path):
    database = tmp_path / "fb_groups_schema.db"
    cfg = Config(ROOT / "alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database.as_posix()}")

    command.upgrade(cfg, "head")

    tables = set(inspect(create_engine(f"sqlite:///{database.as_posix()}")).get_table_names())
    assert {"fb_account_groups", "fb_crawled_posts"} <= tables


def test_purge_expired_listings_keeps_30d_and_owners_deletes_over_31d(monkeypatch):
    from app import search
    from app.models import FbCrawledPost
    from app.pipeline import purge_expired_listings

    deleted_es_ids: list[int] = []
    monkeypatch.setattr(search, "delete_listing_from_index", lambda lid: deleted_es_ids.append(int(lid)), raising=False)

    db = SessionLocal()
    created_ids: list[int] = []
    crawled_post_ids: list[int] = []
    try:
        landlord = db.query(User).filter(User.role == "landlord").first()
        now = utcnow()

        # 1. Crawled fresh 20 days -> must remain
        fresh = Listing(
            title="Phòng trọ mới 20 ngày Liên Chiểu",
            description="Phòng đẹp sạch sẽ gần Bách Khoa Đà Nẵng 2tr5.",
            price=2_500_000,
            district="Liên Chiểu",
            posted_at=now - timedelta(days=20),
            created_at=now - timedelta(days=20),
            status="active",
        )
        # 2. Crawled 30.5 days -> archived/hidden, NOT purged yet (<= 31d)
        day30 = Listing(
            title="Phòng trọ 30.5 ngày Hải Châu",
            description="Phòng Hải Châu giá 3tr.",
            price=3_000_000,
            district="Hải Châu",
            posted_at=now - timedelta(days=30, hours=12),
            created_at=now - timedelta(days=30, hours=12),
            status="hidden",
        )
        # 3. Crawled 33 days -> MUST be hard-deleted (> 31d)
        stale33 = Listing(
            title="Phòng trọ cũ 33 ngày cần tự xóa",
            description="Tin cũ quá 31 ngày phải xóa vĩnh viễn.",
            price=2_200_000,
            district="Thanh Khê",
            posted_at=now - timedelta(days=33),
            created_at=now - timedelta(days=33),
            status="hidden",
        )
        # 4. Landlord-owned 45 days -> NEVER auto-purged
        owner45 = Listing(
            title="Phòng chính chủ 45 ngày",
            description="Chính chủ tự đăng vẫn giữ.",
            price=2_800_000,
            district="Sơn Trà",
            owner_id=landlord.id if landlord else 1,
            posted_at=now - timedelta(days=45),
            created_at=now - timedelta(days=45),
            status="active",
        )
        db.add_all([fresh, day30, stale33, owner45])
        db.commit()
        for item in (fresh, day30, stale33, owner45):
            db.refresh(item)
            created_ids.append(item.id)

        db.add(ListingSource(listing_id=stale33.id, source_name="Test33", url="https://example.com/33", raw_text="old"))
        db.add(ListingPriceHistory(listing_id=stale33.id, price=2_200_000, source_name="Test33"))
        db.add(
            ListingMediaBlob(
                listing_id=stale33.id,
                source_url="https://example.com/33.jpg",
                sha256="sha_purge_test_33_" + str(stale33.id),
                content_type="image/jpeg",
                size_bytes=10,
                data=b"0123456789",
            )
        )
        old_fp = FbCrawledPost(
            fb_post_id=f"fb_post_old_{stale33.id}",
            content_hash=f"ch_old_{stale33.id}",
            text_snippet="tin cũ quá 31 ngày",
            group_id="999111",
            account_c_user="100032784473305",
            listing_id=stale33.id,
            dedup_result="new",
            posted_at=now - timedelta(days=33),
            first_seen_at=now - timedelta(days=33),
            last_seen_at=now - timedelta(days=33),
        )
        db.add(old_fp)
        db.commit()
        db.refresh(old_fp)
        crawled_post_ids.append(old_fp.id)

        result = purge_expired_listings(db, delete_after_days=31, reindex=True)
        assert result["deleted_listings"] >= 1
        assert stale33.id in deleted_es_ids

        assert db.get(Listing, fresh.id) is not None
        assert db.get(Listing, day30.id) is not None
        assert db.get(Listing, stale33.id) is None
        assert db.get(Listing, owner45.id) is not None
        assert db.get(FbCrawledPost, old_fp.id) is None
    finally:
        for cid in crawled_post_ids:
            row = db.get(FbCrawledPost, cid)
            if row:
                db.delete(row)
        for lid in created_ids:
            row = db.get(Listing, lid)
            if row:
                db.delete(row)
        db.commit()
        db.close()


def test_fb_dedup_three_tier_by_post_id_and_normalized_content_hash(monkeypatch):
    from app import media_store, worker
    from app.models import FbAccountGroup, FbCrawledPost

    monkeypatch.setattr(media_store, "_default_image_fetcher", lambda url, cookies=None: (b"", "text/plain"))

    db = SessionLocal()
    src1_id = src2_id = None
    listing_id = None
    try:
        src1 = CrawlSource(
            name="Group FB Test Dedup 01",
            kind="playwright",
            connector_type="fb_group",
            integration_status="ready",
            start_url="https://www.facebook.com/groups/777000111",
            enabled=True,
            status="ok",
            approved_at=utcnow(),
            config={"terms_checked": True},
        )
        src2 = CrawlSource(
            name="Group FB Test Dedup 02",
            kind="playwright",
            connector_type="fb_group",
            integration_status="ready",
            start_url="https://www.facebook.com/groups/777000222",
            enabled=True,
            status="ok",
            approved_at=utcnow(),
            config={"terms_checked": True},
        )
        db.add_all([src1, src2])
        db.commit()
        db.refresh(src1)
        db.refresh(src2)
        src1_id, src2_id = src1.id, src2.id

        post_text = (
            "Cho thuê phòng trọ full nội thất đường Nguyễn Lương Bằng, Liên Chiểu, Đà Nẵng. "
            "Giá 2tr8/tháng, diện tích 26m2, máy lạnh, máy giặt riêng, giờ tự do, liên hệ 0905123456."
        )
        post_1 = RawPost(
            source_name=src1.name,
            url="https://www.facebook.com/groups/777000111/posts/900100200/",
            text=post_text,
            posted_at=utcnow() - timedelta(hours=2),
        )

        # Pass 1: New post recorded into fb_account_groups & fb_crawled_posts
        run1 = CrawlRun(source_id=src1.id, status="running", started_at=utcnow())
        db.add(run1)
        db.commit()
        db.refresh(run1)
        worker._ingest_raw_posts(db, run1, src1, [post_1], account_c_user="100032784473305")
        db.commit()
        assert run1.new_count == 1
        assert run1.dup_count == 0

        grp1 = db.query(FbAccountGroup).filter_by(account_c_user="100032784473305", group_id="777000111").first()
        assert grp1 is not None
        assert grp1.posts_crawled_total == 1
        assert grp1.posts_new_total == 1
        assert grp1.last_post_id == "fb_post_900100200"

        fp_row = db.query(FbCrawledPost).filter_by(fb_post_id="fb_post_900100200").first()
        assert fp_row is not None
        assert fp_row.dedup_result == "new"
        listing_id = fp_row.listing_id

        # Pass 2: Same fb_post_id encountered again (even with minor wording tweak) -> blocked at Tier 1 (dup_post_id)
        post_same_id = RawPost(
            source_name=src1.name,
            url="https://www.facebook.com/groups/777000111/posts/900100200/?ref=share",
            text=post_text + " Cập nhật còn phòng!",
            posted_at=utcnow() - timedelta(hours=1),
        )
        run2 = CrawlRun(source_id=src1.id, status="running", started_at=utcnow())
        db.add(run2)
        db.commit()
        db.refresh(run2)
        worker._ingest_raw_posts(db, run2, src1, [post_same_id], account_c_user="100032784473305")
        db.commit()
        db.refresh(grp1)
        db.refresh(fp_row)
        assert run2.new_count == 0
        assert run2.dup_count == 1
        assert grp1.posts_crawled_total == 2
        assert grp1.posts_dup_id_total == 1
        assert fp_row.hit_count >= 2

        # Pass 3: Different group & different post_id, identical normalized content -> caught at Tier 2 (dup_content_hash)
        post_cross_group = RawPost(
            source_name=src2.name,
            url="https://www.facebook.com/groups/777000222/posts/900999888/",
            text="  CHO THUÊ phòng trọ full nội thất đường Nguyễn Lương Bằng, Liên Chiểu, Đà Nẵng. Giá 2tr8/tháng, diện tích 26m2, máy lạnh, máy giặt riêng, giờ tự do, liên hệ 0905123456! ",
            posted_at=utcnow() - timedelta(minutes=30),
        )
        run3 = CrawlRun(source_id=src2.id, status="running", started_at=utcnow())
        db.add(run3)
        db.commit()
        db.refresh(run3)
        worker._ingest_raw_posts(db, run3, src2, [post_cross_group], account_c_user="100011261568957")
        db.commit()
        grp2 = db.query(FbAccountGroup).filter_by(account_c_user="100011261568957", group_id="777000222").first()
        assert run3.new_count == 0
        assert run3.dup_count == 1
        assert grp2 is not None
        assert grp2.posts_dup_content_total == 1
        assert db.query(Listing).filter(Listing.id == listing_id).first() is not None
    finally:
        db.query(FbCrawledPost).filter(FbCrawledPost.group_id.in_(["777000111", "777000222"])).delete(synchronize_session=False)
        db.query(FbAccountGroup).filter(FbAccountGroup.group_id.in_(["777000111", "777000222"])).delete(synchronize_session=False)
        if listing_id:
            lst = db.get(Listing, listing_id)
            if lst:
                db.delete(lst)
        for sid in (src1_id, src2_id):
            if sid:
                db.query(CrawlRun).filter_by(source_id=sid).delete()
                src = db.get(CrawlSource, sid)
                if src:
                    db.delete(src)
        db.commit()
        db.close()


def test_sync_account_joined_groups_discovers_rental_sources_and_routes_joined_cookie(tmp_path, monkeypatch):
    from app.models import FbAccountGroup

    auth_file = tmp_path / "fb-auth.json"
    _write_pool(
        auth_file,
        [
            {
                "id": "acc_111",
                "label": "Nick Số 1",
                "c_user": "111",
                "live_status": "live",
                "enabled": True,
                "usage_count": 5,
                "storage_state": {"cookies": [{"name": "c_user", "value": "111", "domain": ".facebook.com", "path": "/"}]},
            },
            {
                "id": "acc_222",
                "label": "Nick Số 2",
                "c_user": "222",
                "live_status": "live",
                "enabled": True,
                "usage_count": 0,
                "storage_state": {"cookies": [{"name": "c_user", "value": "222", "domain": ".facebook.com", "path": "/"}]},
            },
        ],
    )
    monkeypatch.setattr(fb_group_bot.settings, "fb_storage_state_path", str(auth_file))

    discovered_payload = [
        {
            "group_id": "3806179476123128",
            "group_name": "PHÒNG TRỌ VÀ CĂN HỘ CHO THUÊ ĐÀ NẴNG",
            "group_url": "https://www.facebook.com/groups/3806179476123128/",
            "group_privacy": "public",
        },
        {
            "group_id": "888555444333",
            "group_name": "Hội Tìm Phòng Trọ Sinh Viên Liên Chiểu Đà Nẵng",
            "group_url": "https://www.facebook.com/groups/888555444333/",
            "group_privacy": "private",
        },
        {
            "group_id": "999000888777",
            "group_name": "Chợ Đồ Cũ Toàn Quốc",
            "group_url": "https://www.facebook.com/groups/999000888777/",
            "group_privacy": "public",
        },
    ]
    monkeypatch.setattr(fb_group_bot, "_fetch_joined_groups_with_playwright", lambda acc: discovered_payload)

    db = SessionLocal()
    try:
        res = fb_group_bot.sync_account_joined_groups(db, "acc_111", auto_add_rental_sources=True)
        assert res["synced_count"] == 3
        assert res["auto_added_sources"] == 1

        # Existing preset 3806179476123128 was linked, not duplicated
        preset_map = db.query(FbAccountGroup).filter_by(account_c_user="111", group_id="3806179476123128").first()
        assert preset_map is not None
        assert preset_map.origin_type == "system_preset"
        assert preset_map.source_id is not None

        # Discovered rental group auto-promoted into CrawlSource!
        rental_map = db.query(FbAccountGroup).filter_by(account_c_user="111", group_id="888555444333").first()
        assert rental_map is not None
        assert rental_map.origin_type == "account_discovered"
        assert rental_map.is_rental_relevant is True
        assert rental_map.source_id is not None
        new_src = db.get(CrawlSource, rental_map.source_id)
        assert new_src is not None
        assert new_src.enabled is True
        assert "888555444333" in new_src.start_url

        # Non-rental group saved in FbAccountGroup for inspection, NOT auto-added as CrawlSource
        other_map = db.query(FbAccountGroup).filter_by(account_c_user="111", group_id="999000888777").first()
        assert other_map is not None
        assert other_map.is_rental_relevant is False
        assert other_map.source_id is None

        # Even though acc_222 has lower usage_count (0 vs 5), routing for group 888555444333 MUST pick acc_111 because only acc_111 is joined!
        chosen = fb_group_bot.select_next_fb_account(group_url="https://www.facebook.com/groups/888555444333/", db=db)
        assert chosen is not None
        assert chosen["c_user"] == "111"
    finally:
        discovered_src_ids = [
            r.source_id
            for r in db.query(FbAccountGroup).filter(FbAccountGroup.account_c_user == "111", FbAccountGroup.origin_type == "account_discovered").all()
            if r.source_id
        ]
        db.query(FbAccountGroup).filter_by(account_c_user="111").delete(synchronize_session=False)
        for sid in discovered_src_ids:
            s = db.get(CrawlSource, sid)
            if s:
                db.delete(s)
        db.commit()
        db.close()


def test_fb_groups_dashboard_promote_cleanup_and_dedup_logs_endpoints(client: TestClient, tmp_path, monkeypatch):
    from app.models import FbAccountGroup, FbCrawledPost

    auth_file = tmp_path / "fb-auth.json"
    _write_pool(
        auth_file,
        [
            {
                "id": "acc_555",
                "label": "Nick Demo Dashboard",
                "c_user": "555",
                "live_status": "live",
                "enabled": True,
                "usage_count": 3,
                "storage_state": {"cookies": [{"name": "c_user", "value": "555"}]},
            }
        ],
    )
    monkeypatch.setattr(fb_group_bot.settings, "fb_storage_state_path", str(auth_file))

    headers = _admin_headers(client)
    assert client.get("/api/admin/fb-groups/dashboard").status_code == 401

    db = SessionLocal()
    try:
        db.add(
            FbAccountGroup(
                account_c_user="555",
                group_id="654321987",
                group_name="Cộng đồng Sinh Viên Bách Khoa Đà Nẵng",
                group_url="https://www.facebook.com/groups/654321987/",
                group_privacy="public",
                is_rental_relevant=False,
                origin_type="account_discovered",
                membership_status="joined",
                posts_crawled_total=12,
                posts_new_total=4,
                posts_dup_id_total=5,
                posts_dup_content_total=2,
                posts_filtered_total=1,
                last_post_id="fb_post_77777",
                last_new_post_at=utcnow(),
                last_crawled_at=utcnow(),
            )
        )
        db.add(
            FbCrawledPost(
                fb_post_id="fb_post_77777",
                content_hash="abc123def456",
                text_snippet="Cho thuê phòng gần Bách Khoa Đà Nẵng 2tr5...",
                group_id="654321987",
                account_c_user="555",
                dedup_result="dup_content_hash",
                hit_count=3,
            )
        )
        db.commit()
    finally:
        db.close()

    try:
        dash = client.get("/api/admin/fb-groups/dashboard", headers=headers)
        assert dash.status_code == 200
        body = dash.json()
        assert body["summary"]["total_accounts"] == 1
        assert body["summary"]["live_accounts"] == 1
        assert body["summary"]["total_crawled_posts"] >= 12
        assert body["summary"]["dedup_by_id"] >= 5
        assert body["summary"]["dedup_by_content"] >= 2

        acc_view = next(a for a in body["accounts"] if a["c_user"] == "555")
        assert acc_view["joined_group_count"] == 1
        assert acc_view["groups"][0]["group_id"] == "654321987"
        assert acc_view["groups"][0]["posts_new_total"] == 4

        # Promote account-discovered group into CrawlSource
        prom = client.post(
            "/api/admin/fb-groups/promote-source",
            headers=headers,
            json={"account_c_user": "555", "group_id": "654321987", "enabled": True},
        )
        assert prom.status_code == 200
        prom_data = prom.json()
        assert prom_data["source_id"] > 0
        assert prom_data["enabled"] is True

        logs = client.get("/api/admin/fb-groups/dedup-logs?account_c_user=555&limit=20", headers=headers)
        assert logs.status_code == 200
        items = logs.json()["items"]
        assert any(i["fb_post_id"] == "fb_post_77777" and i["dedup_result"] == "dup_content_hash" for i in items)

        cleanup = client.post("/api/admin/fb-groups/cleanup-31d", headers=headers)
        assert cleanup.status_code == 200
        assert "deleted_listings" in cleanup.json()
    finally:
        db = SessionLocal()
        try:
            row = db.query(FbAccountGroup).filter_by(account_c_user="555", group_id="654321987").first()
            sid = row.source_id if row else None
            db.query(FbCrawledPost).filter_by(group_id="654321987").delete(synchronize_session=False)
            db.query(FbAccountGroup).filter_by(account_c_user="555").delete(synchronize_session=False)
            if sid:
                src = db.get(CrawlSource, sid)
                if src:
                    db.delete(src)
            db.commit()
        finally:
            db.close()


def test_crawl_due_sources_paces_fb_groups_gently_and_keeps_websites_fast(monkeypatch):
    from app import worker

    seed.run()
    db = SessionLocal()
    created_ids: list[int] = []
    try:
        # Pause all existing sources temporarily during isolated scheduler test
        existing = db.query(CrawlSource).all()
        prev_enabled = {s.id: s.enabled for s in existing}
        for s in existing:
            s.enabled = False

        # Add 7 due FB sources and 2 due Website sources
        for i in range(7):
            s = CrawlSource(
                name=f"FB Gentle Test {i}",
                kind="playwright",
                connector_type="fb_group",
                integration_status="ready",
                start_url=f"https://www.facebook.com/groups/88800000{i}/",
                frequency_minutes=120,
                max_pages=3,
                enabled=True,
                status="ok",
                last_run_at=utcnow() - timedelta(hours=3 + (6 - i)),
                approved_at=utcnow(),
                config={"terms_checked": True},
            )
            db.add(s)
            db.flush()
            created_ids.append(s.id)

        for i in range(2):
            w = CrawlSource(
                name=f"Web Unthrottled Test {i}",
                kind="scrapy",
                connector_type="rest_api",
                integration_status="ready",
                start_url=f"https://helprentdanang.com/test-{i}",
                frequency_minutes=30,
                max_pages=2,
                enabled=True,
                status="ok",
                last_run_at=utcnow() - timedelta(hours=2),
                approved_at=utcnow(),
                config={"terms_checked": True},
            )
            db.add(w)
            db.flush()
            created_ids.append(w.id)
        db.commit()

        dispatched_delay: list[int] = []
        dispatched_apply: list[tuple[int, int]] = []
        monkeypatch.setattr(worker.crawl_source, "delay", lambda sid: dispatched_delay.append(sid))
        monkeypatch.setattr(
            worker.crawl_source,
            "apply_async",
            lambda args=None, countdown=0, **kw: dispatched_apply.append((int(args[0]), int(countdown or 0))),
        )

        due = worker.crawl_due_sources()
        # Only <= 4 FB groups dispatched per Beat tick + both Website sources
        fb_dispatched = [sid for sid in due if sid in created_ids[:7]]
        web_dispatched = [sid for sid in due if sid in created_ids[7:]]
        assert len(web_dispatched) == 2
        assert 1 <= len(fb_dispatched) <= worker.MAX_FB_SOURCES_PER_BEAT
        assert worker.MAX_FB_SOURCES_PER_BEAT <= 4
        # Dispatched FB tasks must be staggered with strictly increasing countdowns (>= 45s apart)
        fb_countdowns = sorted(cd for sid, cd in dispatched_apply if sid in fb_dispatched)
        assert len(fb_countdowns) == len(fb_dispatched)
        for idx in range(1, len(fb_countdowns)):
            assert fb_countdowns[idx] - fb_countdowns[idx - 1] >= 45
    finally:
        for s in db.query(CrawlSource).filter(CrawlSource.id.in_(list(prev_enabled.keys()))).all():
            s.enabled = prev_enabled[s.id]
        db.query(CrawlSource).filter(CrawlSource.id.in_(created_ids)).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_gentle_fb_post_limits_and_hourly_31d_purge_schedule(monkeypatch):
    from app import media_store, worker
    from app.models import FbCrawledPost

    monkeypatch.setattr(media_store, "_default_image_fetcher", lambda url, cookies=None: (b"", "text/plain"))
    # Beat purges >31d listings at least once per hour
    purge_sched = None
    for k, entry in worker.celery_app.conf.beat_schedule.items():
        if entry.get("task") == "app.worker.archive_expired_listings":
            purge_sched = float(entry["schedule"])
            break
    assert purge_sched is not None and purge_sched <= 3600.0

    # Incremental FB crawl (already tracking known_post_ids) caps max_posts <= 30 (gentle on cookie)
    db = SessionLocal()
    src_id = None
    seen_max_posts: list[int] = []
    try:
        src = CrawlSource(
            name="FB Gentle Limit Test",
            kind="playwright",
            connector_type="fb_group",
            integration_status="ready",
            start_url="https://www.facebook.com/groups/444555666/",
            frequency_minutes=120,
            max_pages=12,
            enabled=True,
            status="ok",
            approved_at=utcnow(),
            config={"terms_checked": True},
        )
        db.add(src)
        db.commit()
        db.refresh(src)
        src_id = src.id

        db.add(
            FbCrawledPost(
                fb_post_id="fb_post_existing_1",
                content_hash="hash_existing_1",
                text_snippet="existing",
                group_id="444555666",
                account_c_user="100011261568957",
                dedup_result="new",
            )
        )
        db.commit()

        def fake_fetch_meta(url, name, max_posts=60, **kwargs):
            seen_max_posts.append(max_posts)
            return [], {"group_id": "444555666", "account_c_user": "100011261568957"}

        monkeypatch.setattr(worker, "fetch_fb_group_posts_with_meta", fake_fetch_meta)
        worker.crawl_source(src.id)
        assert seen_max_posts and seen_max_posts[0] <= 30
    finally:
        db.query(FbCrawledPost).filter_by(group_id="444555666").delete(synchronize_session=False)
        if src_id:
            db.query(CrawlRun).filter_by(source_id=src_id).delete(synchronize_session=False)
            db.query(CrawlSource).filter_by(id=src_id).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_save_fb_cookie_preserves_proxy_and_replaces_dead_account(tmp_path, monkeypatch):
    auth_file = tmp_path / "fb-auth.json"
    _write_pool(
        auth_file,
        [
            {
                "id": "acc_10001",
                "label": "Nick Die 01",
                "c_user": "10001",
                "proxy_url": "http://u1:p1@1.2.3.4:8000",
                "proxy_display": "http://u1:***@1.2.3.4:8000",
                "live_status": "checkpoint",
                "enabled": True,
                "usage_count": 12,
                "storage_state": {"cookies": [{"name": "c_user", "value": "10001"}]},
            }
        ],
    )
    monkeypatch.setattr(fb_group_bot.settings, "fb_storage_state_path", str(auth_file))

    # 1. Re-uploading same account's cookie with blank proxy_url preserves existing proxy_url
    res1 = fb_group_bot.save_fb_cookie("c_user=10001; xs=freshxs111;", check_live=False)
    pool1 = fb_group_bot._load_accounts_pool()
    assert len(pool1) == 1
    assert pool1[0]["proxy_url"] == "http://u1:p1@1.2.3.4:8000"
    assert res1["accounts"][0]["proxy_display"] == "http://u1:***@1.2.3.4:8000"

    # 2. Replacing dead account with a brand new c_user carries proxy over & removes dead account
    res2 = fb_group_bot.save_fb_cookie(
        "c_user=20002; xs=newxs222;",
        label="Nick Mới 02",
        proxy_url="",
        check_live=False,
        replace_account_id="acc_10001",
    )
    pool2 = fb_group_bot._load_accounts_pool()
    assert len(pool2) == 1
    assert pool2[0]["id"] == "acc_20002"
    assert pool2[0]["proxy_url"] == "http://u1:p1@1.2.3.4:8000"
    assert res2["total_accounts"] == 1


def test_clear_proxy_and_proxy_only_update(tmp_path, monkeypatch):
    auth_file = tmp_path / "fb-auth.json"
    _write_pool(
        auth_file,
        [
            {
                "id": "acc_100032784473305",
                "label": "Khoa Sky",
                "c_user": "100032784473305",
                "cookie_count": 2,
                "proxy_url": "http://u1:p1@dead.proxy:46091",
                "proxy_display": "http://u1:***@dead.proxy:46091",
                "live_status": "error",
                "live_message": "Lỗi kết nối / Proxy: timed out",
                "enabled": True,
                "usage_count": 1,
                "storage_state": {"cookies": [{"name": "c_user", "value": "100032784473305"}, {"name": "xs", "value": "abc"}]},
            }
        ],
    )
    monkeypatch.setattr(fb_group_bot.settings, "fb_storage_state_path", str(auth_file))

    # 1. Proxy-only update clears dead proxy without requiring re-uploading cookies
    res_clear = fb_group_bot.update_fb_account_proxy("acc_100032784473305", clear_proxy=True, check_live=False)
    assert res_clear["accounts"][0]["proxy_display"] == "IP trực tiếp (Không dùng Proxy)"
    assert fb_group_bot._load_accounts_pool()[0]["proxy_url"] == ""
    assert len(fb_group_bot._load_accounts_pool()[0]["storage_state"]["cookies"]) == 2

    # 2. Setting a new proxy + saving new cookie with clear_proxy=True removes proxy cleanly
    fb_group_bot.update_fb_account_proxy("acc_100032784473305", proxy_url="http://u2:p2@5.6.7.8:9000", check_live=False)
    assert fb_group_bot._load_accounts_pool()[0]["proxy_url"] == "http://u2:p2@5.6.7.8:9000"

    res_save_clear = fb_group_bot.save_fb_cookie(
        "c_user=100032784473305; xs=fresh;",
        clear_proxy=True,
        check_live=False,
        replace_account_id="acc_100032784473305",
    )
    assert res_save_clear["accounts"][0]["proxy_display"] == "IP trực tiếp (Không dùng Proxy)"
    assert fb_group_bot._load_accounts_pool()[0]["proxy_url"] == ""


