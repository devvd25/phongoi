"""TDD tests for Hybrid AI (CPU ML Classifier + Multi-key Cloud LLM) and 24/7 Facebook Group Bot."""

from app.db import SessionLocal
from app.extract import extract_rule
from app.fb_group_bot import (
    clean_facebook_url,
    ensure_chronological_group_url,
    generate_content_fingerprint,
    generate_post_id,
    is_checkpoint_or_login_wall,
    parse_graphql_feed_payload,
    sanitize_cookie_payload,
)
from app.llm import KeyRotator, active_ai_label
from app.ml_classifier import classify_post
from app.pipeline import RawPost, process_raw


def test_ml_post_classifier_distinguishes_offer_seeker_and_spam():
    offer = classify_post(
        "Cho thuê phòng trọ mới xây kiệt Hoàng Diệu, Hải Châu, Đà Nẵng. "
        "Giá 2tr8/tháng, diện tích 25m2, có gác lửng, máy lạnh, wc riêng, giờ giấc tự do. Lh chính chủ 0905123456."
    )
    assert offer["intent"] == "rental_offer"
    assert offer["is_rental"] is True
    assert offer["poster_type"] == "owner"
    assert offer["is_broker"] is False

    seeker = classify_post(
        "Mình là nữ sinh viên năm 2 ĐH Kinh Tế Đà Nẵng cần tìm phòng trọ hoặc tìm người ở ghép "
        "khu vực Ngũ Hành Sơn, Sơn Trà tài chính dưới 2tr5, có máy lạnh. Ai có phòng trống chỉ giúp em với ạ!"
    )
    assert seeker["intent"] == "room_seeker"
    assert seeker["is_rental"] is False

    spam = classify_post(
        "Dịch vụ xe tải chuyển nhà, chuyển phòng trọ sinh viên giá rẻ toàn Đà Nẵng. "
        "Nhận lắp đặt wifi Viettel FPT tận nơi, chấm bài ib ngay."
    )
    assert spam["intent"] == "spam"
    assert spam["is_rental"] is False

    broker = classify_post(
        "Hệ thống căn hộ mini & studio cho thuê khắp Hải Châu, Sơn Trà, Ngũ Hành Sơn. "
        "Nhiều mức giá chỉ từ 3tr - 6tr/tháng, giỏ hàng hơn 50 phòng trống, hỗ trợ tìm phòng miễn phí, inbox gửi video thực tế."
    )
    assert broker["intent"] == "rental_offer"
    assert broker["is_rental"] is True
    assert broker["poster_type"] == "broker"
    assert broker["is_broker"] is True


def test_danang_shorthand_extraction_and_whitelist():
    ex = extract_rule("ptr 2tr5 hc wifi ml kcc gtd vsr 22m2")
    assert ex.price == 2_500_000
    assert ex.district == "Hải Châu"
    assert ex.area == 22.0
    assert "wifi" in ex.amenities
    assert "may_lanh" in ex.amenities
    assert "gio_tu_do" in ex.amenities
    assert "wc_rieng" in ex.amenities


def test_pipeline_rejects_room_seeker_posts_via_ml_classifier():
    db = SessionLocal()
    try:
        raw = RawPost(
            source_name="FB Group · Hội Phòng Trọ Đà Nẵng",
            url="https://www.facebook.com/groups/phongtrodanang/posts/999888777/",
            text=(
                "Em là tân sinh viên ĐH Bách Khoa Đà Nẵng cần tìm phòng trọ khu vực Hòa Khánh, Liên Chiểu "
                "tài chính khoảng 2 triệu/tháng, có gác lửng và wifi. Anh chị nào biết chỉ giúp em với ạ!"
            ),
        )
        res = process_raw(db, raw)
        assert res["status"] == "rejected"
        assert res["stage"] == "clean"
        assert "tìm phòng" in res.get("reason", "").lower() or "spam" in res.get("reason", "").lower()
    finally:
        db.close()


def test_multi_key_rotation_and_cooldown_in_llm():
    rotator = KeyRotator("key_1, key_2, key_3")
    assert len(rotator.keys) == 3

    k1 = rotator.next_key()
    k2 = rotator.next_key()
    k3 = rotator.next_key()
    assert {k1, k2, k3} == {"key_1", "key_2", "key_3"}

    # Mark key_1 and key_2 as rate-limited -> must pick key_3
    rotator.mark_rate_limited("key_1", cooldown_sec=60)
    rotator.mark_rate_limited("key_2", cooldown_sec=60)
    assert rotator.next_key() == "key_3"

    # Active AI label never requires local GPU Ollama
    label = active_ai_label()
    assert "ML CPU" in label


def test_fb_group_bot_url_normalization_and_chronological_enforcement():
    url = ensure_chronological_group_url("https://www.facebook.com/groups/phongtrodanang")
    assert url == "https://www.facebook.com/groups/phongtrodanang?sorting_setting=CHRONOLOGICAL"

    clean1 = clean_facebook_url(
        "https://www.facebook.com/groups/phongtrodanang/posts/123456789/?__cft__[0]=AZX&__tn__=%2CO&ref=share"
    )
    assert clean1 == "https://www.facebook.com/groups/phongtrodanang/posts/123456789/"

    clean2 = clean_facebook_url("https://www.facebook.com/photo/?fbid=111&set=pcb.987654321")
    assert clean2 == "https://www.facebook.com/posts/987654321/"


def test_fb_group_bot_cookie_sanitizer_and_dual_deduplication():
    raw_cookie_editor = [
        {"name": "c_user", "value": "100012345", "domain": "facebook.com", "sameSite": "no_restriction", "secure": True},
        {"name": "xs", "value": "secret_xs", "domain": ".facebook.com", "sameSite": "strict", "httpOnly": True},
    ]
    state = sanitize_cookie_payload(raw_cookie_editor)
    assert isinstance(state, dict)
    assert len(state["cookies"]) == 2
    assert state["cookies"][0]["sameSite"] == "None"
    assert state["cookies"][0]["domain"] == ".facebook.com"
    assert state["cookies"][1]["sameSite"] == "Strict"

    pid = generate_post_id("https://www.facebook.com/groups/123/posts/456789/", "grp1", "Nguyen A", "Cho thue phong")
    assert pid == "fb_post_456789"

    fp1 = generate_content_fingerprint("Nguyen Van A", "Cho thuê phòng trọ 2tr5 Hải Châu Đà Nẵng mới 100%   ")
    fp2 = generate_content_fingerprint("nguyen van a", "cho thue phong tro 2tr5 hai chau da nang moi 100%")
    assert fp1 == fp2
    assert fp1.startswith("fp_")

    assert is_checkpoint_or_login_wall("https://www.facebook.com/checkpoint/1501092823525282/", "Facebook", "") is True
    assert is_checkpoint_or_login_wall("https://www.facebook.com/groups/123", "Nhóm Trọ", "Tài khoản của bạn đã bị khóa") is True
    assert is_checkpoint_or_login_wall("https://www.facebook.com/groups/123", "Hội Phòng Trọ Đà Nẵng", "Cho thuê phòng 2tr5") is False


def test_fb_group_bot_graphql_post_extraction_with_photos():
    sample_graphql = """for (;;);
{"data":{"node":{"group_feed":{"edges":[{"node":{"post_id":"888999111","creation_time":1794200000,"actors":[{"name":"Chủ Trọ Hải Châu"}],"message":{"text":"Cho thuê phòng trọ đường Nguyễn Văn Linh, Hải Châu, Đà Nẵng. Giá 2.6 triệu/tháng, rộng 24m2, full nội thất."},"attachments":[{"styles":{"attachment":{"all_subattachments":{"nodes":[{"media":{"image":{"uri":"https://scontent.fdad1-1.fna.fbcdn.net/v/t39.30808-6/room1_full.jpg?_nc_cat=101"}}},{"media":{"image":{"uri":"https://scontent.fdad1-1.fna.fbcdn.net/v/t39.30808-6/room2_full.jpg?_nc_cat=102"}}}]}}}}]}}]}}}}
"""
    posts = parse_graphql_feed_payload(sample_graphql, group_url="https://www.facebook.com/groups/phongtrodanang")
    assert len(posts) == 1
    p = posts[0]
    assert p["post_id"] == "fb_post_888999111"
    assert "Nguyễn Văn Linh" in p["text"]
    assert len(p["images"]) == 2
    assert "room1_full.jpg" in p["images"][0]


def test_fb_group_bot_removes_fake_fallback_and_adds_vn_time_and_relay_extractors():
    from datetime import datetime, timedelta
    from app import fb_group_bot

    assert not hasattr(fb_group_bot, "CURATED_DANANG_FB_GROUP_POSTS")

    now = datetime(2026, 11, 13, 12, 0, 0)
    assert fb_group_bot.parse_fb_vn_timestamp("Vừa xong", now=now) == now
    assert fb_group_bot.parse_fb_vn_timestamp("2 giờ trước", now=now) == now - timedelta(hours=2)
    assert fb_group_bot.parse_fb_vn_timestamp("Hôm qua lúc 09:30", now=now) == datetime(2026, 11, 12, 9, 30)
    dt_full = fb_group_bot.parse_fb_vn_timestamp("Thứ Sáu, 13 Tháng 11, 2026 lúc 08:08", now=now)
    assert dt_full == datetime(2026, 11, 13, 8, 8)

    relay_script = '{"require":[["RelayPrefetchedStreamCache","next",[],[{"data":{"node":{"group_feed":{"edges":[{"node":{"post_id":"777111222","creation_time":1794550000,"actors":[{"name":"Trọ SV"}],"message":{"text":"Cho thuê phòng trọ 24m2 Hòa Khánh Liên Chiểu Đà Nẵng giá 2tr1 kcc gtd"},"attachments":[{"styles":{"attachment":{"media":{"image":{"uri":"https://scontent.fdad1-1.fna.fbcdn.net/v/t39.30808-6/relay1.jpg"}}}}}]}}]}}}}]]]}'
    extracted = fb_group_bot.extract_posts_from_relay_scripts(
        [relay_script],
        group_url="https://www.facebook.com/groups/trodanang/",
    )
    assert len(extracted) == 1
    assert extracted[0]["post_id"] == "fb_post_777111222"
    assert "relay1.jpg" in extracted[0]["images"][0]


def test_worker_crawl_source_executes_fb_group_bot_and_filters_seeker_spam(monkeypatch):
    from app import worker
    from app.models import CrawlRun, CrawlSource
    from app.worker import crawl_source

    sample_live_posts = [
        RawPost(
            source_name="AI Bot · FB Trọ Đà Nẵng #02 (trodanang)",
            url="https://www.facebook.com/groups/trodanang/posts/910203041/",
            text="Cho thuê phòng trọ mới xây 25m2 đường Nguyễn Văn Linh, Hải Châu, Đà Nẵng giá 2tr8/tháng kcc vsr ml",
        ),
        RawPost(
            source_name="AI Bot · FB Trọ Đà Nẵng #02 (trodanang)",
            url="https://www.facebook.com/groups/trodanang/posts/910203042/",
            text="Cho thuê căn hộ studio 30m2 Mỹ An, Ngũ Hành Sơn, Đà Nẵng giá 3tr6/tháng full nội thất ban công",
        ),
        RawPost(
            source_name="AI Bot · FB Trọ Đà Nẵng #02 (trodanang)",
            url="https://www.facebook.com/groups/trodanang/posts/910203045/",
            text="Em là sinh viên ĐH Đông Á cần tìm phòng trọ Hải Châu dưới 2tr2/tháng có gác ạ!",
        ),
        RawPost(
            source_name="AI Bot · FB Trọ Đà Nẵng #02 (trodanang)",
            url="https://www.facebook.com/groups/trodanang/posts/910203046/",
            text="Dịch vụ xe tải chuyển phòng trọ sinh viên giá rẻ 150k, lắp wifi Viettel tận phòng.",
        ),
    ]
    seen_max_posts = []

    def fake_fetch_fb(group_url: str, source_name: str, max_posts: int = 10):
        seen_max_posts.append(max_posts)
        return sample_live_posts

    monkeypatch.setattr(worker, "fetch_fb_group_posts", fake_fetch_fb)

    db = SessionLocal()
    created_temp = False
    try:
        src = db.query(CrawlSource).filter_by(profile_id="fb-group-danang-02").first()
        if not src:
            src = CrawlSource(
                name="AI Bot · FB Trọ Đà Nẵng #02 (trodanang)",
                kind="playwright",
                spider="generic",
                profile_id="fb-group-danang-02",
                connector_type="html_playwright",
                integration_status="ready",
                start_url="https://web.facebook.com/groups/trodanang/",
                max_pages=4,
                enabled=False,
                status="paused",
                config={"item_selector": "[role='feed'] > div", "terms_checked": False},
            )
            db.add(src)
            db.commit()
            db.refresh(src)
            created_temp = True
        source_id = src.id
    finally:
        db.close()

    try:
        res = crawl_source(source_id)
        assert res["status"] == "success"
        assert res["errors"] == 0
        assert (res["new"] + res["dup"]) == 2
        assert res["filtered"] == 2
        assert seen_max_posts and seen_max_posts[0] >= 40
    finally:
        db = SessionLocal()
        s = db.get(CrawlSource, source_id)
        if s:
            if created_temp:
                db.query(CrawlRun).filter_by(source_id=source_id).delete()
                db.delete(s)
            else:
                s.enabled = False
                s.status = "paused"
        db.commit()
        db.close()


def test_fb_group_bot_raises_explicit_error_when_private_or_blocked_never_fakes(monkeypatch):
    from unittest.mock import MagicMock
    from app import fb_group_bot

    monkeypatch.setattr(fb_group_bot, "select_next_fb_account", lambda: None)

    fake_page = MagicMock()
    fake_page.url = "https://www.facebook.com/login/?next=..."
    fake_page.title.return_value = "Log in to Facebook"
    fake_page.locator.return_value.count.return_value = 1
    fake_page.locator.return_value.all_inner_texts.return_value = []
    fake_page.inner_text.return_value = "Bạn phải đăng nhập để tiếp tục. Tài khoản chưa đăng nhập."
    fake_page.evaluate.return_value = []

    fake_ctx = MagicMock()
    fake_ctx.new_page.return_value = fake_page
    fake_browser = MagicMock()
    fake_browser.new_context.return_value = fake_ctx
    fake_pw = MagicMock()
    fake_pw.__enter__.return_value.chromium.launch.return_value = fake_browser

    import playwright.sync_api as pw_sync
    monkeypatch.setattr(pw_sync, "sync_playwright", lambda: fake_pw)

    import pytest
    with pytest.raises(RuntimeError, match="tường đăng nhập|riêng tư|Cookie"):
        fb_group_bot.fetch_fb_group_posts("https://www.facebook.com/groups/private123/", "Private Group", max_posts=40)


def test_sources_api_separates_website_and_fb_group_sources():
    from app.models import CrawlSource
    from app.routes_admin import source_out
    from app.source_profiles import profiles as get_profiles

    fb_src = CrawlSource(
        id=901,
        name="AI Bot · FB Group Đà Nẵng #02 (trodanang)",
        kind="playwright",
        profile_id="fb-group-danang-02",
        connector_type="html_playwright",
        integration_status="ready",
        start_url="http://web.facebook.com/groups/trodanang/",
        enabled=True,
        status="ok",
    )
    web_src = CrawlSource(
        id=902,
        name="Phongtro123 Đà Nẵng",
        kind="scrapy",
        profile_id="phongtro123",
        connector_type="html_static",
        integration_status="ready",
        start_url="https://phongtro123.com/tinh-thanh/da-nang",
        enabled=True,
        status="ok",
    )
    assert source_out(fb_src, None)["source_group"] == "fb_group"
    assert source_out(web_src, None)["source_group"] == "website"

    all_profiles = get_profiles()
    fb_profiles = [p for p in all_profiles if p["id"].startswith("fb-group-danang-")]
    assert len(fb_profiles) == 38
    retired_fake_fb = {
        "facebook-groups",
        "fb-group-phongtro-danang-247",
        "fb-group-nhatro-sv-danang",
        "fb-group-canho-studio-danang",
        "fb-group-nha-nguyen-can-danang",
        "fb-group-phongtro-haichau-sontra",
    }
    assert retired_fake_fb.isdisjoint({p["id"] for p in all_profiles})


def test_fb_cookie_parser_supports_both_json_and_raw_header_string():
    from app.fb_group_bot import parse_flexible_cookie_input

    # 1. Raw cookie string (c_user=...; xs=...)
    state1, meta1 = parse_flexible_cookie_input("datr=xyz; c_user=1000555666777; xs=42%3Asecret_xs_val; fr=0abc")
    assert meta1["connected"] is True
    assert meta1["c_user"] == "1000555666777"
    assert meta1["cookie_count"] == 4
    assert any(c["name"] == "c_user" and c["value"] == "1000555666777" for c in state1["cookies"])

    # 2. Cookie-Editor JSON string
    json_input = '[{"name": "c_user", "value": "1000999888", "domain": "facebook.com", "sameSite": "no_restriction"}, {"name": "xs", "value": "xs_token", "domain": ".facebook.com"}]'
    state2, meta2 = parse_flexible_cookie_input(json_input)
    assert meta2["connected"] is True
    assert meta2["c_user"] == "1000999888"
    assert len(state2["cookies"]) == 2


def test_fb_cookie_parser_supports_netscape_txt_and_wrapper_json():
    from app.fb_group_bot import parse_flexible_cookie_input

    # 1. Cookie-Editor wrapper JSON object {"url": ..., "cookies": [...]}
    wrapper_json = (
        '{"url":"https://www.facebook.com","cookies":['
        '{"domain":".facebook.com","expirationDate":1826176047.5,"httpOnly":false,"name":"c_user","path":"/","sameSite":"no_restriction","secure":true,"value":"1000777888999"},'
        '{"domain":".facebook.com","expirationDate":1826176047.5,"httpOnly":true,"name":"xs","path":"/","sameSite":"no_restriction","secure":true,"value":"48%3Asynthetic_xs"}'
        ']}'
    )
    state_w, meta_w = parse_flexible_cookie_input(wrapper_json)
    assert meta_w["connected"] is True
    assert meta_w["c_user"] == "1000777888999"
    assert state_w["cookies"][0]["sameSite"] == "None"

    # 2. Netscape HTTP Cookie File (.txt export)
    netscape_txt = "\n".join(
        [
            "# Netscape HTTP Cookie File",
            "# https://curl.haxx.se/rfc/cookie_spec.html",
            ".facebook.com\tTRUE\t/\tTRUE\t1826176047\tc_user\t1000666555444",
            ".facebook.com\tTRUE\t/\tTRUE\t1826176047\txs\t99%3Asynthetic_netscape",
            ".facebook.com\tTRUE\t/\tTRUE\t1829199967\tdatr\tsynthetic_datr",
        ]
    )
    state_n, meta_n = parse_flexible_cookie_input(netscape_txt)
    assert meta_n["connected"] is True
    assert meta_n["c_user"] == "1000666555444"
    assert meta_n["cookie_count"] == 3
    assert any(c["name"] == "xs" and c["value"] == "99%3Asynthetic_netscape" for c in state_n["cookies"])


def test_multi_cookie_proxy_pool_and_live_checker(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from app.config import settings
    from app.fb_group_bot import (
        check_fb_account_live,
        delete_fb_account,
        get_fb_cookie_status,
        normalize_proxy_config,
        save_fb_cookie,
        select_next_fb_account,
    )

    pool_file = tmp_path / "fb-accounts.json"
    monkeypatch.setattr(settings, "fb_storage_state_path", str(pool_file))

    # 1. Proxy normalization supports ip:port:user:pass and standard URLs
    pw_proxy, httpx_proxy, display_proxy = normalize_proxy_config("103.45.67.89:8080:myuser:mypass")
    assert pw_proxy == {"server": "http://103.45.67.89:8080", "username": "myuser", "password": "mypass"}
    assert httpx_proxy == "http://myuser:mypass@103.45.67.89:8080"
    assert "103.45.67.89:8080" in display_proxy

    # 2. Add 2 accounts with different proxies (without network call during unit save)
    save_fb_cookie(
        "c_user=1000111111; xs=secret_1; datr=d1",
        label="Clone Đà Nẵng 1",
        proxy_url="103.11.22.33:8000:u1:p1",
        check_live=False,
    )
    save_fb_cookie(
        "c_user=1000222222; xs=secret_2; datr=d2",
        label="Clone Đà Nẵng 2",
        proxy_url="http://u2:p2@103.44.55.66:9000",
        check_live=False,
    )

    status = get_fb_cookie_status()
    assert status["connected"] is True
    assert status["total_accounts"] == 2
    assert len(status["accounts"]) == 2

    # 3. Least-used account rotation across crawls
    acc1 = select_next_fb_account()
    acc2 = select_next_fb_account()
    assert {acc1["c_user"], acc2["c_user"]} == {"1000111111", "1000222222"}

    # 4. Live check simulation (LIVE vs EXPIRED)
    mock_resp_live = MagicMock()
    mock_resp_live.status_code = 200
    mock_resp_live.url = "https://mbasic.facebook.com/profile.php?id=1000111111"
    mock_resp_live.text = '<html><title>Nguyễn Văn A</title><a href="/logout.php">Đăng xuất</a></html>'
    mock_resp_live.headers = {}

    with monkeypatch.context() as m:
        m.setattr("app.fb_group_bot._request_fb_profile_check", lambda acc: mock_resp_live)
        checked = check_fb_account_live("acc_1000111111")
        acc_info = next(a for a in checked["accounts"] if a["c_user"] == "1000111111")
        assert acc_info["live_status"] == "live"

    mock_resp_die = MagicMock()
    mock_resp_die.status_code = 200
    mock_resp_die.url = "https://mbasic.facebook.com/login.php?next=..."
    mock_resp_die.text = '<html><form id="login_form">Đăng nhập Facebook</form></html>'
    mock_resp_die.headers = {}

    with monkeypatch.context() as m:
        m.setattr("app.fb_group_bot._request_fb_profile_check", lambda acc: mock_resp_die)
        checked = check_fb_account_live("acc_1000222222")
        acc_info2 = next(a for a in checked["accounts"] if a["c_user"] == "1000222222")
        assert acc_info2["live_status"] == "expired"

    # Rotation now only picks the LIVE account (1000111111) and skips the EXPIRED account (1000222222)!
    next_acc = select_next_fb_account()
    assert next_acc["c_user"] == "1000111111"

    # Delete account 2
    after_del = delete_fb_account("acc_1000222222")
    assert after_del["total_accounts"] == 1


def test_request_fb_profile_check_uses_www_me_with_navigation_headers_and_dtsg(monkeypatch):
    from unittest.mock import MagicMock
    import httpx
    from app.fb_group_bot import _evaluate_account_live, _request_fb_profile_check

    captured = {}

    class DummyClient:
        def __init__(self, **kwargs):
            captured["headers"] = kwargs.get("headers", {})

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            captured["url"] = url
            resp = MagicMock()
            resp.status_code = 200
            resp.url = "https://www.facebook.com/username.demo/"
            resp.text = '<html><script>["DTSGInitialData",[],{"token":"AQH_test"}]</script></html>'
            resp.headers = {}
            return resp

    monkeypatch.setattr(httpx, "Client", DummyClient)
    acc = {"id": "acc_1000999", "c_user": "1000999", "proxy_url": "", "storage_state": {"cookies": [{"name": "c_user", "value": "1000999"}]}}
    _request_fb_profile_check(acc)
    assert captured["url"] == "https://www.facebook.com/me"
    assert captured["headers"].get("Sec-Fetch-Mode") == "navigate"
    assert captured["headers"].get("Sec-Fetch-Dest") == "document"

    _evaluate_account_live(acc)
    assert acc["live_status"] == "live"


def test_broker_listing_ai_summary_is_always_list_and_price_estimate_positive():
    from app.models import Listing
    from app.pricing import estimate
    from app.routes_public import listing_detail

    db = SessionLocal()
    created_id = None
    try:
        # 1. Legacy listing 270 or simulated legacy string ai_summary must be normalized to list[str]
        raw = RawPost(
            source_name="ThuêPhòngTrọ.com · Đà Nẵng",
            url="https://thuephongtro.com/test-broker-summary-list-999111.html",
            text=(
                "Hệ thống căn hộ mini & phòng trọ cho thuê tại đường Hoàng Văn Thái, Liên Chiểu, Đà Nẵng. "
                "Giá 2tr4/tháng, diện tích 23m2, có gác lửng, máy lạnh, giỏ hàng hơn 20 phòng trống, inbox gửi video."
            ),
        )
        res = process_raw(db, raw)
        assert res["status"] in ("new", "duplicate")
        created_id = res["listing_id"]
        listing = db.get(Listing, created_id)
        assert isinstance(listing.ai_summary, list), f"Expected list, got {type(listing.ai_summary)}: {listing.ai_summary}"
        assert all(isinstance(item, str) for item in listing.ai_summary)

        # Simulate legacy corrupted string in DB like listing 270
        listing.ai_summary = "['Có gác lửng'] · Nguồn đăng: Môi giới / Hệ thống"
        db.commit()

        detail = listing_detail(created_id, db=db, user=None)
        assert isinstance(detail["ai_summary"], list)
        assert "Có gác lửng" in detail["ai_summary"]
        assert any("Nguồn đăng: Môi giới / Hệ thống" in s for s in detail["ai_summary"])

        # 2. Price estimate for Liên Chiểu 23m2 o_ghep must be positive
        est = estimate(db, "Liên Chiểu", 23.0, ["gac_lung"], "o_ghep")
        assert est["mid"] >= 500_000
        assert est["low"] >= 400_000
        assert est["high"] >= est["mid"]
    finally:
        if created_id:
            obj = db.get(Listing, created_id)
            if obj:
                db.delete(obj)
                db.commit()
        db.close()


def test_upgraded_ai_insights_and_xai_price_valuation():
    from app.models import Listing
    from app.routes_public import listing_detail

    db = SessionLocal()
    try:
        active = db.query(Listing).filter(Listing.status == "active").first()
        assert active is not None
        detail = listing_detail(active.id, db=db, user=None)
        # 1. Check ai_insights structure
        assert "ai_insights" in detail
        insights = detail["ai_insights"]
        assert insights["poster_type"] in ("owner", "broker")
        assert 50 <= insights["poster_confidence"] <= 100
        assert isinstance(insights["pros"], list) and len(insights["pros"]) >= 2
        assert isinstance(insights["caveats"], list) and len(insights["caveats"]) >= 1
        assert isinstance(insights["suitability"], str) and len(insights["suitability"]) > 15

        # 2. Check XAI price_analysis structure
        pa = detail["price_analysis"]
        assert "segment_label" in pa
        assert "sample_count" in pa
        assert "factors" in pa and isinstance(pa["factors"], list) and len(pa["factors"]) >= 3
        assert pa["factors"][0]["kind"] == "base"
        assert "verdict" in pa and "label" in pa["verdict"]
        assert "model_meta" in pa["estimate"]
    finally:
        db.close()


def test_try_auto_join_group_clicks_join_and_handles_question_modal_safely():
    from app.fb_group_bot import _try_auto_join_group

    class _FakeBtn:
        def __init__(self, text: str, parent):
            self._text = text
            self._parent = parent
            self.clicked = False

        def is_visible(self, timeout=None):
            return True

        def inner_text(self, timeout=None):
            return self._text

        def click(self, timeout=None):
            self.clicked = True
            self._parent.clicked_texts.append(self._text)
            if self._parent.next_text is not None:
                self._text = self._parent.next_text

    class _FakeLocator:
        def __init__(self, buttons=None, dialogs=None):
            self._buttons = buttons or []
            self._dialogs = dialogs or []

        def count(self):
            return len(self._buttons) if self._buttons else len(self._dialogs)

        def nth(self, idx):
            return self._buttons[idx] if self._buttons else self._dialogs[idx]

        @property
        def first(self):
            return self.nth(0)

    class _FakeKeyboard:
        def __init__(self):
            self.pressed = []

        def press(self, key):
            self.pressed.append(key)

    class _FakePage:
        def __init__(self, buttons, dialogs=None, next_text=None):
            self.clicked_texts = []
            self.next_text = next_text
            self._buttons = [_FakeBtn(t, self) for t in buttons]
            self._dialogs = [_FakeBtn(d, self) for d in (dialogs or [])]
            self.keyboard = _FakeKeyboard()
            self.waits = 0

        def locator(self, selector: str):
            if "dialog" in selector:
                return _FakeLocator(dialogs=self._dialogs if self.clicked_texts else [])
            return _FakeLocator(buttons=self._buttons)

        def wait_for_timeout(self, ms: int):
            self.waits += ms

    # 1. Button "Tham gia nhóm" visible -> clicks and transitions to "Đã tham gia"
    p_join = _FakePage(["Thảo luận", "Tham gia nhóm", "Chia sẻ"], next_text="Đã tham gia")
    assert _try_auto_join_group(p_join) == "joined"
    assert p_join.clicked_texts == ["Tham gia nhóm"]

    # 2. Already joined -> does NOT click anything (must never unjoin or cancel)
    p_joined = _FakePage(["Đã tham gia", "Mời bạn bè"])
    assert _try_auto_join_group(p_joined) == "already_joined"
    assert p_joined.clicked_texts == []

    # 3. Question modal appears after Join -> dismisses via Escape cleanly without bypassing
    p_modal = _FakePage(
        ["Join group"],
        dialogs=["Trả lời câu hỏi của quản trị viên để tham gia nhóm"],
        next_text="Cancel request",
    )
    assert _try_auto_join_group(p_modal) == "pending_questions"
    assert p_modal.clicked_texts == ["Join group"]
    assert "Escape" in p_modal.keyboard.pressed


def test_is_fb_graphql_response_matches_endpoint_without_trailing_slash():
    from app.fb_group_bot import _is_fb_graphql_response

    assert _is_fb_graphql_response("https://www.facebook.com/api/graphql", 200) is True
    assert _is_fb_graphql_response("https://www.facebook.com/api/graphql/", 200) is True
    assert _is_fb_graphql_response("https://www.facebook.com/api/graphql", 403) is False
    assert _is_fb_graphql_response("https://www.facebook.com/groups/123", 200) is False


def test_chat_json_parses_markdown_fenced_json_from_openai_compatible_proxy(monkeypatch):
    import httpx
    from app import llm
    from app.config import settings

    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "mprox_test_key")
    monkeypatch.setattr(settings, "openai_base_url", "http://127.0.0.1:8090/v1")
    monkeypatch.setattr(settings, "openai_model", "muse-spark")

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": 'Dưới đây là kết quả:\n```json\n{"price": 2500000, "district": "Liên Chiểu"}\n```'
                        }
                    }
                ],
                "usage": {"total_tokens": 42},
            }

    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _FakeResp())
    out = llm.chat_json("Chỉ trả JSON", "Phòng Liên Chiểu 2tr5", task="extract")
    assert out == {"price": 2500000, "district": "Liên Chiểu"}


def test_chat_json_estimates_tokens_when_proxy_reports_zero(monkeypatch):
    import httpx
    from app import llm
    from app.config import settings
    from app.models import AIUsage

    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "mprox_test_key")
    monkeypatch.setattr(settings, "openai_base_url", "http://127.0.0.1:8090/v1")
    monkeypatch.setattr(settings, "openai_model", "muse-spark-zero-tok")

    class _ZeroUsageResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{"message": {"content": '{"price": 3000000}'}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }

    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _ZeroUsageResp())
    out = llm.chat_json("Chỉ trả JSON hợp lệ", "Cho thuê phòng Hải Châu 3 triệu", task="extract")
    assert out == {"price": 3000000}
    with SessionLocal() as db:
        row = db.query(AIUsage).filter_by(model="muse-spark-zero-tok", task="extract").one()
        assert row.calls >= 1
        assert row.tokens > 0











