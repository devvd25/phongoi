"""Connector helpers shared by crawler tasks and contract tests."""

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
import json
import os
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import httpx
from parsel import Selector

from .config import settings
from .contact_utils import normalize_vn_phone
from .db import utcnow
from .pipeline import RawPost
from .url_safety import validate_public_http_url


DISTRICTS = {"son tra": "Sơn Trà", "ngu hanh son": "Ngũ Hành Sơn", "lien chieu": "Liên Chiểu", "hai chau": "Hải Châu", "thanh khe": "Thanh Khê", "cam le": "Cẩm Lệ", "hoa vang": "Hòa Vang"}
HELPRENT_STUDENT_TYPES = {"room", "studio", "apartment", "flat", "phòng", "căn hộ"}
API_CONNECTOR_TYPES = {"rest_api", "chotot_gateway", "trpc_json", "nextjs_data", "community_api"}
_STUDENT_TITLE_HINTS = ("room", "studio", "apartment", "flat", "phòng", "căn hộ", "trọ")
_DEFAULT_HEADERS = {"User-Agent": "PhongOiResearchBot/1.0 (+de tai NCKH sinh vien)"}


def _parse_iso_naive_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_ms_naive_utc(ms: int | float | str | None) -> datetime | None:
    if ms in (None, ""):
        return None
    try:
        val = float(ms)
    except (TypeError, ValueError):
        return None
    if val > 10_000_000_000:
        val /= 1000.0
    if val <= 0:
        return None
    return datetime.fromtimestamp(val, tz=timezone.utc).replace(tzinfo=None)


def _is_fresh_posted_at(posted_at: datetime | None, max_age_days: int | None = None) -> bool:
    if posted_at is None:
        return True
    days = max_age_days if max_age_days is not None else settings.max_post_age_days
    return (utcnow() - posted_at) <= timedelta(days=days)


def _format_vnd(price: int) -> str:
    return f"{price:,} đ/tháng".replace(",", ".")


def extract_helprent_detail_meta(html: str) -> dict:
    """Trích xuất danh sách ảnh thật, diện tích, mô tả và SĐT/Zalo từ trang chi tiết HelpRent."""
    images: list[str] = []
    area: float | None = None
    description: str = ""
    contact_phone: str | None = None
    zalo_url: str | None = None

    # 1. Mảng ảnh đầy đủ từ #lp-all-photos
    if m_photos := re.search(r'id=["\']lp-all-photos["\'][^>]*>\s*(\[.*?\])\s*</script>', html, re.S):
        try:
            arr = json.loads(m_photos.group(1))
            if isinstance(arr, list):
                images.extend(str(u).strip() for u in arr if str(u).strip().startswith("http"))
        except Exception:
            pass

    # 2. Schema.org JSON-LD (image, floorSize, description, telephone)
    for m_ld in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>\s*(\{.*?\})\s*</script>', html, re.S):
        try:
            ld = json.loads(m_ld.group(1))
            if not isinstance(ld, dict):
                continue
            ld_imgs = ld.get("image")
            if isinstance(ld_imgs, list):
                images.extend(str(u).strip() for u in ld_imgs if str(u).strip().startswith("http"))
            elif isinstance(ld_imgs, str) and ld_imgs.strip().startswith("http"):
                images.append(ld_imgs.strip())
            if area is None and isinstance(ld.get("floorSize"), dict):
                val = ld["floorSize"].get("value")
                if val is not None:
                    area = float(val)
            if not description and isinstance(ld.get("description"), str):
                description = ld["description"].strip()
            if not contact_phone and isinstance(ld.get("telephone"), str):
                contact_phone, _ = normalize_vn_phone(ld["telephone"])
        except Exception:
            pass

    if not contact_phone:
        for m_tel in re.finditer(r'href=["\']tel:([^"\']+)["\']', html, re.I):
            clean_tel, _ = normalize_vn_phone(m_tel.group(1))
            if clean_tel:
                contact_phone = clean_tel
                break

    if m_zl := re.search(r'href=["\'](https?://(?:www\.)?zalo\.me/[^"\']+)["\']', html, re.I):
        zalo_url = m_zl.group(1).strip()
        if not contact_phone:
            contact_phone, _ = normalize_vn_phone(zalo_url)

    # 3. Fallback og:image hoặc link /photo/\d+/
    if not images:
        for m_og in re.finditer(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html):
            u = m_og.group(1).strip()
            if u.startswith("http"):
                images.append(u)
        for m_ph in re.finditer(r"https://helprentdanang\.com/photo/\d+/", html):
            images.append(m_ph.group(0))

    dedup_images = list(dict.fromkeys(images))[:10]
    return {
        "images": dedup_images,
        "area": area,
        "description": description,
        "contact_phone": contact_phone,
        "zalo_url": zalo_url,
    }


def rate_limit_delay(value: str) -> float:
    normalized = value.lower().replace(",", ".")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:yêu cầu|request).*?/\s*(?:(\d+(?:\.\d+)?)\s*)?(giây|phút|second|minute)", normalized)
    if not match:
        return 2.0
    requests = max(float(match.group(1)), 0.1)
    period = float(match.group(2) or 1)
    if match.group(3) in {"phút", "minute"}:
        period *= 60
    return round(max(0.5, period / requests), 2)


def normalize_helprent(item: dict, source_name: str) -> RawPost:
    district = DISTRICTS.get(str(item.get("district", "")).lower(), item.get("district") or "Đà Nẵng")
    price = int(item.get("price_month") or 0)
    furnished = "đầy đủ nội thất" if item.get("furnished") else "chưa xác định nội thất"
    area_val = item.get("area")
    area_part = f" Diện tích {float(area_val):g}m2." if area_val else ""
    title_part = f" {item['title']}." if item.get("title") else ""
    desc_part = f" {item['description']}" if item.get("description") else ""
    text = (f"Cho thuê {item.get('type_label') or item.get('type') or 'phòng'} tại {district}, Đà Nẵng.{title_part} "
            f"Giá {price:,.0f} đồng/tháng.{area_part} {item.get('bedrooms') or 0} phòng ngủ, {furnished}. "
            f"Tin thuê dài hạn từ nguồn {item.get('source') or source_name}.{desc_part}").replace(",", ".")
    raw_images = item.get("images") if isinstance(item.get("images"), list) else []
    raw_url = item.get("url") or (f"https://helprentdanang.com/danang/rentals/room/{item['slug']}/" if item.get("slug") else "")
    posted_at = _parse_iso_naive_utc(item.get("published_at") or item.get("created_at") or item.get("updated_at"))
    clean_phone, _ = normalize_vn_phone(str(item.get("contact_phone") or item.get("phone") or ""))
    return RawPost(
        source_name=source_name,
        url=validate_public_http_url(str(raw_url)),
        text=text,
        images=[str(u) for u in raw_images if str(u).startswith("http")],
        posted_at=posted_at,
        contact_phone=clean_phone,
        contact_name=(str(item.get("contact_name") or "").strip() or None),
        zalo_url=(str(item.get("zalo_url") or "").strip() or None),
    )


def is_helprent_student_housing(item: dict) -> bool:
    """Keep room-scale rentals the shared extractor can represent reliably."""
    category = str(item.get("type") or item.get("type_label") or "").strip().casefold()
    price = int(item.get("price_month") or 0)
    if not (0 < price <= 30_000_000):
        return False
    if category in HELPRENT_STUDENT_TYPES:
        return True
    if not category:
        title = str(item.get("title") or "").casefold()
        return any(hint in title for hint in _STUDENT_TITLE_HINTS)
    return False


def fetch_helprent(start_url: str, source_name: str, max_pages: int) -> Iterable[RawPost]:
    base = validate_public_http_url(start_url, resolve_dns=True)
    with httpx.Client(timeout=20, follow_redirects=False, headers=_DEFAULT_HEADERS) as client:
        for page in range(1, min(max_pages, 50) + 1):
            response = client.get(base, params={"page": page, "page_size": 20})
            response.raise_for_status()
            if len(getattr(response, "content", b"")) > 2_000_000:
                raise ValueError("Phản hồi connector vượt giới hạn 2 MB")
            results = response.json().get("results")
            if not isinstance(results, list):
                raise ValueError("HelpRent API không trả về mảng results")
            page_total = len(results)
            page_stale = 0
            for item in results:
                if not isinstance(item, dict):
                    continue
                if not item.get("url") and not item.get("slug"):
                    continue
                posted_at = _parse_iso_naive_utc(item.get("published_at") or item.get("created_at") or item.get("updated_at"))
                if not _is_fresh_posted_at(posted_at):
                    page_stale += 1
                    continue
                if is_helprent_student_housing(item):
                    enriched = dict(item)
                    if not enriched.get("url") and enriched.get("slug"):
                        enriched["url"] = f"https://helprentdanang.com/danang/rentals/room/{enriched['slug']}/"
                    if not enriched.get("images") or not (enriched.get("phone") or enriched.get("contact_phone")):
                        try:
                            detail_url = validate_public_http_url(str(enriched["url"]), resolve_dns=False)
                            detail_resp = client.get(detail_url, timeout=10)
                            if getattr(detail_resp, "status_code", 200) == 200 and getattr(detail_resp, "text", None):
                                meta = extract_helprent_detail_meta(detail_resp.text)
                                if meta["images"] and not enriched.get("images"):
                                    enriched["images"] = meta["images"]
                                if meta["area"] and not enriched.get("area"):
                                    enriched["area"] = meta["area"]
                                if meta["description"] and not enriched.get("description"):
                                    enriched["description"] = meta["description"]
                                if meta["contact_phone"] and not enriched.get("contact_phone"):
                                    enriched["contact_phone"] = meta["contact_phone"]
                                if meta["zalo_url"] and not enriched.get("zalo_url"):
                                    enriched["zalo_url"] = meta["zalo_url"]
                        except Exception:
                            pass
                    yield normalize_helprent(enriched, source_name)
            if not results or (page_total >= 5 and page_stale / page_total >= 0.8):
                break


def _build_paginated_url(base_url: str, extra_params: dict[str, str]) -> str:
    parsed = urlparse(base_url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    for k, v in extra_params.items():
        qs[k] = [str(v)]
    flat_pairs = [(k, v) for k, vals in qs.items() for v in vals]
    return urlunparse(parsed._replace(query=urlencode(flat_pairs)))


def fetch_chotot_gateway(start_url: str, source_name: str, max_pages: int = 3, fetch_json=None) -> list[RawPost]:
    """Thu thập trực tiếp từ public JSON API gateway.chotot.com, chuẩn hóa và lọc >30 ngày."""
    base = validate_public_http_url(start_url, resolve_dns=(fetch_json is None))
    parsed_qs = parse_qs(urlparse(base).query)
    try:
        limit = max(10, min(50, int((parsed_qs.get("limit") or ["20"])[0])))
    except ValueError:
        limit = 20

    posts: list[RawPost] = []
    client_ctx = None if fetch_json is not None else httpx.Client(timeout=20, follow_redirects=False, headers=_DEFAULT_HEADERS)
    try:
        client = client_ctx.__enter__() if client_ctx else None
        for page in range(max(1, min(max_pages, 50))):
            page_url = _build_paginated_url(base, {"limit": str(limit), "o": str(page * limit)})
            if fetch_json is not None:
                data = fetch_json(page_url)
            else:
                resp = client.get(page_url)
                resp.raise_for_status()
                if len(resp.content) > 4_000_000:
                    raise ValueError("Chotot API response exceeded 4 MB")
                data = resp.json()

            ads = data.get("ads") if isinstance(data, dict) else None
            if not isinstance(ads, list) or not ads:
                break

            page_stale = 0
            detail_rate_limited = False
            for ad in ads:
                if not isinstance(ad, dict):
                    continue
                list_id = ad.get("list_id") or ad.get("ad_id")
                if not list_id:
                    continue
                posted_at = _parse_ms_naive_utc(ad.get("list_time") or ad.get("orig_list_time"))
                if not _is_fresh_posted_at(posted_at):
                    page_stale += 1
                    continue

                price = int(ad.get("price") or 0)
                if price <= 0 or price > 80_000_000:
                    continue

                merged = dict(ad)
                if not detail_rate_limited and (not merged.get("body") or not merged.get("images") or not merged.get("phone")):
                    detail_url = f"https://gateway.chotot.com/v1/public/ad-listing/{list_id}"
                    try:
                        if fetch_json is not None:
                            detail_payload = fetch_json(detail_url) or {}
                        elif client is not None:
                            import time as _time

                            _time.sleep(0.45)
                            d_resp = client.get(detail_url, timeout=10)
                            if d_resp.status_code == 429:
                                detail_rate_limited = True
                                detail_payload = {}
                            else:
                                detail_payload = d_resp.json() if d_resp.status_code == 200 else {}
                        else:
                            detail_payload = {}
                        detail_ad = detail_payload.get("ad") if isinstance(detail_payload, dict) else None
                        if isinstance(detail_ad, dict):
                            merged = {**merged, **{k: v for k, v in detail_ad.items() if v}}
                    except Exception:
                        pass

                subject = str(merged.get("subject") or "Phòng trọ Đà Nẵng").strip()
                cat = str(merged.get("category_name") or "Phòng trọ").strip()
                addr_parts = [merged.get("street_name"), merged.get("ward_name"), merged.get("area_name"), merged.get("region_name") or "Đà Nẵng"]
                address = ", ".join(str(p).strip() for p in addr_parts if p and str(p).strip())
                size_val = merged.get("size")
                size_part = f" Diện tích {float(size_val):g}m2." if size_val else ""
                rooms_val = merged.get("rooms")
                room_part = f" {rooms_val} phòng ngủ." if rooms_val else ""
                price_fmt = _format_vnd(price)
                price_str = str(merged.get("price_string") or "").strip()
                price_part = f"Giá {price_fmt}" + (f" ({price_str})." if price_str else ".")
                body = str(merged.get("body") or "").strip()
                text = f"{subject}. Loại: {cat}. Địa chỉ: {address}. {price_part}{size_part}{room_part} {body}".strip()

                raw_imgs = list(merged.get("images") or []) if isinstance(merged.get("images"), list) else []
                if merged.get("image") and merged.get("image") not in raw_imgs:
                    raw_imgs.append(merged["image"])
                clean_imgs = [str(u).strip() for u in dict.fromkeys(raw_imgs) if str(u).strip().startswith("http")][:12]

                clean_phone, _ = normalize_vn_phone(str(merged.get("phone") or merged.get("contact_phone") or ""))
                contact_name = str(merged.get("account_name") or merged.get("full_name") or "").strip() or None

                posts.append(
                    RawPost(
                        source_name=source_name,
                        url=f"https://www.nhatot.com/thue-phong-tro-da-nang/{list_id}.htm",
                        text=text,
                        images=clean_imgs,
                        posted_at=posted_at,
                        contact_phone=clean_phone,
                        contact_name=contact_name,
                    )
                )

            if len(ads) >= 5 and page_stale / len(ads) >= 0.8:
                break
    finally:
        if client_ctx:
            client_ctx.__exit__(None, None, None)
    return posts


def _extract_trpc_items(payload) -> list[dict]:
    items: list[dict] = []
    blocks = payload if isinstance(payload, list) else [payload]
    for blk in blocks:
        if not isinstance(blk, dict):
            continue
        cur = blk.get("result", {}).get("data", {}).get("json")
        if isinstance(cur, list):
            items.extend(x for x in cur if isinstance(x, dict))
        elif isinstance(cur, dict) and isinstance(cur.get("items"), list):
            items.extend(x for x in cur["items"] if isinstance(x, dict))
    return items


def fetch_trpc_json(start_url: str, source_name: str, fetch_json=None) -> list[RawPost]:
    """Thu thập danh sách phòng/căn hộ từ API tRPC (ví dụ danangdanang.com)."""
    base = validate_public_http_url(start_url, resolve_dns=(fetch_json is None))
    parsed = urlparse(base)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if "/api/trpc/" in parsed.path:
        api_url = base
    else:
        batch_input = json.dumps({"0": {"json": {"listingType": "rent"}}})
        api_url = f"{origin}/api/trpc/properties.list?batch=1&input={urlencode({'x': batch_input})[2:]}"

    if fetch_json is not None:
        payload = fetch_json(api_url)
    else:
        with httpx.Client(timeout=20, follow_redirects=False, headers=_DEFAULT_HEADERS) as client:
            resp = client.get(api_url)
            resp.raise_for_status()
            if len(resp.content) > 4_000_000:
                raise ValueError("tRPC response exceeded 4 MB")
            payload = resp.json()

    posts: list[RawPost] = []
    for item in _extract_trpc_items(payload):
        if item.get("listingType") not in (None, "", "rent"):
            continue
        posted_at = _parse_iso_naive_utc(item.get("sourcePublishedAt") or item.get("createdAt") or item.get("updatedAt"))
        if not _is_fresh_posted_at(posted_at):
            continue
        item_id = item.get("id")
        if not item_id:
            continue
        price = int(item.get("price") or 0)
        if price <= 0 or price > 80_000_000:
            continue

        loc_vi = (item.get("localizedContent") or {}).get("vi") or {}
        title = str(loc_vi.get("title") or item.get("title") or "").strip()
        desc = str(loc_vi.get("description") or item.get("description") or "").strip()
        district = str(item.get("district") or "Đà Nẵng").strip()
        address = str(item.get("address") or f"{district}, Đà Nẵng").strip()
        area = item.get("areaSqm") or item.get("area")
        area_part = f" Diện tích {float(area):g}m2." if area else ""
        text = f"{title}. Địa chỉ: {address}, {district}, Đà Nẵng. Giá {_format_vnd(price)}.{area_part} {desc}".strip()

        raw_imgs = item.get("images") if isinstance(item.get("images"), list) else []
        clean_imgs: list[str] = []
        for u in raw_imgs:
            s = str(u).strip()
            if not s:
                continue
            full = s if s.startswith("http") else urljoin(origin, s)
            if full.startswith("http") and full not in clean_imgs:
                clean_imgs.append(full)

        source_url = item.get("sourceUrl")
        item_url = str(source_url) if isinstance(source_url, str) and source_url.startswith("http") else f"{origin}/property/{item_id}"
        contact_obj = item.get("contact") if isinstance(item.get("contact"), dict) else {}
        trpc_phone, _ = normalize_vn_phone(str(item.get("contactPhone") or item.get("phone") or contact_obj.get("phone") or ""))
        trpc_name = str(item.get("contactName") or contact_obj.get("name") or "").strip() or None
        trpc_zalo = str(item.get("zaloUrl") or contact_obj.get("zalo") or "").strip() or None
        posts.append(
            RawPost(
                source_name=source_name,
                url=item_url,
                text=text,
                images=clean_imgs[:8],
                posted_at=posted_at,
                contact_phone=trpc_phone,
                contact_name=trpc_name,
                zalo_url=trpc_zalo,
            )
        )
    return posts


def fetch_nextjs_data(start_url: str, source_name: str, max_pages: int = 3, fetch_text=None) -> list[RawPost]:
    """Thu thập dữ liệu có cấu trúc từ thẻ <script id='__NEXT_DATA__'> trên các cổng Next.js SSR."""
    base = validate_public_http_url(start_url, resolve_dns=(fetch_text is None))
    posts: list[RawPost] = []
    client_ctx = None if fetch_text is not None else httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        client = client_ctx.__enter__() if client_ctx else None
        for page in range(1, max(1, min(max_pages, 50)) + 1):
            page_url = base if page == 1 else _build_paginated_url(base, {"page": str(page)})
            if fetch_text is not None:
                html = fetch_text(page_url)
            else:
                resp = client.get(page_url)
                resp.raise_for_status()
                html = resp.text

            m = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', html, re.S)
            if not m:
                break
            nd = json.loads(m.group(1))
            pp = nd.get("props", {}).get("pageProps", {})
            items = (
                (pp.get("classified") or {}).get("items")
                or (pp.get("filterResult") or {}).get("items")
                or []
            )
            if not isinstance(items, list) or not items:
                break

            page_stale = 0
            for item in items:
                if not isinstance(item, dict) or not item.get("url"):
                    continue
                posted_at = _parse_iso_naive_utc(item.get("publish_at") or item.get("created_at"))
                if not _is_fresh_posted_at(posted_at):
                    page_stale += 1
                    continue
                price = int(item.get("price") or 0)
                if price <= 0 or price > 80_000_000:
                    continue

                attrs = " ".join(str(a.get("value", "")) for a in (item.get("attributes") or []) if isinstance(a, dict))
                attrs_norm = attrs.replace("m²", "m2")
                title = str(item.get("title") or "").strip()
                loc = str(item.get("location") or "Đà Nẵng").strip()
                summary = str(item.get("summary") or "").strip()
                price_disp = str(item.get("price_display") or _format_vnd(price)).strip()
                text = f"{title}. Vị trí: {loc}. Giá {price_disp} ({_format_vnd(price)}). {attrs_norm}. {summary}".strip()
                imgs = [str(u).strip() for u in (item.get("covers") or []) if str(u).strip().startswith("http")][:12]
                full_url = urljoin(base, str(item["url"]))
                seller_obj = item.get("seller") if isinstance(item.get("seller"), dict) else {}
                nx_phone, _ = normalize_vn_phone(str(item.get("phone") or item.get("contact_phone") or seller_obj.get("phone") or ""))
                nx_name = str(seller_obj.get("name") or item.get("author_name") or "").strip() or None
                posts.append(
                    RawPost(
                        source_name=source_name,
                        url=full_url,
                        text=text,
                        images=imgs,
                        posted_at=posted_at,
                        contact_phone=nx_phone,
                        contact_name=nx_name,
                    )
                )

            if len(items) >= 5 and page_stale / len(items) >= 0.8:
                break
    finally:
        if client_ctx:
            client_ctx.__exit__(None, None, None)
    return posts


def fetch_telegram_public(start_url: str, source_name: str, fetch_text=None, max_pages: int = 2) -> list[RawPost]:
    """Thu thập kênh Telegram công khai qua URL t.me/s/<channel> hoặc Bot API nếu có token."""
    base = validate_public_http_url(start_url, resolve_dns=(fetch_text is None))
    posts: list[RawPost] = []
    seen_urls: set[str] = set()

    if "core.telegram.org" in base and not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return []

    current_url: str | None = base
    client_ctx = None if fetch_text is not None else httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
    try:
        client = client_ctx.__enter__() if client_ctx else None
        for _page in range(max(1, min(max_pages, 5))):
            if not current_url:
                break
            if fetch_text is not None:
                html = fetch_text(current_url)
            else:
                resp = client.get(current_url)
                resp.raise_for_status()
                html = resp.text

            sel = Selector(text=html)
            wraps = sel.css("div.tgme_widget_message_wrap")
            if not wraps:
                break
            page_stale = 0
            for wrap in wraps:
                msg = wrap.css("div.tgme_widget_message")
                data_post = (msg.attrib.get("data-post") or "").strip() if msg else ""
                href = wrap.css("a.tgme_widget_message_date::attr(href)").get() or (f"https://t.me/{data_post}" if data_post else "")
                if not href or href in seen_urls:
                    continue
                seen_urls.add(href)

                dt_raw = wrap.css("a.tgme_widget_message_date time::attr(datetime), time::attr(datetime)").get()
                posted_at = _parse_iso_naive_utc(dt_raw)
                if not _is_fresh_posted_at(posted_at):
                    page_stale += 1
                    continue

                body = " ".join(t.strip() for t in wrap.css(".tgme_widget_message_text ::text").getall() if t.strip())
                if len(body) < 20:
                    continue

                imgs: list[str] = []
                for style in wrap.css(".tgme_widget_message_photo_wrap::attr(style)").getall():
                    for m in re.findall(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)", style):
                        if m not in imgs:
                            imgs.append(m)
                for src in wrap.css(".tgme_widget_message_photo_wrap img::attr(src)").getall():
                    if src.startswith("http") and src not in imgs:
                        imgs.append(src)

                tg_tel = wrap.css('a[href^="tel:"]::attr(href)').get()
                tg_zalo = wrap.css('a[href*="zalo.me/"]::attr(href)').get()
                tg_phone, _ = normalize_vn_phone(tg_tel or tg_zalo)

                posts.append(
                    RawPost(
                        source_name=source_name,
                        url=href,
                        text=body,
                        images=imgs[:8],
                        posted_at=posted_at,
                        contact_phone=tg_phone,
                        zalo_url=(tg_zalo.strip() if tg_zalo else None),
                    )
                )

            if len(wraps) >= 5 and page_stale / len(wraps) >= 0.8:
                break
            older_href = sel.css("a.tme_messages_more::attr(href)").get()
            current_url = urljoin(base, older_href) if older_href and fetch_text is None else None
    finally:
        if client_ctx:
            client_ctx.__exit__(None, None, None)
    return posts


def apply_run_health(source, status: str) -> None:
    source.last_health_at = utcnow()
    if status == "success":
        source.health_score = 100
        source.consecutive_failures = 0
    elif status == "partial":
        source.health_score = 60
        source.consecutive_failures = 0
    else:
        source.health_score = 0
        source.consecutive_failures = int(source.consecutive_failures or 0) + 1
        if source.consecutive_failures >= 3:
            source.enabled = False
            source.status = "paused"
