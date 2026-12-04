"""AI Bot thu thập dữ liệu phòng trọ 24/7 từ các Facebook Group Đà Nẵng.

Kết hợp các kỹ thuật đã xác minh từ nghiên cứu mã nguồn mở:
- code-tieumomo/ticket-monitor: Ép URL ?sorting_setting=CHRONOLOGICAL, chuẩn hóa Cookie-Editor sang Playwright storageState,
  mở rộng 'Xem thêm' bằng chuỗi sự kiện chuột, khử trùng lặp kép (fb_post_<id> + SHA-256 content fingerprint) và phát hiện Checkpoint.
- spbotdel/facebook-group-posts-all-photos-scraper & Bwada3/uit-group-crawler: Bắt luồng GraphQL (/api/graphql/) và bóc tách
  toàn bộ ảnh thực tế độ phân giải cao (all_subattachments / pcb.<post_id>).
- Homigo Case Study: Chuẩn hóa dữ liệu tiếng Việt viết tắt và kết hợp ML CPU Classifier để loại bỏ tin tìm phòng / spam.
- Tương thích 100% Linux VPS không có GPU (Playwright Chromium Headless với --no-sandbox, --disable-dev-shm-usage).
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import random
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx

from .catalog import norm
from .config import settings
from .db import utcnow
from .pipeline import RawPost

log = logging.getLogger(__name__)

TRACKING_PARAMS = {
    "__cft__",
    "__tn__",
    "ref",
    "comment_id",
    "notif_id",
    "notif_t",
    "ref_source",
    "ref_ mechanism",
    "mibextid",
}

CHECKPOINT_PATTERNS = (
    "xac nhan danh tinh",
    "tai khoan cua ban da bi khoa",
    "tam thoi bi khoa",
    "chung toi da tam khoa tai khoan",
    "security check",
    "we locked your account",
    "confirm your identity",
    "account has been locked",
)


def ensure_chronological_group_url(url: str) -> str:
    """Bắt buộc Facebook Group hiển thị bài đăng mới nhất (CHRONOLOGICAL) thay vì bài nổi bật."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["sorting_setting"] = ["CHRONOLOGICAL"]
    new_query = urlencode(qs, doseq=True)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, ""))


def clean_facebook_url(url: str) -> str:
    """Làm sạch URL bài đăng Facebook và chuyển đổi link ảnh pcb.<post_id> về permalink bài gốc."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query, keep_blank_values=False)

    # Khôi phục post_id từ link ảnh album pcb.<post_id> (kỹ thuật từ spbotdel)
    for val in qs.get("set", []):
        m = re.search(r"pcb\.(\d+)", val)
        if m:
            return f"https://www.facebook.com/posts/{m.group(1)}/"

    clean_qs = {}
    for k, v in qs.items():
        base_key = k.split("[")[0]
        if base_key in TRACKING_PARAMS or k.startswith("__cft__") or k.startswith("__tn__"):
            continue
        clean_qs[k] = v

    new_query = urlencode(clean_qs, doseq=True)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or "www.facebook.com"
    if netloc in ("m.facebook.com", "mbasic.facebook.com", "web.facebook.com"):
        netloc = "www.facebook.com"
    return urlunparse((scheme, netloc, parsed.path, "", new_query, ""))


def extract_group_id(url: str) -> str:
    """Trích xuất Group ID (số hoặc slug) chuẩn hóa từ URL Facebook Group."""
    if not url:
        return ""
    m = re.search(r"/groups/([^/?#]+)", url.strip(), flags=re.IGNORECASE)
    if not m:
        return ""
    gid = m.group(1).strip().lower()
    return "" if gid in ("feed", "discover", "joins", "create", "category") else gid


_RENTAL_GROUP_KEYWORDS = (
    "tro",
    "phong",
    "can ho",
    "studio",
    "nha nguyen can",
    "nha tro",
    "ky tuc",
    "o ghep",
    "cho thue",
    "thue nha",
    "homestay",
    "bds",
    "bat dong san",
)


def is_rental_group_name(name: str) -> bool:
    """Nhận diện Group có liên quan tới cho thuê phòng trọ / nhà ở."""
    n = norm(name or "")
    return any(kw in n for kw in _RENTAL_GROUP_KEYWORDS)


def extract_post_id(url: str) -> str | None:
    """Trích xuất mã định danh bài đăng từ nhiều biến thể URL của Facebook."""
    if not url:
        return None
    patterns = (
        r"/posts/(\d+)",
        r"/permalink/(\d+)",
        r"pcb\.(\d+)",
        r"multi_permalinks=(\d+)",
        r"story_fbid=(\d+)",
        r"fbid=(\d+)",
    )
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def generate_content_fingerprint(author: str, text: str, group_id: str = "") -> str:
    """Tạo khóa băm SHA-256 từ tác giả + 160 ký tự đầu đã chuẩn hóa để chống trùng lặp khi đăng chéo nhiều Group."""
    norm_author = norm(author or "anonymous")
    norm_text = norm(text or "")[:160]
    norm_group = norm(group_id or "")
    payload = f"{norm_group}|{norm_author}|{norm_text}" if norm_group else f"{norm_author}|{norm_text}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"fp_{digest}"


def generate_post_id(url: str, group_id: str, author: str, text: str) -> str:
    """Khử trùng lặp 2 tầng (Dual-Key Deduplication): ưu tiên fb_post_<id>, dự phòng bằng SHA-256 fingerprint."""
    pid = extract_post_id(url)
    if pid:
        return f"fb_post_{pid}"
    return generate_content_fingerprint(author, text, group_id)


def sanitize_cookie_payload(raw_data: list | dict) -> dict:
    """Chuyển đổi Cookie xuất từ tiện ích Cookie-Editor hoặc storageState sang định dạng Playwright hợp lệ."""
    cookies_in = raw_data.get("cookies", []) if isinstance(raw_data, dict) else raw_data
    if not isinstance(cookies_in, list):
        cookies_in = []

    sanitized = []
    for c in cookies_in:
        if not isinstance(c, dict) or not c.get("name") or c.get("value") is None:
            continue
        raw_same_site = str(c.get("sameSite") or "").strip().lower()
        if raw_same_site in ("no_restriction", "none", "unspecified"):
            same_site = "None"
        elif raw_same_site == "strict":
            same_site = "Strict"
        else:
            same_site = "Lax"

        domain = str(c.get("domain") or ".facebook.com").strip()
        if domain == "facebook.com":
            domain = ".facebook.com"

        cookie_item = {
            "name": str(c["name"]),
            "value": str(c["value"]),
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "secure": bool(c.get("secure", True)),
            "httpOnly": bool(c.get("httpOnly", False)),
            "sameSite": same_site,
        }
        expires = c.get("expirationDate") or c.get("expires")
        if isinstance(expires, (int, float)) and expires > 0:
            cookie_item["expires"] = float(expires)
        sanitized.append(cookie_item)

    return {"cookies": sanitized, "origins": []}


def _parse_netscape_cookies(text: str) -> list[dict]:
    """Đọc định dạng Netscape cookies.txt (từng dòng ngăn cách bằng Tab)."""
    cookies_list: list[dict] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only = True
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _, path, secure_flag, expires_raw, name, value = parts[:7]
        name = name.strip()
        if not name:
            continue
        item: dict = {
            "name": name,
            "value": value.strip(),
            "domain": domain.strip() or ".facebook.com",
            "path": path.strip() or "/",
            "secure": secure_flag.strip().upper() == "TRUE",
            "httpOnly": http_only or name in ("xs", "datr", "fr"),
            "sameSite": "None",
        }
        try:
            exp = float(expires_raw.strip())
            if exp > 0:
                item["expires"] = exp
        except ValueError:
            pass
        cookies_list.append(item)
    return cookies_list


def parse_flexible_cookie_input(raw_input: str) -> tuple[dict, dict]:
    """Hỗ trợ JSON Cookie-Editor/storageState, Netscape cookies.txt và chuỗi Cookie header."""
    text = (raw_input or "").strip()
    if not text:
        raise ValueError("Nội dung Cookie không được để trống")

    parsed_raw: list | dict
    if text.startswith("[") or text.startswith("{"):
        try:
            parsed_raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON Cookie không hợp lệ: {exc}") from exc
    else:
        netscape_cookies = _parse_netscape_cookies(text)
        if netscape_cookies:
            parsed_raw = netscape_cookies
        else:
            # Phân tích chuỗi Cookie header: "c_user=1000...; xs=...; datr=..."
            cookies_list = []
            for part in text.replace("\n", ";").split(";"):
                part = part.strip()
                if not part or "=" not in part:
                    continue
                k, v = part.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"')
                if k:
                    cookies_list.append(
                        {
                            "name": k,
                            "value": v,
                            "domain": ".facebook.com",
                            "path": "/",
                            "secure": True,
                            "httpOnly": k in ("xs", "datr", "fr"),
                            "sameSite": "None",
                        }
                    )
            parsed_raw = cookies_list

    state = sanitize_cookie_payload(parsed_raw)
    cookies = state.get("cookies", [])
    by_name = {c["name"]: c["value"] for c in cookies}
    if "c_user" not in by_name or "xs" not in by_name:
        raise ValueError("Cookie thiếu 'c_user' hoặc 'xs' (cần đăng nhập Facebook trước khi copy Cookie)")

    meta = {
        "connected": True,
        "c_user": by_name["c_user"],
        "cookie_count": len(cookies),
    }
    return state, meta


def _cookie_file_path() -> Path:
    path_str = settings.fb_storage_state_path or "cookies/fb-auth.json"
    p = Path(path_str)
    if not p.is_absolute():
        p = Path(settings.crawler_dir).parent / path_str
    return p


def normalize_proxy_config(raw_proxy: str | None) -> tuple[dict | None, str | None, str]:
    """Chuẩn hóa Proxy từ nhiều định dạng (ip:port:user:pass, ip:port, http://user:pass@ip:port, socks5://...)."""
    raw = (raw_proxy or "").strip()
    if not raw:
        return None, None, ""

    if "://" not in raw:
        parts = raw.split(":")
        if len(parts) == 4:
            ip, port, user, pw = parts
            server = f"http://{ip}:{port}"
            return (
                {"server": server, "username": user, "password": pw},
                f"http://{user}:{pw}@{ip}:{port}",
                f"http://{user}:***@{ip}:{port}",
            )
        if len(parts) == 2:
            server = f"http://{raw}"
            return {"server": server}, server, server
        raw = f"http://{raw}"

    parsed = urlparse(raw)
    scheme = parsed.scheme or "http"
    host = parsed.hostname or ""
    if not host:
        return None, None, ""
    host_port = f"{host}:{parsed.port}" if parsed.port else host
    server = f"{scheme}://{host_port}"
    if parsed.username:
        pw = parsed.password or ""
        return (
            {"server": server, "username": parsed.username, "password": pw},
            f"{scheme}://{parsed.username}:{pw}@{host_port}",
            f"{scheme}://{parsed.username}:***@{host_port}",
        )
    return {"server": server}, server, server


def _load_accounts_pool() -> list[dict]:
    p = _cookie_file_path()
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("accounts"), list):
            return data["accounts"]
        # Tương thích ngược nếu file cũ chỉ lưu 1 storageState đơn lẻ
        state, meta = parse_flexible_cookie_input(json.dumps(data))
        return [
            {
                "id": f"acc_{meta['c_user']}",
                "label": f"FB {meta['c_user']}",
                "c_user": meta["c_user"],
                "cookie_count": meta["cookie_count"],
                "proxy_url": "",
                "proxy_display": "",
                "live_status": "unchecked",
                "live_message": "Chưa kiểm tra Live",
                "last_checked_at": None,
                "updated_at": utcnow().isoformat() + "Z",
                "usage_count": 0,
                "enabled": True,
                "storage_state": state,
            }
        ]
    except Exception as exc:
        log.warning("Không đọc được danh sách tài khoản FB (%s): %s", p, exc)
        return []


def _save_accounts_pool(accounts: list[dict]) -> None:
    p = _cookie_file_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"accounts": accounts}, ensure_ascii=False, indent=2), encoding="utf-8")


def _public_account_view(acc: dict) -> dict:
    _, _, disp = normalize_proxy_config(acc.get("proxy_url", ""))
    return {
        "id": acc["id"],
        "label": acc.get("label") or f"FB {acc['c_user']}",
        "c_user": acc["c_user"],
        "cookie_count": acc.get("cookie_count", len(acc.get("storage_state", {}).get("cookies", []))),
        "proxy_url": acc.get("proxy_url") or "",
        "proxy_display": disp or "IP trực tiếp (Không dùng Proxy)",
        "live_status": acc.get("live_status", "unchecked"),
        "live_message": acc.get("live_message", "Chưa kiểm tra"),
        "last_checked_at": acc.get("last_checked_at"),
        "updated_at": acc.get("updated_at"),
        "usage_count": acc.get("usage_count", 0),
        "enabled": acc.get("enabled", True),
    }


def get_fb_cookie_status() -> dict:
    p = _cookie_file_path()
    accounts = _load_accounts_pool()
    views = [_public_account_view(a) for a in accounts]
    live_list = [a for a in views if a["live_status"] == "live"]
    active_list = [a for a in views if a["enabled"] and a["live_status"] not in ("expired", "checkpoint")]
    primary = live_list[0] if live_list else (active_list[0] if active_list else (views[0] if views else None))
    return {
        "connected": len(active_list) > 0,
        "total_accounts": len(views),
        "live_count": len(live_list),
        "active_count": len(active_list),
        "c_user": primary["c_user"] if primary else None,
        "cookie_count": primary["cookie_count"] if primary else 0,
        "updated_at": primary["updated_at"] if primary else None,
        "path": str(p),
        "accounts": views,
    }


def _request_fb_profile_check(acc: dict):
    _, httpx_proxy, _ = normalize_proxy_config(acc.get("proxy_url", ""))
    cookies = {c["name"]: c["value"] for c in acc.get("storage_state", {}).get("cookies", [])}
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    }
    client_kwargs: dict = {"follow_redirects": True, "timeout": 12.0, "headers": headers, "cookies": cookies}
    if httpx_proxy:
        client_kwargs["proxy"] = httpx_proxy
    with httpx.Client(**client_kwargs) as client:
        return client.get("https://www.facebook.com/me")


def _evaluate_account_live(acc: dict) -> None:
    now_iso = utcnow().isoformat() + "Z"
    acc["last_checked_at"] = now_iso
    try:
        resp = _request_fb_profile_check(acc)
        url_low = str(resp.url).lower()
        body_text = resp.text or ""
        body_low = body_text.lower()
        set_cookie_low = str(resp.headers.get("set-cookie", "")).lower()

        if "/checkpoint" in url_low or any(pat in norm(body_text[:2500]) for pat in CHECKPOINT_PATTERNS):
            acc["live_status"] = "checkpoint"
            acc["live_message"] = "Tài khoản dính Checkpoint / Tạm khóa"
        elif "/login" in url_low or 'id="login_form"' in body_low or "c_user=deleted" in set_cookie_low:
            acc["live_status"] = "expired"
            acc["live_message"] = "Cookie DIE / Đã hết hạn đăng nhập"
        elif resp.status_code == 200 and (
            "logout.php" in body_low
            or "mbasic_logout_button" in body_low
            or acc["c_user"] in body_text
            or "/profile.php" in url_low
            or "dtsginitialdata" in body_low
            or "fb_dtsg" in body_low
        ):
            acc["live_status"] = "live"
            acc["live_message"] = "Cookie LIVE · Hoạt động tốt"
        else:
            acc["live_status"] = "expired"
            acc["live_message"] = f"Phiên không hợp lệ (URL: {url_low[:45]})"
    except Exception as exc:
        acc["live_status"] = "error"
        acc["live_message"] = f"Lỗi kết nối / Proxy: {str(exc)[:80]}"


def check_fb_account_live(account_id: str | None = None) -> dict:
    """Kiểm tra trạng thái LIVE / DIE / CHECKPOINT thực tế của 1 hoặc toàn bộ tài khoản trong Pool."""
    accounts = _load_accounts_pool()
    for acc in accounts:
        if account_id is None or acc["id"] == account_id or acc["c_user"] == account_id:
            _evaluate_account_live(acc)
    _save_accounts_pool(accounts)
    return get_fb_cookie_status()


def save_fb_cookie(
    raw_input: str,
    label: str = "",
    proxy_url: str = "",
    check_live: bool = True,
    replace_account_id: str | None = None,
    clear_proxy: bool = False,
) -> dict:
    """Thêm hoặc cập nhật tài khoản Facebook Cookie kèm Proxy riêng vào Pool đa tài khoản."""
    state, meta = parse_flexible_cookie_input(raw_input)
    accounts = _load_accounts_pool()
    acc_id = f"acc_{meta['c_user']}"
    now_iso = utcnow().isoformat() + "Z"

    existing = next((a for a in accounts if a["id"] == acc_id), None)
    replaced = next((a for a in accounts if replace_account_id and a["id"] == replace_account_id), None)
    base_acc = existing or replaced

    raw_proxy = (proxy_url or "").strip()
    if raw_proxy:
        _, _, proxy_disp = normalize_proxy_config(raw_proxy)
        final_proxy_url = raw_proxy
    elif clear_proxy:
        final_proxy_url = ""
        _, _, proxy_disp = normalize_proxy_config("")
    elif base_acc and base_acc.get("proxy_url"):
        final_proxy_url = str(base_acc.get("proxy_url") or "")
        _, _, proxy_disp = normalize_proxy_config(final_proxy_url)
    else:
        final_proxy_url = ""
        _, _, proxy_disp = normalize_proxy_config("")

    clean_label = label.strip() or (base_acc.get("label") if base_acc else "") or f"FB {meta['c_user']}"
    acc_entry = {
        "id": acc_id,
        "label": clean_label,
        "c_user": meta["c_user"],
        "cookie_count": meta["cookie_count"],
        "proxy_url": final_proxy_url,
        "proxy_display": proxy_disp,
        "live_status": existing.get("live_status", "unchecked") if existing else "unchecked",
        "live_message": existing.get("live_message", "Chưa kiểm tra Live") if existing else "Chưa kiểm tra Live",
        "last_checked_at": existing.get("last_checked_at") if existing else None,
        "updated_at": now_iso,
        "usage_count": existing.get("usage_count", 0) if existing else 0,
        "enabled": True,
        "storage_state": state,
    }
    if check_live:
        _evaluate_account_live(acc_entry)

    if existing:
        idx = accounts.index(existing)
        accounts[idx] = acc_entry
        if replaced and replaced["id"] != acc_id and replaced in accounts:
            accounts.remove(replaced)
    elif replaced:
        idx = accounts.index(replaced)
        accounts[idx] = acc_entry
    else:
        accounts.append(acc_entry)

    _save_accounts_pool(accounts)
    return get_fb_cookie_status()


def update_fb_account_proxy(
    account_id: str,
    proxy_url: str = "",
    clear_proxy: bool = False,
    check_live: bool = True,
) -> dict:
    """Cập nhật hoặc gỡ bỏ Proxy cho một tài khoản Facebook đang lưu mà không làm mất Cookie."""
    accounts = _load_accounts_pool()
    acc = next((a for a in accounts if a["id"] == account_id or a["c_user"] == account_id), None)
    if acc is None:
        raise ValueError(f"Không tìm thấy tài khoản Facebook {account_id}")

    raw_proxy = (proxy_url or "").strip()
    if clear_proxy or not raw_proxy:
        acc["proxy_url"] = ""
        acc["proxy_display"] = "IP trực tiếp (Không dùng Proxy)"
    else:
        _, _, disp = normalize_proxy_config(raw_proxy)
        acc["proxy_url"] = raw_proxy
        acc["proxy_display"] = disp

    acc["updated_at"] = utcnow().isoformat() + "Z"
    if check_live:
        _evaluate_account_live(acc)
    _save_accounts_pool(accounts)
    return get_fb_cookie_status()


def delete_fb_account(account_id: str) -> dict:
    accounts = [a for a in _load_accounts_pool() if a["id"] != account_id and a["c_user"] != account_id]
    _save_accounts_pool(accounts)
    return get_fb_cookie_status()


def clear_fb_cookie() -> dict:
    p = _cookie_file_path()
    if p.is_file():
        p.unlink()
    return get_fb_cookie_status()


def select_next_fb_account(group_url: str | None = None, db=None) -> dict | None:
    """Xoay vòng chọn tài khoản khả dụng, ưu tiên nick đã tham gia đúng Group trước."""
    accounts = _load_accounts_pool()
    eligible = [
        a
        for a in accounts
        if a.get("enabled", True) and a.get("live_status") not in ("expired", "checkpoint")
    ]
    if not eligible:
        return None
    pool = eligible
    if group_url and db is not None:
        gid = extract_group_id(group_url)
        if gid:
            from .models import FbAccountGroup

            joined_c_users = {
                row.account_c_user
                for row in db.query(FbAccountGroup)
                .filter_by(group_id=gid, membership_status="joined")
                .all()
            }
            joined_eligible = [a for a in eligible if a.get("c_user") in joined_c_users]
            if joined_eligible:
                pool = joined_eligible
    chosen = min(pool, key=lambda a: a.get("usage_count", 0))
    chosen["usage_count"] = chosen.get("usage_count", 0) + 1
    _save_accounts_pool(accounts)
    return chosen


def _fetch_joined_groups_with_playwright(acc: dict) -> list[dict]:
    """Dùng Cookie LIVE mở trang /groups/joins/ thu toàn bộ nhóm tài khoản đã tham gia."""
    from playwright.sync_api import sync_playwright

    pw_proxy, _, _ = normalize_proxy_config(acc.get("proxy_url") or settings.fb_proxy_url)
    launch_kwargs: dict = {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
        ],
    }
    if pw_proxy:
        launch_kwargs["proxy"] = pw_proxy

    found: dict[str, dict] = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**launch_kwargs)
        try:
            ctx = browser.new_context(
                storage_state=acc.get("storage_state"),
                locale="vi-VN",
                viewport={"width": 1366, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = ctx.new_page()
            page.goto("https://www.facebook.com/groups/joins/", wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(2000)

            body_preview = page.inner_text("body")[:1500] if page.locator("body").count() else ""
            if is_checkpoint_or_login_wall(page.url, page.title(), body_preview):
                status_code = "checkpoint" if "/checkpoint" in (page.url or "").lower() else "expired"
                _mark_account_status_in_pool(acc["id"], status_code, "Cookie hết hạn / Checkpoint khi quét DS nhóm")
                raise RuntimeError("Cookie đã hết hạn hoặc dính Checkpoint khi lấy danh sách nhóm.")

            stale_scrolls = 0
            for _ in range(8):
                before = len(found)
                rows = page.evaluate(
                    """() => {
                        const out = [];
                        for (const a of document.querySelectorAll('a[href*="/groups/"]')) {
                            const href = a.href || '';
                            const m = href.match(/\\/groups\\/([^/?#]+)/i);
                            if (!m) continue;
                            const gid = m[1].toLowerCase();
                            if (['feed', 'discover', 'joins', 'create', 'category', 'notifications'].includes(gid)) continue;
                            const label = (a.innerText || a.getAttribute('aria-label') || '').trim().split('\\n')[0].trim();
                            if (!label || label.length < 3 || /^\\d+/.test(label)) continue;
                            out.push({ group_id: gid, group_name: label.slice(0, 240), group_url: `https://www.facebook.com/groups/${m[1]}/` });
                        }
                        return out;
                    }"""
                )
                for row in rows or []:
                    gid = row["group_id"]
                    if gid not in found:
                        found[gid] = {**row, "group_privacy": "unknown"}
                page.evaluate("window.scrollBy(0, 1400)")
                page.wait_for_timeout(1200)
                stale_scrolls = stale_scrolls + 1 if len(found) == before else 0
                if stale_scrolls >= 3:
                    break
        finally:
            try:
                browser.close()
            except Exception:
                pass
    return list(found.values())


def sync_account_joined_groups(db, account_id: str, *, auto_add_rental_sources: bool = True) -> dict:
    """Quét toàn bộ Group mà nick FB đã tham gia và tự động bổ sung nguồn phòng trọ mới vào CrawlSource."""
    from .models import CrawlSource, FbAccountGroup

    accounts = _load_accounts_pool()
    target = next((a for a in accounts if a.get("id") == account_id or a.get("c_user") == account_id), None)
    if not target:
        raise ValueError("Không tìm thấy tài khoản Cookie Facebook.")
    if target.get("live_status") in ("expired", "checkpoint"):
        raise ValueError("Cookie hiện đang DIE/Checkpoint; vui lòng kiểm tra hoặc cập nhật lại Cookie LIVE trước.")

    discovered = _fetch_joined_groups_with_playwright(target)
    all_fb_sources = (
        db.query(CrawlSource)
        .filter(CrawlSource.start_url.ilike("%facebook.com/groups/%"))
        .all()
    )
    source_by_gid = {extract_group_id(s.start_url): s for s in all_fb_sources if extract_group_id(s.start_url)}

    c_user = str(target["c_user"])
    now = utcnow()
    auto_added_sources = 0
    linked_existing = 0

    for item in discovered:
        gid = extract_group_id(item.get("group_url") or "") or (item.get("group_id") or "").lower()
        if not gid:
            continue
        gname = (item.get("group_name") or f"Group {gid}").strip()[:255]
        gurl = (item.get("group_url") or f"https://www.facebook.com/groups/{gid}/").split("?")[0]
        gpriv = (item.get("group_privacy") or "unknown")[:20]
        matched_src = source_by_gid.get(gid)
        rental_rel = is_rental_group_name(gname)

        row = db.query(FbAccountGroup).filter_by(account_c_user=c_user, group_id=gid).first()
        if row is None:
            row = FbAccountGroup(
                account_c_user=c_user,
                group_id=gid,
                origin_type="system_preset" if matched_src else "account_discovered",
            )
            db.add(row)

        row.group_name = gname
        row.group_url = gurl
        row.group_privacy = gpriv
        row.is_rental_relevant = rental_rel or (matched_src is not None)
        row.membership_status = "joined"
        row.synced_at = now

        if matched_src is not None:
            row.source_id = matched_src.id
            if not row.origin_type:
                row.origin_type = "system_preset"
            linked_existing += 1
        elif auto_add_rental_sources and rental_rel:
            new_src = CrawlSource(
                name=f"AI Bot · FB {gname[:85]}",
                kind="playwright",
                spider="generic",
                connector_type="fb_group",
                integration_status="ready",
                start_url=gurl,
                frequency_minutes=120,
                rate_limit="1 phiên / nhóm · giãn cách an toàn",
                max_pages=3,
                enabled=True,
                status="ok",
                approved_at=now,
                config={
                    "terms_checked": True,
                    "origin": "account_discovered",
                    "owner_c_user": c_user,
                },
            )
            db.add(new_src)
            db.flush()
            source_by_gid[gid] = new_src
            row.source_id = new_src.id
            row.origin_type = "account_discovered"
            auto_added_sources += 1

    db.commit()
    return {
        "account_id": target["id"],
        "c_user": c_user,
        "synced_count": len(discovered),
        "linked_existing": linked_existing,
        "auto_added_sources": auto_added_sources,
    }


def _mark_account_status_in_pool(account_id: str, live_status: str, live_message: str) -> None:
    accounts = _load_accounts_pool()
    for a in accounts:
        if a["id"] == account_id:
            a["live_status"] = live_status
            a["live_message"] = live_message
            a["last_checked_at"] = utcnow().isoformat() + "Z"
            break
    _save_accounts_pool(accounts)


def is_checkpoint_or_login_wall(url: str, title: str, body_text: str) -> bool:
    """Phát hiện trang khóa tài khoản (Checkpoint) hoặc tường đăng nhập bắt buộc để dừng phiên an toàn."""
    u = (url or "").lower()
    if "/checkpoint/" in u or "/login.php" in u or "/recover/initiate" in u:
        return True
    combined = norm(f"{title or ''} {body_text or ''}")
    return any(pat in combined for pat in CHECKPOINT_PATTERNS)


def _is_valid_room_image_url(uri: str) -> bool:
    if not uri or not uri.startswith("http"):
        return False
    low = uri.lower()
    if any(skip in low for skip in ("emoji.php", "rsrc.php", "static.xx.fbcdn", "p50x50", "s50x50", "p32x32", "p40x40")):
        return False
    return True


def _collect_images_from_attachments(obj: object, out: list[str]) -> None:
    if isinstance(obj, dict):
        # Trích xuất trực tiếp từ media.image.uri hoặc photo_image.uri
        media = obj.get("media")
        if isinstance(media, dict):
            for img_key in ("image", "photo_image", "viewer_image"):
                img_obj = media.get(img_key)
                if isinstance(img_obj, dict) and isinstance(img_obj.get("uri"), str):
                    uri = img_obj["uri"]
                    if _is_valid_room_image_url(uri) and uri not in out:
                        out.append(uri)
        for k, v in obj.items():
            if k in ("actors", "author", "feedback", "comment_rendering_instance"):
                continue
            _collect_images_from_attachments(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_images_from_attachments(item, out)


def _extract_story_nodes(obj: object, stories: list[dict]) -> None:
    if isinstance(obj, dict):
        if ("post_id" in obj and ("message" in obj or "attachments" in obj or "comet_sections" in obj)):
            stories.append(obj)
            return
        for v in obj.values():
            _extract_story_nodes(v, stories)
    elif isinstance(obj, list):
        for item in obj:
            _extract_story_nodes(item, stories)


def parse_graphql_feed_payload(raw_text: str, group_url: str = "") -> list[dict]:
    """Bóc tách danh sách bài đăng và toàn bộ hình ảnh từ phản hồi /api/graphql/ của Facebook Group."""
    if not raw_text:
        return []
    cleaned = raw_text.strip()
    if cleaned.startswith("for (;;);"):
        cleaned = cleaned[len("for (;;);"):].strip()

    stories: list[dict] = []
    for line in cleaned.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
            _extract_story_nodes(data, stories)
        except json.JSONDecodeError:
            continue

    if not stories:
        try:
            data = json.loads(cleaned)
            _extract_story_nodes(data, stories)
        except json.JSONDecodeError:
            pass

    results: list[dict] = []
    seen_ids: set[str] = set()
    base_group = (group_url or "https://www.facebook.com").rstrip("/")
    if "?" in base_group:
        base_group = base_group.split("?")[0].rstrip("/")

    for node in stories:
        pid = str(node.get("post_id") or "").strip()
        msg_obj = node.get("message")
        text = ""
        if isinstance(msg_obj, dict):
            text = str(msg_obj.get("text") or "").strip()
        if not text:
            # Thử tìm trong comet_sections
            comet = node.get("comet_sections")
            if isinstance(comet, dict):
                text = str(
                    comet.get("content", {})
                    .get("story", {})
                    .get("message", {})
                    .get("text")
                    or ""
                ).strip()
        if not text:
            continue

        actors = node.get("actors")
        author = "Thành viên nhóm"
        if isinstance(actors, list) and actors and isinstance(actors[0], dict):
            author = str(actors[0].get("name") or author)

        images: list[str] = []
        _collect_images_from_attachments(node.get("attachments") or node.get("comet_sections"), images)

        post_url = f"{base_group}/posts/{pid}/" if pid else base_group
        full_pid = generate_post_id(post_url, base_group, author, text)
        if full_pid in seen_ids:
            continue
        seen_ids.add(full_pid)

        ts = node.get("creation_time")
        posted_at = (
            datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(tzinfo=None)
            if isinstance(ts, (int, float)) and ts > 0
            else utcnow()
        )

        results.append(
            {
                "post_id": full_pid,
                "url": clean_facebook_url(post_url),
                "author": author,
                "text": text,
                "images": images,
                "posted_at": posted_at,
                "fingerprint": generate_content_fingerprint(author, text, base_group),
            }
        )

    return results


_LOCAL_FB_SEMAPHORE = threading.Semaphore(2)


def parse_fb_vn_timestamp(raw: str | None, *, now: datetime | None = None) -> datetime | None:
    """Phân tích chuỗi thời gian bài viết Facebook tiếng Việt hoặc ISO sang naive UTC datetime."""
    if not raw:
        return None
    text = " ".join(str(raw).split()).strip()
    if not text:
        return None
    ref = now.replace(tzinfo=None) if (now and now.tzinfo is None) else (
        now.astimezone(timezone.utc).replace(tzinfo=None) if now else utcnow()
    )

    low = text.lower()
    if "vừa xong" in low or "vua xong" in low or "just now" in low:
        return ref
    if m := re.search(r"(\d+)\s*(?:phút|min|mins|minute|minutes)\s*(?:trước|ago)?", low):
        if "trước" in low or "ago" in low or low.endswith("phút"):
            return ref - timedelta(minutes=int(m.group(1)))
    if m := re.search(r"(\d+)\s*(?:giờ|tiếng|hr|hrs|hour|hours)\s*(?:trước|ago)?", low):
        if "trước" in low or "ago" in low or low.endswith("giờ"):
            return ref - timedelta(hours=int(m.group(1)))
    if m := re.search(r"(\d+)\s*(?:ngày|day|days)\s*(?:trước|ago)", low):
        return ref - timedelta(days=int(m.group(1)))
    if m := re.search(r"(\d+)\s*(?:tuần|week|weeks)\s*(?:trước|ago)", low):
        return ref - timedelta(days=7 * int(m.group(1)))
    if m := re.search(r"(\d+)\s*(?:tháng|month|months)\s*(?:trước|ago)", low):
        return ref - timedelta(days=30 * int(m.group(1)))

    if "hôm qua" in low or "yesterday" in low:
        base = ref - timedelta(days=1)
        if hm := re.search(r"(\d{1,2}):(\d{2})", low):
            return base.replace(hour=int(hm.group(1)), minute=int(hm.group(2)), second=0, microsecond=0)
        return base

    if "hôm nay" in low or "today" in low:
        if hm := re.search(r"(\d{1,2}):(\d{2})", low):
            return ref.replace(hour=int(hm.group(1)), minute=int(hm.group(2)), second=0, microsecond=0)
        return ref

    # Ví dụ: "Thứ Sáu, 13 Tháng 11, 2026 lúc 08:08" hoặc "13 tháng 11 lúc 08:08"
    if m := re.search(r"(\d{1,2})\s+tháng\s+(\d{1,2})(?:,?\s*(\d{4}))?(?:\s*(?:lúc|at)?\s*(\d{1,2}):(\d{2}))?", low):
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3) or ref.year)
        hour, minute = int(m.group(4) or 0), int(m.group(5) or 0)
        try:
            return datetime(year, month, day, hour, minute)
        except ValueError:
            pass

    if m := re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hm = re.search(r"(\d{1,2}):(\d{2})", text)
        hour, minute = (int(hm.group(1)), int(hm.group(2))) if hm else (0, 0)
        try:
            return datetime(year, month, day, hour, minute)
        except ValueError:
            pass

    return None


def extract_posts_from_relay_scripts(scripts: list[str], group_url: str = "") -> list[dict]:
    """Bóc tách bài viết từ các thẻ <script type='application/json'> Relay SSR của Facebook."""
    collected: list[dict] = []
    seen: set[str] = set()
    for raw in scripts:
        if not raw or ("post_id" not in raw and "group_feed" not in raw and "comet_sections" not in raw):
            continue
        for item in parse_graphql_feed_payload(raw, group_url=group_url):
            pid = item.get("post_id")
            fp = item.get("fingerprint")
            if pid in seen or fp in seen:
                continue
            if pid:
                seen.add(pid)
            if fp:
                seen.add(fp)
            collected.append(item)
    return collected


@contextmanager
def _fb_concurrency_slot(limit: int = 1, wait_timeout_s: float = 180.0):
    """Giới hạn nghiêm ngặt số phiên Chromium chạy song song (mặc định 1 phiên toàn hệ thống) qua Redis."""
    redis_client = None
    claimed_key = None
    token = uuid.uuid4().hex

    if settings.redis_url:
        try:
            import redis

            redis_client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1.5, socket_timeout=1.5)
            redis_client.ping()
            deadline = time.monotonic() + wait_timeout_s
            while time.monotonic() < deadline:
                for slot in range(max(1, limit)):
                    key = f"phongoi:fb_pw_slot:{slot}"
                    if redis_client.set(key, token, nx=True, ex=180):
                        claimed_key = key
                        break
                if claimed_key:
                    break
                time.sleep(1.0)
        except Exception:
            redis_client = None

    if redis_client is not None and not claimed_key:
        raise RuntimeError("Hàng đợi phiên quét Facebook đang bận; tự dời sang lượt kế tiếp để bảo vệ Cookie.")

    if claimed_key:
        try:
            yield
        finally:
            try:
                if redis_client and redis_client.get(claimed_key) == token.encode():
                    redis_client.delete(claimed_key)
            except Exception:
                pass
    else:
        with _LOCAL_FB_SEMAPHORE:
            yield


def _wait_fb_account_cooldown(account_c_user: str | None, cooldown_seconds: float = 35.0) -> None:
    """Giãn cách tối thiểu giữa hai lần mở group liên tiếp trên cùng một nick Facebook."""
    if not account_c_user or not settings.redis_url:
        return
    try:
        import redis

        client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1.5, socket_timeout=1.5)
        key = f"phongoi:fb_acc_cooldown:{account_c_user}"
        ttl = client.ttl(key)
        if ttl and ttl > 0:
            time.sleep(min(float(ttl), cooldown_seconds) + random.uniform(1.5, 4.0))
        client.set(key, "1", ex=max(10, int(cooldown_seconds + random.randint(2, 8))))
    except Exception:
        return


def _is_fresh_fb_post(posted_at: datetime | None) -> bool:
    if posted_at is None:
        return True
    dt = posted_at.replace(tzinfo=None) if posted_at.tzinfo is None else posted_at.astimezone(timezone.utc).replace(tzinfo=None)
    return (utcnow() - dt) <= timedelta(days=settings.max_post_age_days)


def _merge_fb_items(target: list[dict], seen_keys: set[str], candidates: list[dict]) -> int:
    added = 0
    for it in candidates:
        pid = it.get("post_id")
        fp = it.get("fingerprint")
        if (pid and pid in seen_keys) or (fp and fp in seen_keys):
            continue
        if not _is_fresh_fb_post(it.get("posted_at")):
            continue
        if pid:
            seen_keys.add(pid)
        if fp:
            seen_keys.add(fp)
        target.append(it)
        added += 1
    return added


_AUTO_JOIN_LABELS = {"tham gia nhóm", "join group"}
_ALREADY_JOINED_LABELS = {"đã tham gia", "joined"}
_PENDING_JOIN_LABELS = {"hủy yêu cầu", "cancel request", "đang chờ", "pending"}
_QUESTION_MODAL_TOKENS = ("câu hỏi", "trả lời", "question", "answer", "quy tắc nhóm", "group rules")


def _try_auto_join_group(page, group_url: str = "", account: dict | None = None) -> str:
    """Tự động nhấn 'Tham gia nhóm' / 'Join group' nếu tài khoản chưa tham gia group."""
    try:
        btn_loc = page.locator('button, [role="button"], a[role="button"]')
        total = min(int(btn_loc.count()), 45)
    except Exception:
        return "none"

    found_state = "none"
    for idx in range(total):
        try:
            btn = btn_loc.nth(idx)
            if not btn.is_visible(timeout=400):
                continue
            raw_text = (btn.inner_text(timeout=400) or "").strip()
            if not raw_text and hasattr(btn, "get_attribute"):
                raw_text = (btn.get_attribute("aria-label") or "").strip()
            label = " ".join(raw_text.split()).lower()
            if not label:
                continue

            if label in _ALREADY_JOINED_LABELS:
                found_state = "already_joined"
                continue
            if label in _PENDING_JOIN_LABELS:
                found_state = "requested"
                continue

            if label in _AUTO_JOIN_LABELS:
                btn.click(timeout=5000)
                page.wait_for_timeout(2000)
                # Nếu hiện hộp thoại câu hỏi kiểm duyệt -> đóng an toàn bằng Escape, không tự trả lời/bypass
                try:
                    dialogs = page.locator('[role="dialog"]')
                    d_count = min(int(dialogs.count()), 5)
                    for d_idx in range(d_count):
                        dlg = dialogs.nth(d_idx)
                        if not dlg.is_visible(timeout=300):
                            continue
                        d_text = " ".join((dlg.inner_text(timeout=500) or "").split()).lower()
                        if any(tok in d_text for tok in _QUESTION_MODAL_TOKENS):
                            try:
                                page.keyboard.press("Escape")
                                page.wait_for_timeout(500)
                            except Exception:
                                pass
                            log.info(
                                "FB Bot (%s): group %s yêu cầu trả lời câu hỏi, đã đóng modal an toàn.",
                                (account or {}).get("id", "unknown"),
                                group_url,
                            )
                            return "pending_questions"
                except Exception:
                    pass

                try:
                    after_text = " ".join((btn.inner_text(timeout=400) or "").split()).lower()
                    if after_text in _PENDING_JOIN_LABELS:
                        return "requested"
                except Exception:
                    pass
                return "joined"
        except Exception:
            continue
    return found_state


def _is_fb_graphql_response(url: str, status: int) -> bool:
    """Facebook trả feed qua /api/graphql (thường không có dấu / ở cuối)."""
    return "/api/graphql" in (url or "") and status == 200


def _scrape_fb_session(
    pw,
    group_url: str,
    *,
    account: dict | None,
    max_posts: int,
    allow_auto_join: bool = False,
    known_post_ids: set[str] | None = None,
) -> tuple[list[dict], str | None]:
    """Chạy 1 phiên Playwright Headless theo Cookie Pool hoặc Chế độ Công khai (Guest) với bộ bóc 3 tầng."""
    target_url = ensure_chronological_group_url(group_url)
    collected: list[dict] = []
    seen_keys: set[str] = set()
    pw_proxy = None
    ctx_kwargs: dict = {
        "viewport": {"width": 1366, "height": 900},
        "locale": "vi-VN",
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
    }
    if account:
        ctx_kwargs["storage_state"] = account.get("storage_state")
        pw_proxy, _, _ = normalize_proxy_config(account.get("proxy_url") or settings.fb_proxy_url)
    elif settings.fb_proxy_url:
        pw_proxy, _, _ = normalize_proxy_config(settings.fb_proxy_url)

    launch_kwargs: dict = {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
        ],
    }
    if pw_proxy:
        launch_kwargs["proxy"] = pw_proxy

    browser = pw.chromium.launch(**launch_kwargs)
    try:
        context = browser.new_context(**ctx_kwargs)
        page = context.new_page()

        def _on_response(resp) -> None:
            if _is_fb_graphql_response(getattr(resp, "url", ""), getattr(resp, "status", 0)):
                try:
                    _merge_fb_items(collected, seen_keys, parse_graphql_feed_payload(resp.text(), group_url=group_url))
                except Exception:
                    pass

        page.on("response", _on_response)
        page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(1800)

        if account is not None and allow_auto_join:
            join_state = _try_auto_join_group(page, group_url, account)
            if join_state == "joined":
                log.info("FB Bot (%s): tự động ấn %s -> joined, tải lại feed đầy đủ", account.get("id"), group_url)
                page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1800)
            elif join_state == "requested":
                log.info("FB Bot (%s): tự động ấn %s -> %s", account.get("id"), group_url, join_state)
                page.wait_for_timeout(1200)

        if account is None:
            # Chế độ Guest Public: đóng popup đăng nhập che màn hình (nhấn Escape + nút Đóng)
            try:
                page.keyboard.press("Escape")
                page.evaluate(
                    """() => {
                        for (const btn of document.querySelectorAll('[aria-label="Close"], [aria-label="Đóng"]')) {
                            if (btn && btn.offsetParent !== null) btn.click();
                        }
                    }"""
                )
            except Exception:
                pass
            page.wait_for_timeout(800)

        # Tầng 1+2: Bóc tách ngay dữ liệu Relay SSR trong <script type="application/json">
        try:
            scripts = page.locator('script[type="application/json"]').all_inner_texts()
            _merge_fb_items(collected, seen_keys, extract_posts_from_relay_scripts(scripts, group_url=group_url))
        except Exception:
            pass

        body_preview = page.inner_text("body")[:1800] if page.locator("body").count() else ""
        if account is not None and is_checkpoint_or_login_wall(page.url, page.title(), body_preview):
            status_code = "checkpoint" if "/checkpoint" in (page.url or "").lower() else "expired"
            _mark_account_status_in_pool(account["id"], status_code, "Phát hiện Checkpoint / Hết hạn khi quét Group")
            return [], "checkpoint_or_expired"

        # Kiểm tra nhóm riêng tư hoặc tường đăng nhập cứng khi Guest không lấy được bài nào
        low_url = (page.url or "").lower()
        low_body = body_preview.lower()
        if (
            account is None
            and not collected
            and (
                "/login" in low_url
                or "/checkpoint" in low_url
                or "bạn phải đăng nhập" in low_body
                or "log in to continue" in low_body
                or "this content isn't available" in low_body
                or "nội dung này hiện không hiển thị" in low_body
            )
        ):
            return [], "Nhóm riêng tư hoặc bị tường đăng nhập Facebook; cần gắn Cookie LIVE có quyền truy cập."

        # Cuộn nhẹ nhàng theo hành vi người thật để nạp GraphQL feed & bài đăng mới (dừng sớm khi gặp bài đã quét)
        scroll_rounds = min(10, max(3, (max_posts + 4) // 5))
        empty_streak = 0
        for _ in range(scroll_rounds):
            if len(collected) >= max_posts:
                break
            prev_len = len(collected)
            try:
                page.evaluate(
                    """() => {
                        const btns = Array.from(document.querySelectorAll('div[role="button"]'));
                        for (const b of btns) {
                            const t = (b.innerText || '').trim();
                            if (t === 'Xem thêm' || t === 'See more') {
                                b.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                                b.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                                b.click();
                            }
                        }
                        window.scrollBy(0, 1500);
                    }"""
                )
            except Exception:
                pass
            page.wait_for_timeout(random.randint(2100, 3400))
            if known_post_ids and len(collected) > prev_len:
                new_slice = collected[prev_len:]
                if len(new_slice) >= 2 and all(it.get("post_id") in known_post_ids for it in new_slice):
                    log.debug("FB Bot: chạm mốc bài đã theo dõi (%s bài liên tiếp đã thấy), dừng cuộn sớm.", len(new_slice))
                    break
            empty_streak = empty_streak + 1 if len(collected) == prev_len else 0
            if empty_streak >= 3:
                break

        # Tầng 3: Bóc tách DOM [role="feed"] > div, div[role="article"] để lấy thêm bài viết & thời gian VN
        if len(collected) < max_posts:
            try:
                dom_posts = page.evaluate(
                    """() => {
                        const articles = Array.from(document.querySelectorAll('[role="feed"] > div, div[role="article"]'));
                        const out = [];
                        for (const el of articles) {
                            const text = (el.innerText || '').trim();
                            if (text.length < 50) continue;
                            const links = Array.from(el.querySelectorAll('a[href*="/posts/"], a[href*="/permalink/"], a[href*="pcb."]'))
                                .map(a => a.href)
                                .filter(Boolean);
                            const tsCandidates = Array.from(el.querySelectorAll('a[href*="/posts/"], a[href*="/permalink/"], abbr, span[aria-label]'))
                                .map(n => (n.getAttribute('aria-label') || n.innerText || '').trim())
                                .filter(Boolean);
                            const imgs = Array.from(el.querySelectorAll('img[src*="fbcdn.net"], img[src*="scontent"]'))
                                .filter(img => (img.naturalWidth || img.width || 200) >= 120)
                                .map(img => img.src);
                            out.push({ url: links[0] || '', text, ts_raw: tsCandidates[0] || '', images: Array.from(new Set(imgs)) });
                        }
                        return out;
                    }"""
                )
                base_grp = (group_url or "https://www.facebook.com/groups/trodanang").split("?")[0].rstrip("/")
                dom_items: list[dict] = []
                for dp in dom_posts or []:
                    clean_u = clean_facebook_url(dp.get("url") or base_grp)
                    posted_at = parse_fb_vn_timestamp(dp.get("ts_raw")) or utcnow()
                    dom_items.append(
                        {
                            "post_id": generate_post_id(clean_u, base_grp, "Thành viên", dp["text"]),
                            "url": clean_u,
                            "author": "Thành viên nhóm",
                            "text": dp["text"],
                            "images": [u for u in dp.get("images", []) if _is_valid_room_image_url(u)],
                            "posted_at": posted_at,
                            "fingerprint": generate_content_fingerprint("Thành viên", dp["text"], base_grp),
                        }
                    )
                _merge_fb_items(collected, seen_keys, dom_items)
            except Exception:
                pass
    finally:
        try:
            browser.close()
        except Exception:
            pass

    return collected, None


def fetch_fb_group_posts_with_meta(
    group_url: str,
    source_name: str,
    max_posts: int = 60,
    *,
    db=None,
    known_post_ids: set[str] | None = None,
    allow_auto_join: bool = False,
) -> tuple[list[RawPost], dict]:
    """Thu thập bài đăng thật từ Facebook Group Đà Nẵng kèm metadata tài khoản thực thi."""
    from playwright.sync_api import sync_playwright

    collected: list[dict] = []
    last_err: str | None = None
    try:
        selected_acc = select_next_fb_account(group_url=group_url, db=db)
    except TypeError:
        selected_acc = select_next_fb_account()
    used_account_c_user: str | None = None
    used_account_id: str | None = None

    with _fb_concurrency_slot(limit=1, wait_timeout_s=180.0):
        if selected_acc:
            _wait_fb_account_cooldown(selected_acc.get("c_user"))
        with sync_playwright() as pw:
            if selected_acc:
                try:
                    collected, last_err = _scrape_fb_session(
                        pw,
                        group_url,
                        account=selected_acc,
                        max_posts=max_posts,
                        allow_auto_join=allow_auto_join,
                        known_post_ids=known_post_ids,
                    )
                    if collected or not last_err:
                        used_account_c_user = selected_acc.get("c_user")
                        used_account_id = selected_acc.get("id")
                except Exception as exc:
                    last_err = f"Lỗi phiên Cookie FB: {str(exc)[:180]}"
                    log.warning("Playwright FB Cookie mode error (%s), fallback Guest Public Mode.", exc)

            if not collected:
                try:
                    guest_items, guest_err = _scrape_fb_session(
                        pw,
                        group_url,
                        account=None,
                        max_posts=max_posts,
                        allow_auto_join=False,
                        known_post_ids=known_post_ids,
                    )
                    if guest_items:
                        collected = guest_items
                        last_err = None
                        used_account_c_user = None
                        used_account_id = None
                    elif guest_err:
                        last_err = guest_err
                except Exception as exc:
                    last_err = f"Lỗi trình duyệt Chromium khi quét Facebook Group: {str(exc)[:180]}"

    if not collected and last_err:
        raise RuntimeError(last_err)

    posts = [
        RawPost(
            source_name=source_name,
            url=item["url"],
            text=item["text"],
            images=item["images"],
            posted_at=item.get("posted_at") or utcnow(),
        )
        for item in collected[:max_posts]
    ]
    meta = {
        "group_id": extract_group_id(group_url),
        "account_c_user": used_account_c_user,
        "account_id": used_account_id,
    }
    return posts, meta


def fetch_fb_group_posts(group_url: str, source_name: str, max_posts: int = 60) -> list[RawPost]:
    """Thu thập bài đăng thật từ Facebook Group Đà Nẵng (Dual-Mode: Cookie+Proxy Pool -> Guest Public Mode).

    Không bao giờ trả dữ liệu giả lập khi lỗi hoặc bị chặn tường đăng nhập.
    """
    posts, _ = fetch_fb_group_posts_with_meta(group_url, source_name, max_posts=max_posts)
    return posts

