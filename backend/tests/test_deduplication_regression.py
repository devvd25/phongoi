"""Regression tests for URL-first deduplication, prefix-shift Jaccard bug, and existing DB cluster cleanup."""

from app.db import SessionLocal
from app.models import Listing, ListingSource
from app.pipeline import RawPost, process_raw


def test_process_raw_deduplicates_identical_url_and_title_shifted_description():
    url = "https://www.nhatot.com/thue-phong-tro-da-nang/135765280.htm"
    # Craft a ~430-char body where prepending a 70-char title previously shifted the [:450] window
    # and caused Jaccard < 0.75 when street=None and area=None!
    body = (
        "Căn hộ 2 phòng ngủ thoáng mát khu Hòa Minh, quận Liên Chiểu, thành phố Đà Nẵng. "
        "Giá thuê 5 triệu/tháng, nội thất cơ bản sạch sẽ, khu dân cư yên tĩnh an ninh tốt, "
        "gần chợ Hòa Mỹ và bến xe trung tâm, thuận tiện di chuyển đi làm hằng ngày, "
        "hợp đồng thuê lâu dài ổn định, ưu tiên gia đình nhỏ hoặc nhân viên văn phòng lịch sự, "
        "điện nước tính giá nhà nước chính thức, chỗ để xe rộng rãi thoải mái có camera giám sát an toàn suốt ngày đêm."
    )

    created_ids: list[int] = []
    try:
        with SessionLocal() as db:
            r1 = process_raw(db, RawPost(source_name="Chợ Tốt API · Liên Chiểu", url=url, text=body))
            assert r1["status"] == "new"
            lid1 = r1["listing_id"]
            created_ids.append(lid1)

            # Force a paraphrased long title + street=None + area=None just like LLM produced in production
            row1 = db.get(Listing, lid1)
            row1.title = "🌟 Căn hộ dịch vụ cao cấp 2 phòng ngủ đầy đủ tiện nghi khu vực Liên Chiểu Đà Nẵng"
            row1.street = None
            row1.area = None
            db.commit()

            # 1. Exact same URL re-crawled (even with query string ?sp=1) MUST be caught as duplicate!
            r2 = process_raw(
                db,
                RawPost(
                    source_name="Chợ Tốt API · Đà Nẵng",
                    url=url + "?utm_source=feed",
                    text=body,
                    contact_phone="0905888777",
                ),
            )
            assert r2["status"] == "duplicate"
            assert r2["listing_id"] == lid1
            db.refresh(row1)
            # And enriches phone from the duplicate!
            assert row1.contact_phone == "0905888777"

            # 2. Cross-posted on a DIFFERENT URL with identical body (street=None, area=None) MUST also deduplicate!
            r3 = process_raw(
                db,
                RawPost(
                    source_name="Phongtro123",
                    url="https://phongtro123.com/tin-khac-nhung-cung-noi-dung-998877",
                    text=body,
                ),
            )
            assert r3["status"] == "duplicate"
            assert r3["listing_id"] == lid1
    finally:
        with SessionLocal() as db:
            for cid in created_ids:
                obj = db.get(Listing, cid)
                if obj:
                    db.delete(obj)
            # Also clean up any stray rows if test failed in RED phase
            for stray in db.query(Listing).join(ListingSource).filter(ListingSource.url.like("%135765280.htm%")).all():
                db.delete(stray)
            for stray in db.query(Listing).join(ListingSource).filter(ListingSource.url.like("%998877%")).all():
                db.delete(stray)
            db.commit()


def test_deduplicate_existing_listings_merges_clusters_and_removes_unsplash():
    from scripts.deduplicate_existing_listings import run_cleanup

    keep_cleanup_ids: list[int] = []
    try:
        with SessionLocal() as db:
            fake_unsplash = Listing(
                title="Phòng trọ mới sơn sửa đường Điện Biên Phủ test mock",
                description="Mock unsplash listing",
                price=2500000,
                area=22,
                district="Thanh Khê",
                street="Điện Biên Phủ",
                address="Điện Biên Phủ, Thanh Khê",
                images=["https://images.unsplash.com/photo-1505693416388-ac5ce068fe85?w=900"],
                status="active",
            )
            dup_a = Listing(
                title="Căn hộ studio Hòa Minh 25 sạch đẹp thoáng mát 7766",
                description="Căn hộ studio Hòa Minh 25 giá 4tr5 rộng 28m2 nội thất đầy đủ sạch đẹp",
                price=4500000,
                area=None,
                district="Liên Chiểu",
                address="Liên Chiểu, Đà Nẵng",
                status="active",
                contact_phone=None,
                sources=[ListingSource(source_name="Chợ Tốt", url="https://www.nhatot.com/thue-phong-tro-da-nang/77665544.htm", raw_text="a")],
            )
            dup_b = Listing(
                title="Căn hộ studio Hòa Minh 25 sạch đẹp thoáng mát 7766",
                description="Căn hộ studio Hòa Minh 25 giá 4tr5 rộng 28m2 nội thất đầy đủ sạch đẹp",
                price=4500000,
                area=28.0,
                district="Liên Chiểu",
                address="Liên Chiểu, Đà Nẵng",
                status="active",
                contact_phone="0912345678",
                has_zalo=True,
                zalo_status="confirmed",
                zalo_url="https://zalo.me/0912345678",
                sources=[ListingSource(source_name="Chợ Tốt", url="https://www.nhatot.com/thue-phong-tro-da-nang/77665544.htm?o=20", raw_text="b")],
            )
            db.add_all([fake_unsplash, dup_a, dup_b])
            db.commit()
            fake_id, id_a, id_b = fake_unsplash.id, dup_a.id, dup_b.id
            keep_cleanup_ids = [fake_id, id_a, id_b]

        stats = run_cleanup(reindex_es=False, scope_ids=keep_cleanup_ids)
        assert stats["removed_unsplash_mock"] >= 1
        assert stats["merged_duplicates_deleted"] >= 1

        with SessionLocal() as db:
            assert db.get(Listing, fake_id) is None
            surviving = [r for r in (db.get(Listing, id_a), db.get(Listing, id_b)) if r is not None]
            assert len(surviving) == 1
            winner = surviving[0]
            assert winner.contact_phone == "0912345678"
            assert winner.has_zalo is True
            assert winner.area == 28.0
            assert winner.source_count == 1
    finally:
        with SessionLocal() as db:
            for cid in keep_cleanup_ids:
                obj = db.get(Listing, cid)
                if obj:
                    db.delete(obj)
            db.commit()

