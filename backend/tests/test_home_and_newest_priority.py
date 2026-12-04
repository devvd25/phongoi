import os
from datetime import timedelta

os.environ["DATABASE_URL"] = "sqlite:///./test_phongoi.db"
os.environ["LLM_PROVIDER"] = "none"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import seed  # noqa: E402
from app.db import SessionLocal, utcnow  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Listing, NeedsProfile, User  # noqa: E402
from app.query_parser import SearchFilters  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _auth_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    tok = client.post("/api/auth/login", json={"email": email, "password": password}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_default_search_filters_sort_is_newest():
    f = SearchFilters()
    assert f.sort == "newest"


def test_home_tops_up_to_12_rooms_when_strict_profile_matches_only_one_and_orders_newest_first(client: TestClient):
    headers = _auth_headers(client, "sinhvien@phongoi.vn", "Sinhvien@2026")
    with SessionLocal() as db:
        stu = db.query(User).filter(User.email == "sinhvien@phongoi.vn").one()
        # Đảm bảo có đúng 1 phòng cực kỳ đặc thù (đăng 20 ngày trước) khớp cả 6 tiện ích trong 0.4km
        one_room = (
            db.query(Listing)
            .filter(Listing.status == "active", Listing.risk_level != "high", Listing.school_id.is_(None) if hasattr(Listing, "school_id") else True)
            .first()
        )
        assert one_room is not None
        prev_room_state = (one_room.lat, one_room.lng, one_room.price, list(one_room.amenities or []), one_room.room_type, one_room.posted_at)
        # Đặt tọa độ sát ĐH Bách Khoa (16.0738, 108.1499) và gán đủ 6 tiện ích hiếm, nhưng đăng cách đây 20 ngày
        one_room.lat, one_room.lng = 16.0739, 108.1500
        one_room.price = 2_500_000
        one_room.room_type = "phong_tro"
        one_room.amenities = ["gac_lung", "nau_an", "may_lanh", "nong_lanh", "thu_cung", "gio_tu_do"]
        one_room.posted_at = utcnow() - timedelta(days=20)

        np = db.get(NeedsProfile, stu.id)
        prev_np = (
            (np.school_id, np.budget_min, np.budget_max, np.max_distance_km, list(np.amenities or []), list(np.room_types or []))
            if np
            else None
        )
        if np is None:
            np = NeedsProfile(user_id=stu.id)
            db.add(np)
        np.school_id = 1
        np.budget_min = 2_000_000
        np.budget_max = 4_000_000
        np.max_distance_km = 0.3
        np.amenities = ["gac_lung", "nau_an", "may_lanh", "nong_lanh", "thu_cung", "gio_tu_do"]
        np.room_types = ["phong_tro"]
        db.commit()

    try:
        resp = client.get("/api/home", headers=headers)
        assert resp.status_code == 200
        featured = resp.json()["featured"]
        # Phải bù đủ 12 phòng thay vì chỉ hiện 1 phòng lẻ loi
        assert len(featured) == 12, f"Expected 12 featured rooms on Home, got {len(featured)}"
        # Phải sắp xếp ưu tiên từ tin mới nhất tới cũ nhất (posted_at giảm dần)
        posted_list = [item["posted_at"] for item in featured]
        assert posted_list == sorted(posted_list, reverse=True), f"Featured rooms not sorted newest->oldest: {posted_list}"
    finally:
        with SessionLocal() as db:
            stu = db.query(User).filter(User.email == "sinhvien@phongoi.vn").one()
            np = db.get(NeedsProfile, stu.id)
            if prev_np is None and np is not None:
                db.delete(np)
            elif prev_np is not None and np is not None:
                np.school_id, np.budget_min, np.budget_max, np.max_distance_km, np.amenities, np.room_types = prev_np
            r = db.get(Listing, one_room.id)
            if r is not None:
                r.lat, r.lng, r.price, r.amenities, r.room_type, r.posted_at = prev_room_state
            db.commit()


def test_search_without_explicit_sort_orders_newest_to_oldest(client: TestClient):
    resp = client.post("/api/search", json={"page": 1, "page_size": 12})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) >= 8
    posted_list = [item["posted_at"] for item in items]
    assert posted_list == sorted(posted_list, reverse=True), f"Search items not sorted newest->oldest: {posted_list}"


def test_recommendations_relaxes_strict_profile_and_defaults_newest_first(client: TestClient):
    headers = _auth_headers(client, "sinhvien@phongoi.vn", "Sinhvien@2026")
    with SessionLocal() as db:
        stu = db.query(User).filter(User.email == "sinhvien@phongoi.vn").one()
        np = db.get(NeedsProfile, stu.id)
        prev_np = (
            (np.school_id, np.budget_min, np.budget_max, np.max_distance_km, list(np.amenities or []), list(np.room_types or []))
            if np
            else None
        )
        if np is None:
            np = NeedsProfile(user_id=stu.id)
            db.add(np)
        np.school_id = 1
        np.budget_min = 2_000_000
        np.budget_max = 4_000_000
        np.max_distance_km = 0.2
        np.amenities = ["gac_lung", "nau_an", "may_lanh", "nong_lanh", "thu_cung", "gio_tu_do"]
        np.room_types = ["phong_tro"]
        db.commit()

    try:
        resp = client.get("/api/recommendations", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["top_pick"] is not None
        assert len(body["items"]) >= 8, f"Expected >= 8 secondary recommended rooms, got {len(body['items'])}"
        all_cards = [body["top_pick"], *body["items"]]
        posted_list = [c["posted_at"] for c in all_cards]
        assert posted_list == sorted(posted_list, reverse=True), f"Recommendations not sorted newest->oldest: {posted_list}"
    finally:
        with SessionLocal() as db:
            stu = db.query(User).filter(User.email == "sinhvien@phongoi.vn").one()
            np = db.get(NeedsProfile, stu.id)
            if prev_np is None and np is not None:
                db.delete(np)
            elif prev_np is not None and np is not None:
                np.school_id, np.budget_min, np.budget_max, np.max_distance_km, np.amenities, np.room_types = prev_np
            db.commit()


def test_es_ids_requests_10000_sorted_by_posted_at_desc(monkeypatch):
    from app import search as search_mod

    captured: dict = {}

    class DummyES:
        def search(self, **kwargs):
            captured.update(kwargs)
            return {"hits": {"hits": [{"_id": "101"}, {"_id": "102"}]}}

    monkeypatch.setattr(search_mod, "es", lambda: DummyES())
    ids = search_mod._es_ids(SearchFilters(), school=None)
    assert ids == [101, 102]
    assert captured["size"] == 10000
    assert captured.get("sort") == [{"posted_at": {"order": "desc"}}]
