"""Spider cấu hình được bằng CSS selector cho các trang tin đăng công khai CHO PHÉP thu thập tự động.

Ví dụ:
    scrapy crawl generic -a start_url=https://example.com/phong-tro \
        -a item_selector=".post-item" -a link_selector="a::attr(href)" \
        -a text_selector=".post-content ::text" -a image_selector="img::attr(src)" -a max_pages=3

Trước khi bật một nguồn, nhóm phải kiểm tra điều khoản sử dụng và robots.txt của trang đó.
Spider luôn tuân thủ robots.txt (ROBOTSTXT_OBEY=True), giãn cách 2 giây và không lưu thông tin cá nhân.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
import re

from parsel import Selector
import scrapy

from ..items import RawPostItem

_SPIDER_MOBILE_RE = re.compile(r"^0(?:3[2-9]|5[25689]|7[06-9]|8[1-9]|9[0-9])\d{7}$")
_SPIDER_LANDLINE_RE = re.compile(r"^(?:02\d{8,9}|1[89]00\d{4,6})$")
_SPIDER_ZALO_RE = re.compile(r"https?://(?:www\.)?zalo\.me/([+0-9A-Za-z._-]+)", re.I)


def _clean_spider_phone(raw: str | None) -> tuple[str | None, str]:
    if not raw:
        return None, "none"
    s = str(raw).strip()
    if s.lower().startswith("tel:"):
        s = s[4:].strip()
    if m := _SPIDER_ZALO_RE.search(s):
        s = m.group(1)
    if "**" in s or "xx" in s.lower():
        return None, "none"
    deobf = s.translate(str.maketrans({"O": "0", "o": "0"}))
    has_plus = deobf.lstrip().startswith("+")
    digits = re.sub(r"\D", "", deobf)
    if digits.startswith("84") and len(digits) in (11, 12) and (has_plus or digits[2] in "235789"):
        digits = "0" + digits[2:]
    if _SPIDER_MOBILE_RE.match(digits):
        return digits, "mobile"
    if _SPIDER_LANDLINE_RE.match(digits):
        return digits, "landline"
    return None, "none"


def extract_contact_signals(html_or_response) -> dict[str, str | None]:
    """Quét thuộc tính HTML (href='tel:...', href*='zalo.me/', data-phone, JSON-LD telephone, tên người đăng)."""
    if isinstance(html_or_response, str):
        html = html_or_response
        sel = Selector(text=html)
    else:
        html = getattr(html_or_response, "text", "") or ""
        sel = html_or_response

    phones_mobile: list[str] = []
    phones_landline: list[str] = []
    zalo_url: str | None = None
    contact_name: str | None = None

    def _add_phone(val: str | None) -> None:
        clean, kind = _clean_spider_phone(val)
        if kind == "mobile" and clean and clean not in phones_mobile:
            phones_mobile.append(clean)
        elif kind == "landline" and clean and clean not in phones_landline:
            phones_landline.append(clean)

    # 1. JSON-LD telephone & author/seller name
    for raw_json in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            parsed = json.loads(raw_json.strip())
        except Exception:
            continue
        for node in _collect_ld_nodes(parsed):
            if isinstance(node.get("telephone"), str):
                _add_phone(node["telephone"])
            for sub_key in ("seller", "author", "provider", "contactPoint"):
                sub = node.get(sub_key)
                if isinstance(sub, dict):
                    if isinstance(sub.get("telephone"), str):
                        _add_phone(sub["telephone"])
                    if not contact_name and isinstance(sub.get("name"), str) and sub["name"].strip():
                        contact_name = sub["name"].strip()[:120]

    # 2. Ưu tiên vùng nội dung & sidebar tác giả (tránh hotline tổng đài ở header/footer)
    body_xpath = "//*[not(ancestor-or-self::header) and not(ancestor-or-self::footer) and not(ancestor-or-self::nav)]"
    for href in sel.xpath(f"{body_xpath}/self::a[starts-with(@href, 'tel:')]/@href").getall():
        _add_phone(href)

    for attr_val in sel.xpath(
        f"{body_xpath}/@data-phone | {body_xpath}/@data-raw | {body_xpath}/@data-mobile"
    ).getall():
        _add_phone(attr_val)

    for zl in sel.xpath(
        f"{body_xpath}/self::a[contains(@href, 'zalo.me/')]/@href | {body_xpath}/@data-zalo"
    ).getall():
        zl_str = str(zl or "").strip()
        if not zl_str:
            continue
        if "zalo.me/" in zl_str.lower():
            if not zalo_url:
                zalo_url = zl_str if zl_str.startswith("http") else f"https://{zl_str.lstrip('/')}"
            _add_phone(zl_str)
        else:
            clean_z, kind_z = _clean_spider_phone(zl_str)
            if clean_z:
                _add_phone(clean_z)
                if kind_z == "mobile" and not zalo_url:
                    zalo_url = f"https://zalo.me/{clean_z}"

    if not contact_name:
        for nm in sel.css(
            ".author-name::text, .seller-name::text, .contact-name::text, "
            ".author-info .name::text, [itemprop='author'] [itemprop='name']::text"
        ).getall():
            cleaned_nm = " ".join(str(nm).split()).strip()
            if 2 <= len(cleaned_nm) <= 80:
                contact_name = cleaned_nm
                break

    chosen_phone = phones_mobile[0] if phones_mobile else (phones_landline[0] if phones_landline else None)
    if chosen_phone and zalo_url and "zalo.me/" in zalo_url.lower():
        zl_digits, zl_kind = _clean_spider_phone(zalo_url)
        if zl_kind == "mobile" and zl_digits:
            zalo_url = f"https://zalo.me/{zl_digits}"

    return {
        "contact_phone": chosen_phone,
        "contact_name": contact_name,
        "zalo_url": zalo_url,
    }

_INVALID_HREF_PREFIXES = ("#", "javascript:", "mailto:", "tel:")
_LISTING_LD_TYPES = {
    "Hostel",
    "Apartment",
    "Accommodation",
    "House",
    "SingleFamilyResidence",
    "RealEstateListing",
    "Product",
    "Place",
    "Offer",
}


def is_valid_next_href(href: str | None) -> bool:
    if not href:
        return False
    val = str(href).strip()
    if not val:
        return False
    lower = val.lower()
    return not any(lower.startswith(p) for p in _INVALID_HREF_PREFIXES)


def _to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_vn_date(raw: str | None, *, now: datetime | None = None) -> datetime | None:
    if not raw:
        return None
    text = " ".join(str(raw).split()).strip()
    if not text:
        return None
    ref = _to_naive_utc(now) if now else datetime.now(timezone.utc).replace(tzinfo=None)

    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    if re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?", iso_candidate):
        try:
            return _to_naive_utc(datetime.fromisoformat(iso_candidate))
        except ValueError:
            pass

    low = text.lower()
    if "vừa xong" in low or "vua xong" in low or "vừa đăng" in low:
        return ref
    if m := re.search(r"(\d+)\s*(?:phút|p)\s*trước", low):
        return ref - timedelta(minutes=int(m.group(1)))
    if m := re.search(r"(\d+)\s*(?:giờ|tiếng|h)\s*trước", low):
        return ref - timedelta(hours=int(m.group(1)))
    if m := re.search(r"(\d+)\s*ngày\s*trước", low):
        return ref - timedelta(days=int(m.group(1)))
    if m := re.search(r"(\d+)\s*tuần\s*trước", low):
        return ref - timedelta(days=7 * int(m.group(1)))
    if m := re.search(r"(\d+)\s*tháng\s*trước", low):
        return ref - timedelta(days=30 * int(m.group(1)))
    if m := re.search(r"(\d+)\s*năm\s*trước", low):
        return ref - timedelta(days=365 * int(m.group(1)))

    if "hôm nay" in low or "hom nay" in low:
        if hm := re.search(r"(\d{1,2}):(\d{2})", low):
            return ref.replace(hour=int(hm.group(1)), minute=int(hm.group(2)), second=0, microsecond=0)
        return ref

    if "hôm qua" in low or "hom qua" in low:
        base = ref - timedelta(days=1)
        if hm := re.search(r"(\d{1,2}):(\d{2})", low):
            return base.replace(hour=int(hm.group(1)), minute=int(hm.group(2)), second=0, microsecond=0)
        return base

    # Ví dụ: "Thứ Sáu, 13 Tháng 11, 2026 lúc 08:08" hoặc "13 tháng 11, 2026"
    if m := re.search(r"(\d{1,2})\s+tháng\s+(\d{1,2}),?\s+(\d{4})(?:\s*(?:lúc|at)?\s*(\d{1,2}):(\d{2}))?", low):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hour, minute = int(m.group(4) or 0), int(m.group(5) or 0)
        try:
            return datetime(year, month, day, hour, minute)
        except ValueError:
            pass

    # Ví dụ: "Thứ 5, 16:45 12/11/2026" hoặc "12/11/2026 16:45" hoặc "12/11/2026"
    if m := re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hm = re.search(r"(\d{1,2}):(\d{2})", text)
        hour, minute = (int(hm.group(1)), int(hm.group(2))) if hm else (0, 0)
        try:
            return datetime(year, month, day, hour, minute)
        except ValueError:
            pass
    return None


def _collect_ld_nodes(obj) -> list[dict]:
    found: list[dict] = []
    if isinstance(obj, dict):
        found.append(obj)
        if isinstance(obj.get("@graph"), list):
            for child in obj["@graph"]:
                found.extend(_collect_ld_nodes(child))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_collect_ld_nodes(item))
    return found


def extract_jsonld_listing_text(html: str) -> tuple[str, list[str], datetime | None]:
    chunks: list[str] = []
    images: list[str] = []
    posted_at: datetime | None = None

    for raw_json in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            parsed = json.loads(raw_json.strip())
        except Exception:
            continue
        for node in _collect_ld_nodes(parsed):
            ld_type = node.get("@type")
            types = {str(t) for t in (ld_type if isinstance(ld_type, list) else [ld_type]) if t}
            is_listing = bool(types & _LISTING_LD_TYPES) or (
                bool(node.get("name")) and bool(node.get("description") or node.get("offers") or node.get("datePosted"))
            )
            if not is_listing:
                continue
            for key in ("name", "description"):
                val = node.get(key)
                if isinstance(val, str) and val.strip():
                    chunks.append(val.strip())
            addr = node.get("address")
            if isinstance(addr, dict):
                addr_parts = [addr.get("streetAddress"), addr.get("addressLocality"), addr.get("addressRegion")]
                addr_txt = ", ".join(str(p).strip() for p in addr_parts if p)
                if addr_txt:
                    chunks.append(addr_txt)
            elif isinstance(addr, str) and addr.strip():
                chunks.append(addr.strip())
            offers = node.get("offers")
            if isinstance(offers, dict) and offers.get("price"):
                chunks.append(f"Giá {offers['price']} {offers.get('priceCurrency', 'VND')}")
            floor = node.get("floorSize")
            if isinstance(floor, dict) and floor.get("value"):
                chunks.append(f"Diện tích {floor['value']}m2")
            ld_img = node.get("image")
            for u in (ld_img if isinstance(ld_img, list) else [ld_img]):
                u_str = u.get("url") if isinstance(u, dict) else u
                if isinstance(u_str, str) and u_str.strip().startswith("http") and u_str.strip() not in images:
                    images.append(u_str.strip())
            if posted_at is None:
                for dt_key in ("datePosted", "datePublished", "dateModified"):
                    if node.get(dt_key):
                        posted_at = parse_vn_date(str(node[dt_key]))
                        if posted_at is not None:
                            break

    dedup_chunks = list(dict.fromkeys(c for c in chunks if c))
    return ". ".join(dedup_chunks), images[:8], posted_at


def should_stop_for_stale_page(dates: list[datetime], *, max_age_days: int = 30, now: datetime | None = None) -> bool:
    if len(dates) < 5:
        return False
    ref = _to_naive_utc(now) if now else datetime.now(timezone.utc).replace(tzinfo=None)
    stale = sum(1 for dt in dates if (ref - _to_naive_utc(dt)) > timedelta(days=max_age_days))
    return (stale / len(dates)) >= 0.8

IGNORED_IMAGE_PATTERNS = (
    "base64",
    "spacer.gif",
    "blank.gif",
    "placeholder",
    "logo",
    "icon",
    "favicon",
    "avatar",
    "captcha",
    ".svg",
    "svg+xml",
    "%3csvg",
    "data:image",
    "facebook.com/tr",
    "ev=pageview",
    "noscript=1",
    "google-analytics",
    "googletagmanager",
    "doubleclick",
    "openmap.png",
    "default.jpg",
    "default.png",
    "no-image",
    "noimage",
)


def extract_clean_images(response, scope_selector: str = "") -> list[str]:
    """Trích xuất hình ảnh thực tế của tin đăng, ưu tiên thuộc tính lazy-load và lọc bỏ ảnh rác."""
    root = response.css(scope_selector) if scope_selector else response
    images: list[str] = []
    seen: set[str] = set()

    for img in root.css("img"):
        src = (
            img.attrib.get("data-src")
            or img.attrib.get("data-original")
            or img.attrib.get("data-lazy-src")
            or img.attrib.get("data-lazy")
        )
        if not src:
            srcset = img.attrib.get("srcset")
            if srcset:
                src = srcset.split(",")[0].strip().split()[0]
        if not src:
            src = img.attrib.get("src")

        if not src:
            continue

        src = src.strip()
        lower = src.lower()

        if any(ign in lower for ign in IGNORED_IMAGE_PATTERNS):
            continue

        if len(src) < 5 or src.startswith("#"):
            continue

        full_url = response.urljoin(src)
        if full_url not in seen:
            seen.add(full_url)
            images.append(full_url)
            if len(images) >= 8:
                break

    return images


class GenericListingSpider(scrapy.Spider):
    name = "generic"

    def __init__(self, start_url="", item_selector="", link_selector="a::attr(href)", text_selector="::text",
                 image_selector="img::attr(src)", next_selector="a[rel=next]::attr(href)", max_pages="3", use_playwright="0", **kw):
        super().__init__(**kw)
        if not start_url:
            raise ValueError("Cần truyền -a start_url=...")
        self.start_urls = [start_url]
        self.item_selector, self.link_selector, self.text_selector = item_selector, link_selector, text_selector
        self.image_selector, self.next_selector = image_selector, next_selector
        self.max_pages, self.pages = int(max_pages), 0
        self.use_playwright = use_playwright == "1"
        self.source_name = os.environ.get("SOURCE_NAME", "generic")
        self.seen_pages: set[str] = set()
        self.seen_posts: set[str] = set()
        self.page_dates: dict[str, list[datetime]] = defaultdict(list)
        self.stop_pagination = False

    def _req(self, url, cb, meta: dict | None = None):
        req_meta = dict(meta or {})
        if self.use_playwright:
            req_meta["playwright"] = True
        return scrapy.Request(url, callback=cb, meta=req_meta)

    async def start(self):
        for u in self.start_urls:
            self.seen_pages.add(u)
            yield self._req(u, self.parse)

    def parse(self, response):
        self.pages += 1
        if not self.item_selector:
            self.logger.warning("Chưa cấu hình item_selector cho nguồn này, bỏ qua.")
            return

        card_dates: list[datetime] = []
        for node in response.css(self.item_selector):
            link = None
            for cand in node.css(self.link_selector).getall():
                if is_valid_next_href(cand):
                    link = cand
                    break
            if not link:
                href_self = node.attrib.get("href")
                if is_valid_next_href(href_self):
                    link = href_self
            for raw_dt in node.css("time::attr(datetime), time::text, [class*='time']::text, [class*='date']::text").getall():
                dt = parse_vn_date(raw_dt)
                if dt is not None:
                    card_dates.append(dt)
                    break
            if link:
                full = response.urljoin(link)
                if full not in self.seen_posts and full != response.url:
                    self.seen_posts.add(full)
                    yield self._req(full, self.parse_post, meta={"page_url": response.url})

        if should_stop_for_stale_page(card_dates):
            self.stop_pagination = True

        if not self.stop_pagination and self.pages < self.max_pages and self.next_selector:
            for nxt in response.css(self.next_selector).getall():
                if not is_valid_next_href(nxt):
                    continue
                nxt_url = response.urljoin(nxt)
                if nxt_url not in self.seen_pages:
                    self.seen_pages.add(nxt_url)
                    yield self._req(nxt_url, self.parse)
                    break

    def _extract_body_text(self, response) -> str:
        sel = (self.text_selector or "").strip()
        if sel and sel not in {"::text", "body ::text"}:
            nodes = response.css(sel).getall()
            joined = " ".join(t.strip() for t in nodes if t and t.strip())
            if len(joined) >= 40:
                return joined

        main_nodes = response.xpath(
            "//main//text()[not(ancestor::script) and not(ancestor::style) and not(ancestor::noscript) and not(ancestor::nav) and not(ancestor::footer)]"
            " | //article//text()[not(ancestor::script) and not(ancestor::style) and not(ancestor::noscript)]"
        ).getall()
        main_txt = " ".join(t.strip() for t in main_nodes if t and t.strip())
        if len(main_txt) >= 60:
            return main_txt

        fallback = response.xpath(
            "//text()[not(ancestor::script) and not(ancestor::style) and not(ancestor::noscript) "
            "and not(ancestor::header) and not(ancestor::nav) and not(ancestor::footer)]"
        ).getall()
        return " ".join(t.strip() for t in fallback if t and t.strip())

    def parse_post(self, response):
        h1 = response.css("h1::text").get()
        title = h1.strip() if h1 else ""
        ld_text, ld_images, ld_posted = extract_jsonld_listing_text(response.text)
        body_text = self._extract_body_text(response)

        parts = [p for p in (title, ld_text, body_text) if p]
        full_text = ". ".join(parts)

        posted_dt = ld_posted
        if posted_dt is None:
            for raw_dt in response.css(
                "time::attr(datetime), time::text, .created-date::text, .day::text, "
                "[class*='date']::text, [class*='time']::text"
            ).getall():
                posted_dt = parse_vn_date(raw_dt)
                if posted_dt is not None:
                    break

        page_url = response.meta.get("page_url")
        if posted_dt is not None and page_url:
            self.page_dates[page_url].append(posted_dt)
            if should_stop_for_stale_page(self.page_dates[page_url]):
                self.stop_pagination = True

        scope = self.image_selector if self.image_selector and "::attr" not in self.image_selector else ""
        images = list(ld_images)
        for u in extract_clean_images(response, scope):
            if u not in images:
                images.append(u)
        if not images and self.image_selector:
            for u in response.css(self.image_selector).getall():
                if u and not any(ign in u.lower() for ign in IGNORED_IMAGE_PATTERNS):
                    full_u = response.urljoin(u)
                    if full_u not in images:
                        images.append(full_u)

        contact_sig = extract_contact_signals(response)

        yield RawPostItem(
            source_name=self.source_name,
            url=response.url,
            text=full_text[:5000],
            images=images[:8],
            posted_at=posted_dt.isoformat() if posted_dt else None,
            contact_phone=contact_sig["contact_phone"],
            contact_name=contact_sig["contact_name"],
            zalo_url=contact_sig["zalo_url"],
        )
