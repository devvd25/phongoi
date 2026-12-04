"""TDD tests for phone crawling, Zalo detection (Option 1A), dedupe enrichment, and authz-gated reveal."""

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.models import Listing
from app.pipeline import RawPost, process_raw


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def _student_headers(client: TestClient) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"email": "sinhvien@phongoi.vn", "password": "Sinhvien@2026"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_phone_and_zalo_extraction_handles_vn_mobile_obfuscated_and_landline():
    from app.contact_utils import extract_contact_info

    # 1. Explicit Zalo mention + spaced phone -> confirmed
    c1 = extract_contact_info("Cho thuê phòng trọ Liên Chiểu 2tr5, liên hệ chính chủ Zalo: 0905.123.456 (Cô Lan)")
    assert c1["contact_phone"] == "0905123456"
    assert c1["has_zalo"] is True
    assert c1["zalo_status"] == "confirmed"
    assert c1["zalo_url"] == "https://zalo.me/0905123456"

    # 2. +84 / letter O obfuscation without explicit Zalo keyword -> Option 1A probable
    c2 = extract_contact_info("Phòng mới xây Hải Châu 3tr2, gọi ngay O935 888 999 xem phòng")
    assert c2["contact_phone"] == "0935888999"
    assert c2["has_zalo"] is True
    assert c2["zalo_status"] == "probable"
    assert c2["zalo_url"] == "https://zalo.me/0935888999"

    # 3. Landline / hotline -> has_zalo = False, zalo_status = none
    c3 = extract_contact_info("Ban quản lý ký túc xá tư nhân Đà Nẵng, điện thoại bàn: 0236.3888.777")
    assert c3["contact_phone"] == "02363888777"
    assert c3["has_zalo"] is False
    assert c3["zalo_status"] == "none"
    assert c3["zalo_url"] is None

    # 4. Prices like 2.500.000 or 15.000.000 must NOT be mistaken for phone numbers
    c4 = extract_contact_info("Cho thuê căn hộ giá 12.500.000 đồng/tháng cọc 15.000.000, inbox trực tiếp")
    assert c4["contact_phone"] is None
    assert c4["has_zalo"] is False


def test_scrapy_html_contact_signals_extracts_tel_and_zalo_hrefs():
    from phongoi_crawler.spiders.generic_listing import extract_contact_signals

    html = """
    <html><body>
      <div class="post-content">Cho thuê phòng trọ Hòa Khánh 2tr4/tháng rộng 22m2</div>
      <div class="sidebar-author">
        <span class="author-name">Anh Minh Chủ Nhà</span>
        <a href="tel:0914 222 333" class="btn-phone">0914 222 ***</a>
        <a href="https://zalo.me/0914222333" class="btn-zalo">Nhắn Zalo</a>
      </div>
    </body></html>
    """
    sig = extract_contact_signals(html)
    assert sig["contact_phone"] == "0914222333"
    assert sig["zalo_url"] == "https://zalo.me/0914222333"


def test_chotot_connector_maps_phone_and_account_name_from_detail_api():
    from app.source_connectors import fetch_chotot_gateway

    def fake_fetch(url: str):
        if "ad-listing/99887766" in url:
            return {
                "ad": {
                    "list_id": 99887766,
                    "phone": "0987654321",
                    "account_name": "Chú Bảy",
                    "body": "Cho thuê phòng trọ thoáng mát gần ĐH Bách Khoa Liên Chiểu Đà Nẵng",
                }
            }
        return {
            "ads": [
                {
                    "list_id": 99887766,
                    "subject": "Phòng trọ Hòa Khánh Bắc có gác",
                    "category_name": "Phòng trọ",
                    "area_name": "Quận Liên Chiểu",
                    "region_name": "Đà Nẵng",
                    "price": 2400000,
                    "size": 22,
                    "body": "Phòng sạch đẹp giờ tự do",
                    "images": ["https://cdn.chotot.com/img1.jpg"],
                }
            ]
        }

    posts = fetch_chotot_gateway("https://gateway.chotot.com/v1/public/ad-listing?cg=1050&region_v2=3017", "Nhà Tốt", max_pages=1, fetch_json=fake_fetch)
    assert len(posts) == 1
    assert posts[0].contact_phone == "0987654321"
    assert posts[0].contact_name == "Chú Bảy"


def test_pipeline_stores_phone_and_gates_full_digits_behind_login(client: TestClient):
    with SessionLocal() as db:
        res = process_raw(
            db,
            RawPost(
                source_name="Phongtro123",
                url="https://phongtro123.com/tinh-thanh/da-nang/test-phone-gate-991122",
                text=(
                    "Cho thuê phòng trọ mới xây kiệt Nguyễn Lương Bằng, Liên Chiểu, Đà Nẵng. "
                    "Giá 2tr7/tháng, diện tích 24m2, có máy lạnh, gác lửng, wc riêng. Liên hệ Zalo: 0977112233 gặp Chị Hoa."
                ),
                images=[],
            ),
        )
        assert res["status"] in ("new", "duplicate")
        lid = res["listing_id"]

    try:
        # 1. Unauthenticated guest -> masked phone ONLY, full phone & zalo_url strictly withheld
        guest_resp = client.get(f"/api/listings/{lid}")
        assert guest_resp.status_code == 200
        gdata = guest_resp.json()
        assert gdata["has_phone"] is True
        assert gdata["has_zalo"] is True
        assert gdata["contact_locked"] is True
        assert gdata["phone_masked"] == "0977 112 ***"
        assert gdata["contact_phone"] is None
        assert gdata["zalo_url"] is None
        assert "0977112233" not in guest_resp.text

        # 2. Logged-in student -> full phone + zalo.me deep link unlocked
        stu_resp = client.get(f"/api/listings/{lid}", headers=_student_headers(client))
        assert stu_resp.status_code == 200
        sdata = stu_resp.json()
        assert sdata["contact_locked"] is False
        assert sdata["contact_phone"] == "0977112233"
        assert sdata["contact_phone_formatted"] == "0977 112 233"
        assert sdata["zalo_url"] == "https://zalo.me/0977112233"
    finally:
        with SessionLocal() as db:
            row = db.get(Listing, lid)
            if row and any("test-phone-gate-991122" in (s.url or "") for s in row.sources):
                db.delete(row)
                db.commit()


def test_card_flags_and_landlord_room_contact_zalo(client: TestClient):
    r_login = client.post("/api/auth/login", json={"email": "chutro@phongoi.vn", "password": "Chutro@2026"})
    assert r_login.status_code == 200
    ll_headers = {"Authorization": f"Bearer {r_login.json()['token']}"}

    create_resp = client.post(
        "/api/landlord/rooms",
        headers=ll_headers,
        json={
            "title": "Phòng trọ mới xây có ban công thoáng mát",
            "description": "Phòng mới sạch sẽ, giờ giấc tự do, an ninh camera 24/7.",
            "price": 2800000,
            "area": 25,
            "district": "Liên Chiểu",
            "street": "Nguyễn Lương Bằng",
            "address": "120 Nguyễn Lương Bằng, Liên Chiểu",
            "room_type": "phong_tro",
            "amenities": ["may_lanh", "wc_rieng"],
            "contact_phone": "0905 666 777",
            "has_zalo": True,
        },
    )
    assert create_resp.status_code == 200
    room_data = create_resp.json()
    lid = room_data["id"]
    try:
        assert room_data["has_phone"] is True
        assert room_data["has_zalo"] is True
        assert room_data["zalo_status"] == "confirmed"
        # Card payload must not leak raw phone digits in list payloads
        assert "0905666777" not in str({k: v for k, v in room_data.items() if k != "contact_phone"})

        stu_resp = client.get(f"/api/listings/{lid}", headers=_student_headers(client))
        assert stu_resp.status_code == 200
        sdata = stu_resp.json()
        assert sdata["contact_phone"] == "0905666777"
        assert sdata["zalo_status"] == "confirmed"
        assert sdata["zalo_url"] == "https://zalo.me/0905666777"
    finally:
        with SessionLocal() as db:
            row = db.get(Listing, lid)
            if row and row.title == "Phòng trọ mới xây có ban công thoáng mát":
                db.delete(row)
                db.commit()


def test_search_filters_by_has_phone_and_has_zalo_and_natural_query(client: TestClient):
    created_ids: list[int] = []
    with SessionLocal() as db:
        l_zalo = Listing(
            title="Phòng test lọc Có Zalo Liên Chiểu 8811",
            description="Phòng sạch đẹp",
            price=2400000,
            area=22,
            district="Liên Chiểu",
            address="Liên Chiểu, Đà Nẵng",
            status="active",
            contact_phone="0905111222",
            has_zalo=True,
            zalo_status="confirmed",
            zalo_url="https://zalo.me/0905111222",
        )
        l_landline = Listing(
            title="Phòng test lọc chỉ SĐT bàn Liên Chiểu 8811",
            description="Phòng KTX",
            price=2400000,
            area=22,
            district="Liên Chiểu",
            address="Liên Chiểu, Đà Nẵng",
            status="active",
            contact_phone="02363888999",
            has_zalo=False,
            zalo_status="none",
        )
        l_nophone = Listing(
            title="Phòng test không có SĐT Liên Chiểu 8811",
            description="Inbox trực tiếp",
            price=2400000,
            area=22,
            district="Liên Chiểu",
            address="Liên Chiểu, Đà Nẵng",
            status="active",
            contact_phone=None,
            has_zalo=False,
            zalo_status="none",
        )
        db.add_all([l_zalo, l_landline, l_nophone])
        db.commit()
        created_ids = [l_zalo.id, l_landline.id, l_nophone.id]

    try:
        # 1. Filter has_phone=True -> includes l_zalo & l_landline, excludes l_nophone
        r_phone = client.post(
            "/api/search",
            json={"filters": {"districts": ["Liên Chiểu"], "keywords": "8811", "has_phone": True}, "page_size": 20},
        )
        assert r_phone.status_code == 200
        ids_phone = {it["id"] for it in r_phone.json()["items"]}
        assert l_zalo.id in ids_phone
        assert l_landline.id in ids_phone
        assert l_nophone.id not in ids_phone

        # 2. Filter has_zalo=True -> includes ONLY l_zalo
        r_zalo = client.post(
            "/api/search",
            json={"filters": {"districts": ["Liên Chiểu"], "keywords": "8811", "has_zalo": True}, "page_size": 20},
        )
        assert r_zalo.status_code == 200
        ids_zalo = {it["id"] for it in r_zalo.json()["items"]}
        assert l_zalo.id in ids_zalo
        assert l_landline.id not in ids_zalo
        assert l_nophone.id not in ids_zalo

        # 3. Natural language query "phòng Liên Chiểu có zalo" -> sets has_zalo=True + chip "Có Zalo"
        r_nl = client.post("/api/search", json={"query": "phòng Liên Chiểu có zalo"})
        assert r_nl.status_code == 200
        nl_json = r_nl.json()
        assert nl_json["filters"]["has_zalo"] is True
        assert "Có Zalo" in nl_json["chips"]
    finally:
        with SessionLocal() as db:
            for cid in created_ids:
                row = db.get(Listing, cid)
                if row:
                    db.delete(row)
            db.commit()


def test_worker_enrich_missing_phones_batch_populates_legacy_listing():
    from app.models import ListingSource
    from app.worker import enrich_missing_phones_batch

    with SessionLocal() as db:
        legacy = Listing(
            title="Phòng trọ cũ chưa có SĐT Liên Chiểu",
            description="Phòng trọ thoáng mát gần ĐH Bách Khoa",
            price=2300000,
            area=20,
            district="Liên Chiểu",
            address="Liên Chiểu, Đà Nẵng",
            status="active",
            contact_phone=None,
            has_zalo=False,
            zalo_status="none",
            sources=[
                ListingSource(
                    source_name="Nhà Tốt Đà Nẵng",
                    url="https://www.nhatot.com/thue-phong-tro-da-nang/88776655.htm",
                    raw_text="Phòng trọ thoáng mát",
                )
            ],
        )
        db.add(legacy)
        db.commit()
        lid = legacy.id

    class FakeResp:
        status_code = 200
        text = ""

        def json(self):
            return {"ad": {"phone": "0935112233", "account_name": "Cô Mai", "body": "Liên hệ Zalo xem phòng"}}

    try:
        out = enrich_missing_phones_batch(batch_limit=5, target_ids=[lid], http_get=lambda url: FakeResp())
        assert out["enriched"] == 1
        with SessionLocal() as db:
            refreshed = db.get(Listing, lid)
            assert refreshed.contact_phone == "0935112233"
            assert refreshed.contact_name == "Cô Mai"
            assert refreshed.has_zalo is True
            assert refreshed.zalo_status == "confirmed"
    finally:
        with SessionLocal() as db:
            row = db.get(Listing, lid)
            if row:
                db.delete(row)
                db.commit()


def test_llm_prompt_extracts_contact_fields_and_decodes_word_obfuscated_phones(monkeypatch):
    from app import extract as extract_mod

    sys_prompt = extract_mod._llm_prompt()
    assert "Không thêm số điện thoại hay tên người" not in sys_prompt
    assert "contact_phone" in sys_prompt
    assert "contact_name" in sys_prompt
    assert "has_zalo" in sys_prompt
    assert "contact_phone" in extract_mod.SCHEMA["properties"]

    # 1. Giải mã SĐT viết trộn chữ tiếng Việt + lấy tên chủ trọ + Zalo khi có bằng chứng thật trong bài
    post_with_word_phone = (
        "Cho thuê phòng trọ mới xây Hòa Khánh Bắc, Liên Chiểu. Giá 2tr6/tháng, 24m2, có gác lửng, máy lạnh. "
        "Liên hệ chính chủ Hoàng Nam: không chín không năm 123 bốn năm sáu (nhắn Zalo xem phòng)."
    )
    monkeypatch.setattr(
        extract_mod,
        "chat_json",
        lambda system, user, task, schema=None: {
            "title": "Phòng trọ mới xây Hòa Khánh Bắc Liên Chiểu 0905123456",
            "price": 2_600_000,
            "area": 24,
            "district": "Liên Chiểu",
            "amenities": ["gac_lung", "may_lanh"],
            "room_type": "phong_tro",
            "contact_phone": "0905 123 456",
            "contact_name": "Hoàng Nam",
            "has_zalo": True,
        },
    )
    ex = extract_mod.extract(post_with_word_phone)
    assert ex.contact_phone == "0905123456"
    assert ex.contact_name == "Hoàng Nam"
    assert ex.has_zalo is True
    # Không để SĐT lọt vào trong title
    assert "0905123456" not in ex.title

    # 2. Chống ảo giác tuyệt đối: nếu bài gốc hoàn toàn KHÔNG có SĐT mà LLM tự bịa SĐT -> phải bị bác bỏ về None
    post_without_phone = (
        "Cho thuê Room tại Cẩm Lệ. Đà Nẵng. Giá 5.500.000 đồng/tháng. "
        "Đầy đủ nội thất, Khuê Trung, Cẩm Lệ. Phù hợp 1-2 người."
    )
    monkeypatch.setattr(
        extract_mod,
        "chat_json",
        lambda system, user, task, schema=None: {
            "title": "Cho thuê studio Khuê Trung Cẩm Lệ",
            "price": 5_500_000,
            "area": None,
            "district": "Cẩm Lệ",
            "amenities": ["noi_that"],
            "room_type": "studio",
            "contact_phone": "0905999888",
            "contact_name": "Anh Ảo Giác",
            "has_zalo": True,
        },
    )
    ex_no_phone = extract_mod.extract(post_without_phone)
    assert ex_no_phone.contact_phone is None
    assert ex_no_phone.contact_name is None
    assert ex_no_phone.has_zalo is False




