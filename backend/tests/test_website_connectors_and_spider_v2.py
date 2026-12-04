import os

os.environ["DATABASE_URL"] = "sqlite:///./test_phongoi.db"
os.environ["LLM_PROVIDER"] = "none"

from datetime import datetime, timedelta, timezone  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal, utcnow  # noqa: E402
from app.models import CrawlSource  # noqa: E402


CRAWLER_ROOT = Path(__file__).resolve().parents[2] / "crawler"
if str(CRAWLER_ROOT) not in sys.path:
    sys.path.insert(0, str(CRAWLER_ROOT))


def test_chotot_gateway_connector_normalizes_and_filters_30_days():
    from app.source_connectors import fetch_chotot_gateway

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    old_ms = int((datetime.now(timezone.utc) - timedelta(days=40)).timestamp() * 1000)
    payload = {
        "total": 2,
        "ads": [
            {
                "list_id": 135818128,
                "subject": "Phòng trọ mới sơn có gác gần Bách Khoa",
                "body": "Giờ giấc tự do, WC riêng, wifi mạnh.",
                "price": 2_200_000,
                "size": 22,
                "list_time": now_ms,
                "area_name": "Quận Liên Chiểu",
                "ward_name": "Phường Hòa Khánh Bắc",
                "street_name": "Ngô Sĩ Liên",
                "region_name": "Đà Nẵng",
                "images": ["https://cdn.chotot.com/room1.jpg"],
            },
            {
                "list_id": 100000001,
                "subject": "Tin quá 30 ngày cần bỏ qua",
                "body": "Phòng cũ hơn 1 tháng.",
                "price": 1_800_000,
                "size": 18,
                "list_time": old_ms,
                "area_name": "Quận Hải Châu",
                "region_name": "Đà Nẵng",
                "images": [],
            },
        ],
    }

    def fake_get_json(url: str) -> dict:
        if "o=0" in url or "limit=" in url:
            return payload
        return {"ads": []}

    posts = fetch_chotot_gateway(
        "https://gateway.chotot.com/v1/public/ad-listing?region_v2=3017&cg=1050&limit=50&st=u,h",
        "Nhà Tốt Đà Nẵng",
        max_pages=1,
        fetch_json=fake_get_json,
    )
    assert len(posts) == 1
    p = posts[0]
    assert "135818128" in p.url
    assert "2.200.000 đ" in p.text or "2.2 triệu" in p.text
    assert "22m2" in p.text
    assert "Ngô Sĩ Liên" in p.text
    assert p.images == ["https://cdn.chotot.com/room1.jpg"]
    assert p.posted_at is not None and (utcnow() - p.posted_at).days <= 1


def test_trpc_json_connector_normalizes_danangdanang():
    from app.source_connectors import fetch_trpc_json

    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    trpc_resp = [
        {
            "result": {
                "data": {
                    "json": [
                        {
                            "id": 1020005,
                            "listingType": "rent",
                            "propertyType": "apartment",
                            "title": "1-Bedroom Apartment for Rent on Ho Nghinh Street, Son Tra",
                            "description": "Apartment (45 m2) on Ho Nghinh Street, Son Tra, Da Nang. Rent: 15,000,000 VND/month.",
                            "district": "Sơn Trà",
                            "price": 15_000_000,
                            "area": 45,
                            "images": ["https://danangdanang.com/img/1.jpg"],
                            "createdAt": now_iso,
                        }
                    ]
                }
            }
        }
    ]
    posts = fetch_trpc_json(
        "https://danangdanang.com/rent",
        "Da Nang Da Nang Marketplace",
        fetch_json=lambda _url: trpc_resp,
    )
    assert len(posts) == 1
    assert posts[0].url == "https://danangdanang.com/property/1020005"
    assert "Sơn Trà" in posts[0].text
    assert posts[0].images == ["https://danangdanang.com/img/1.jpg"]
    assert posts[0].posted_at is not None


def test_telegram_public_connector_parses_messages_and_enforces_30d():
    from app.source_connectors import fetch_telegram_public

    fresh_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    stale_iso = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    html = f"""
    <html><body>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="danangrentals/101">
          <div class="tgme_widget_message_text">Cho thuê studio 25m2 Mỹ An, Ngũ Hành Sơn, Đà Nẵng giá 4tr5/tháng</div>
          <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn.telegram.org/file/room.jpg')"></a>
          <a class="tgme_widget_message_date" href="https://t.me/danangrentals/101"><time datetime="{fresh_iso}"></time></a>
        </div>
      </div>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="danangrentals/99">
          <div class="tgme_widget_message_text">Tin cũ 45 ngày Đà Nẵng giá 3tr</div>
          <a class="tgme_widget_message_date" href="https://t.me/danangrentals/99"><time datetime="{stale_iso}"></time></a>
        </div>
      </div>
    </body></html>
    """
    posts = fetch_telegram_public("https://t.me/s/danangrentals", "Telegram Da Nang", fetch_text=lambda _u: html)
    assert len(posts) == 1
    assert posts[0].url == "https://t.me/danangrentals/101"
    assert "4tr5" in posts[0].text
    assert posts[0].images == ["https://cdn.telegram.org/file/room.jpg"]


def test_helprent_preserves_published_at_and_filters_stale_30d(monkeypatch):
    from app import source_connectors

    fresh_iso = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_iso = (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pages = {
        "https://helprentdanang.com/api/v1/listings/?page=1": {
            "total": 2,
            "page": 1,
            "page_size": 20,
            "results": [
                {"slug": "new-room", "title": "Studio Ngũ Hành Sơn", "price_month": 4_500_000, "district": "Ngũ Hành Sơn", "city": "Da Nang", "published_at": fresh_iso},
                {"slug": "old-room", "title": "Old Room", "price_month": 3_000_000, "district": "Hải Châu", "city": "Da Nang", "published_at": old_iso},
            ],
        }
    }

    class FakeResp:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._data

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def get(self, url, params=None, **kw):
            if "new-room" in url:
                return FakeResp({"description": "Studio sạch đẹp 28m2 Mỹ An Đà Nẵng", "images": []})
            if params and "page" in params:
                key = f"{url}?page={params['page']}"
                if key in pages:
                    return FakeResp(pages[key])
            return FakeResp(pages.get(url, {"total": 2, "results": []}))

    monkeypatch.setattr(source_connectors.httpx, "Client", FakeClient)
    posts = list(source_connectors.fetch_helprent("https://helprentdanang.com/api/v1/listings/", "HelpRent", max_pages=1))
    assert len(posts) == 1
    assert "new-room" in posts[0].url
    assert posts[0].posted_at is not None and 2 <= (utcnow() - posts[0].posted_at).days <= 4


def test_generic_spider_v2_jsonld_vn_date_next_href_and_early_stop():
    from phongoi_crawler.spiders.generic_listing import (
        extract_jsonld_listing_text,
        is_valid_next_href,
        parse_vn_date,
        should_stop_for_stale_page,
    )

    assert is_valid_next_href("?page=2") is True
    assert is_valid_next_href("javascript:void(0)") is False
    assert is_valid_next_href("#") is False

    now = datetime(2026, 11, 13, 12, 0, 0)
    assert parse_vn_date("Thứ 5, 16:45 12/11/2026", now=now).date() == datetime(2026, 11, 12).date()
    assert parse_vn_date("Hôm qua lúc 09:30", now=now).date() == datetime(2026, 11, 12).date()
    assert (now - parse_vn_date("40 ngày trước", now=now)).days == 40
    assert (now - parse_vn_date("2 tháng trước", now=now)).days >= 60

    jsonld_html = """
    <html><head>
      <script type="application/ld+json">
        {"@type": "Hostel", "name": "Phòng 410 Võ Nguyên Giáp", "description": "Phòng 25m2 Sơn Trà Đà Nẵng giá 3.2 triệu", "datePosted": "2026-11-10T08:00:00Z"}
      </script>
    </head><body></body></html>
    """
    txt, imgs, posted = extract_jsonld_listing_text(jsonld_html)
    assert "410 Võ Nguyên Giáp" in txt
    assert posted is not None and posted.year == 2026

    stale_dates = [now - timedelta(days=45)] * 9 + [now - timedelta(days=2)]
    assert should_stop_for_stale_page(stale_dates, max_age_days=30, now=now) is True
    fresh_dates = [now - timedelta(days=2)] * 8 + [now - timedelta(days=45)] * 2
    assert should_stop_for_stale_page(fresh_dates, max_age_days=30, now=now) is False


def test_source_profiles_and_registry_v2_upgrade_keeps_terms_contract():
    from app.source_profiles import RETIRED_PROFILE_IDS, profiles
    from app.source_registry import sync_source_registry

    profiles.cache_clear()
    profs = profiles()
    ids = {p["id"] for p in profs}
    # Zero retired dead websites should remain
    assert not (ids & set(RETIRED_PROFILE_IDS))
    for p in profs:
        if p["connector_type"] != "first_party":
            assert p["config"]["terms_checked"] is False
        assert isinstance(p["config"].get("item_selector"), str) and p["config"]["item_selector"].strip()

    # Approved source with outdated profile v1 should upgrade config/url without losing approval or enabled state
    nhatot_prof = next(p for p in profs if p["id"] == "nhatot")
    db = SessionLocal()
    try:
        existing_nhatot = db.query(CrawlSource).filter_by(profile_id="nhatot").first()
        if existing_nhatot:
            db.delete(existing_nhatot)
            db.commit()
        approved = CrawlSource(
            name="Nhà Tốt Đà Nẵng",
            kind="playwright",
            connector_type="html_playwright",
            integration_status="ready",
            start_url="https://www.nhatot.com/thue-phong-tro-da-nang",
            config={"profile_id": "nhatot", "profile_version": 1, "item_selector": ".old", "terms_checked": True},
            enabled=True,
            status="ok",
            approved_at=utcnow(),
            terms_url="https://www.nhatot.com/terms",
        )
        db.add(approved)
        db.commit()

        sync_source_registry(db)
        db.refresh(approved)
        assert approved.enabled is True
        assert approved.approved_at is not None
        assert approved.config.get("terms_checked") is True
        assert approved.config.get("profile_version") == nhatot_prof["config"]["profile_version"]
        assert approved.connector_type == "chotot_gateway"
        assert "gateway.chotot.com" in approved.start_url

        # Restore default clean state for subsequent tests (paused external profile)
        approved.enabled = False
        approved.status = "paused"
        approved.approved_at = None
        approved.config = dict(nhatot_prof["config"])
        db.commit()
    finally:
        db.close()
