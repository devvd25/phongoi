import json
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_phongoi.db")
os.environ.setdefault("LLM_PROVIDER", "none")

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

from app import seed  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Listing  # noqa: E402
from app.pipeline import RawPost, process_raw  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_live_system_state_returns_architecture_nodes_real_stats_and_recent_traces(client: TestClient):
    headers = _admin_headers(client)
    resp = client.get("/api/admin/live-system/state", headers=headers)
    assert resp.status_code == 200
    body = resp.json()

    node_ids = {n["id"] for n in body["nodes"]}
    # Đảm bảo sơ đồ bao phủ trọn vẹn từ Quét bài -> ML CPU -> Muse-Spark -> Hậu kiểm -> Định giá/Rủi ro -> Kiểm duyệt/Website
    assert {"crawler", "preprocess", "ml_Gate", "muse_llm", "rule_verify", "dedupe", "pricing_ai", "risk_engine", "moderation_gate", "published_web"} <= node_ids or {
        "crawler",
        "preprocess",
        "ml_gate",
        "muse_llm",
        "rule_verify",
        "dedupe",
        "pricing_ai",
        "risk_engine",
        "moderation_gate",
        "published_web",
    } <= node_ids
    assert len(body["edges"]) >= 10
    assert isinstance(body["recent_traces"], list)
    assert len(body["recent_traces"]) >= 1
    assert isinstance(body["crawlable_sources"], list)


def test_process_raw_automatically_emits_visual_trace_into_live_system(client: TestClient):
    headers = _admin_headers(client)
    unique_text = (
        "Cho thuê phòng trọ mới xây đường Ngô Sĩ Liên, Liên Chiểu, Đà Nẵng. "
        "Giá 2tr7/tháng, diện tích 25m2, có gác lửng, máy lạnh, wc riêng, giờ tự do. "
        "LH chính chủ Anh Khoa 0905777888 (có Zalo). Mã kiểm thử live trace 994411."
    )
    created_lid = None
    try:
        with SessionLocal() as db:
            res = process_raw(
                db,
                RawPost(
                    source_name="HelpRent Da Nang API",
                    url="https://helprentdanang.com/rentals/live-trace-994411",
                    text=unique_text,
                    images=["/rooms/room-1.jpg"],
                ),
            )
            created_lid = res.get("listing_id")

        state = client.get("/api/admin/live-system/state", headers=headers).json()
        matching = [t for t in state["recent_traces"] if "994411" in (t.get("preview", {}).get("raw_text") or "")]
        assert matching, "Real process_raw execution must automatically record a visual trace for Live System!"
        trace = matching[0]
        step_map = {s["node_id"]: s for s in trace["steps"]}
        assert "crawler" in step_map
        assert "ml_gate" in step_map
        assert "muse_llm" in step_map
        assert "rule_verify" in step_map
        assert "published_web" in step_map
        assert trace["preview"]["source_name"] == "HelpRent Da Nang API"
        assert trace["extracted_visual"]["contact_phone"] == "0905777888"
    finally:
        if created_lid:
            with SessionLocal() as db:
                row = db.get(Listing, created_lid)
                if row:
                    db.delete(row)
                    db.commit()


def test_live_system_stream_probe_streams_step_events_for_real_post(client: TestClient):
    headers = _admin_headers(client)
    resp = client.post(
        "/api/admin/live-system/stream-run",
        headers=headers,
        json={"mode": "latest_real", "persist": False},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers.get("content-type", "")

    events = []
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))

    event_types = [e["type"] for e in events]
    assert "trace_start" in event_types
    assert "node_step" in event_types
    assert "trace_complete" in event_types


def test_live_system_2row_layout_fast_single_crawl_and_input_output_labels(client: TestClient, monkeypatch):
    from app import live_system

    headers = _admin_headers(client)
    state = client.get("/api/admin/live-system/state", headers=headers).json()
    # Bố cục 2 hàng gọn gàng (chiều ngang <= 1450px thay vì 2200px bị thu nhỏ 45%)
    max_x = max(n["x"] for n in state["nodes"])
    assert max_x <= 1450

    # Kiểm tra mỗi bước SSE đều có step_index, input_label và output_label tường minh
    resp = client.post(
        "/api/admin/live-system/stream-run",
        headers=headers,
        json={"mode": "latest_real", "persist": False},
    )
    step_events = [
        json.loads(line[6:])["step"]
        for line in resp.text.splitlines()
        if line.startswith("data: ") and json.loads(line[6:]).get("type") == "node_step"
    ]
    assert len(step_events) >= 8
    for st in step_events:
        assert "step_index" in st
        assert st.get("input_label")
        assert st.get("output_label")

    # Kiểm tra hàm quét nhanh 1 bài Chợ Tốt chỉ gọi tối đa 2 HTTP request (0 giây sleep tuần tự 20 bài)
    calls = []

    def fake_get_json(url: str):
        calls.append(url)
        if "ad-listing/998877" in url:
            return {
                "ad": {
                    "list_id": 998877,
                    "subject": "Phòng gác lửng mới xây Hòa Khánh Bắc",
                    "body": "Cho thuê phòng 25m2 có điều hòa, LH 0905123456 Zalo.",
                    "price": 2600000,
                    "size": 25,
                    "area_name": "Quận Liên Chiểu",
                    "region_name": "Đà Nẵng",
                    "phone": "0905123456",
                    "images": ["https://cdn.chotot.com/1.jpg"],
                }
            }
        return {
            "ads": [
                {"list_id": 998877, "subject": "Phòng gác lửng", "price": 2600000, "image": "https://cdn.chotot.com/1.jpg"},
                {"list_id": 998878, "subject": "Phòng số 2", "price": 2800000, "image": "https://cdn.chotot.com/2.jpg"},
                {"list_id": 998879, "subject": "Phòng số 3", "price": 3000000, "image": "https://cdn.chotot.com/3.jpg"},
            ]
        }

    post = live_system._fetch_fast_chotot_single(
        "https://gateway.chotot.com/v1/public/ad-listing?cg=1010&region_v2=3017",
        "Nhà Tốt Đà Nẵng",
        fetch_json=fake_get_json,
    )
    assert post is not None
    assert post.contact_phone == "0905123456"
    assert len(calls) <= 2

