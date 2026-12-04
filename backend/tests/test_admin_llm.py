"""TDD tests for Admin LLM Management (/api/admin/llm)."""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal, utcnow
from app.main import app
from app.models import AIUsage


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"email": "admin@phongoi.vn", "password": "Admin@2026"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_admin_llm_overview_returns_2b_token_quota_and_masked_gateway(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "openai_base_url", "http://127.0.0.1:8090/v1")
    monkeypatch.setattr(settings, "openai_model", "muse-spark")
    monkeypatch.setattr(settings, "openai_api_key", "mprox_secret_test")

    with SessionLocal() as db:
        today = utcnow().date()
        legacy = db.query(AIUsage).filter_by(day=today, task="extract", model="qwen3:4b").first()
        if not legacy:
            legacy = AIUsage(day=today, task="extract", model="qwen3:4b", calls=500, tokens=9_000_000, cost_vnd=0)
            db.add(legacy)
        row = db.query(AIUsage).filter_by(day=today, task="extract", model="muse-spark").first()
        if not row:
            row = AIUsage(day=today, task="extract", model="muse-spark", calls=0, tokens=0, cost_vnd=0)
            db.add(row)
        row.calls = 4
        row.tokens = 1500
        db.commit()

    headers = _admin_headers(client)
    resp = client.get("/api/admin/llm", headers=headers)
    assert resp.status_code == 200
    body = resp.json()

    assert body["provider"]["online"] is True
    assert body["provider"]["model"] == "muse-spark"
    assert "mprox_secret_test" not in str(body)

    quota = body["quota"]
    assert quota["total_tokens"] == 2_000_000_000
    assert quota["used_tokens"] == 1500
    assert quota["remaining_tokens"] == 2_000_000_000 - 1500
    assert 0 < quota["remaining_pct"] <= 100
    assert len(body["daily"]) == 14
    assert any(item["task"] == "extract" for item in body["by_task"])


def test_admin_llm_quota_update_and_live_test_endpoint(client: TestClient, monkeypatch):
    from app import llm

    headers = _admin_headers(client)
    put_resp = client.put(
        "/api/admin/llm/quota",
        headers=headers,
        json={
            "total_tokens": 2_000_000_000,
            "manual_offset_tokens": 50_000,
            "alert_pct": 85,
            "plan_label": "Muse AI · Gói 2 Tỷ Token",
        },
    )
    assert put_resp.status_code == 200
    q = put_resp.json()
    assert q["manual_offset_tokens"] == 50_000
    assert q["used_tokens"] >= 50_000
    assert q["remaining_tokens"] == 2_000_000_000 - q["used_tokens"]

    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "mprox_secret_test")
    monkeypatch.setattr(settings, "openai_model", "muse-spark")
    monkeypatch.setattr(
        llm,
        "chat_json",
        lambda system, user, task, schema=None: {"district": "Hải Châu", "price": 2800000, "room_type": "phong_tro"},
    )

    test_resp = client.post(
        "/api/admin/llm/test",
        headers=headers,
        json={"prompt": "Phòng trọ Hải Châu 2tr8 có gác lửng"},
    )
    assert test_resp.status_code == 200
    tdata = test_resp.json()
    assert tdata["ok"] is True
    assert tdata["model"] == "muse-spark"
    assert tdata["result"]["district"] == "Hải Châu"

    # When LLM gateway fails / returns None, fallback_used=True must STILL return structured ML/rule extraction, never null
    monkeypatch.setattr(llm, "chat_json", lambda system, user, task, schema=None: None)
    fb_resp = client.post(
        "/api/admin/llm/test",
        headers=headers,
        json={"prompt": "Cho thuê phòng trọ Hòa Khánh Bắc, Liên Chiểu 2tr6/tháng, 24m2, có gác lửng, máy lạnh"},
    )
    assert fb_resp.status_code == 200
    fb_data = fb_resp.json()
    assert fb_data["fallback_used"] is True
    assert fb_data["result"] is not None
    assert fb_data["result"]["district"] == "Liên Chiểu"
    assert fb_data["result"]["price"] == 2600000
