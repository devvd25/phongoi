"""Luồng xử lý một tin thô: làm sạch -> trích xuất -> gộp trùng -> chấm rủi ro -> lưu -> đánh chỉ mục."""

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx
from pydantic import BaseModel
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from . import search
from .catalog import find_districts, norm
from .config import settings
from .contact_utils import extract_contact_info
from .db import utcnow
from .extract import extract, extract_rule
from .geo import approx_location
from .media_store import record_ml_corpus
from .ml_classifier import classify_post
from .models import (
    CrawlRawSnapshot,
    ExtractionIssue,
    FbCrawledPost,
    Listing,
    ListingMediaBlob,
    ListingPriceHistory,
    ListingSource,
    MLTrainingCorpus,
    Report,
    SavedListing,
)
from .risk import apply as apply_risk
from .risk import quality
from .search import index_listing
from .serializers import clean_listing_images

log = logging.getLogger(__name__)


def _to_naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class RawPost(BaseModel):
    source_name: str
    url: str
    text: str
    images: list[str] = []
    posted_at: datetime | None = None
    poster_account_age_days: int | None = None
    contact_phone: str | None = None
    contact_name: str | None = None
    zalo_url: str | None = None


RELEVANT = ("phong", "tro", "thue", "can ho", "o ghep", "studio")
OUTSIDE_DANANG = (
    "ha noi",
    "ho chi minh",
    "sai gon",
    "quang nam",
    "hoi an",
    "thua thien hue",
    "thanh pho hue",
    "nha trang",
    "can tho",
    "hai phong",
)


def is_relevant(text: str) -> bool:
    n = norm(text)
    return len(n) >= 40 and any(k in n for k in RELEVANT)


def is_expired_or_stale_post(
    text: str,
    max_age_days: int = settings.max_post_age_days,
    posted_at: datetime | None = None,
) -> tuple[bool, str]:
    """Phát hiện và loại bỏ các tin đăng đã hết hạn hiển thị hoặc cũ quá ngưỡng max_age_days."""
    import re
    from .extract import strip_crawled_noise

    norm_dt = _to_naive_utc(posted_at)
    if norm_dt is not None and norm_dt < utcnow() - timedelta(days=max_age_days):
        return True, f"Tin đăng quá {max_age_days} ngày"

    cleaned = strip_crawled_noise(text or "")
    n = norm(cleaned)

    if re.search(
        r"\b(?:tin\s+dang\s+nay\s+da\s+het\s+han|tin\s+dang\s+da\s+qua\s+han|tin\s+da\s+het\s+han|da\s+cho\s+thue\s+(?:het|xong)|ngung\s+cho\s+thue|da\s+co\s+nguoi\s+thue|khong\s+con\s+trong)\b",
        n,
    ):
        return True, "Tin đăng đã hết hạn trên trang gốc"

    if m := re.search(r"\b(?:cap\s+nhat|dang)\s*:?\s*(\d+)\s*nam\s+truoc\b", n):
        return True, f"Tin đăng đã cũ ({m.group(1)} năm trước)"

    if m := re.search(r"\b\d{1,2}/\d{1,2}/(201\d|202[0-5])\b", n):
        return True, f"Tin đăng cũ từ năm {m.group(1)}"

    return False, ""


def is_danang_post(raw: RawPost) -> bool:
    text = norm(raw.text)
    explicitly_local = "da nang" in text or bool(find_districts(raw.text))
    if not explicitly_local and any(place in text for place in OUTSIDE_DANANG):
        return False
    return explicitly_local or "da nang" in norm(raw.source_name)


def normalized_post_content_hash(text: str) -> str:
    """Băm SHA-256 văn bản đã chuẩn hóa để tự động bắt trùng nội dung copy-paste chéo nhóm."""
    import re
    from .extract import strip_crawled_noise

    cleaned = strip_crawled_noise(text or "")
    canonical = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", norm(cleaned))).strip()
    if not canonical:
        canonical = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _tokens(text: str) -> set[str]:
    import re
    from .extract import strip_crawled_noise

    cleaned = strip_crawled_noise(text or "")
    stop = {"cho", "thue", "phong", "tro", "can", "nang", "quan", "phuong", "duong", "thang", "dong", "gia", "apartment", "tai"}
    return {w for w in re.split(r"[^a-z0-9/]+", norm(cleaned[:450])) if len(w) > 2 and w not in stop}


_GENERIC_TITLES = {
    "apartment tai da nang",
    "phong tro da nang",
    "can ho tai da nang",
    "cho thue phong tro",
    "cho thue can ho",
    "phong tro",
    "can ho",
}


def is_specific_post_url(url: str | None) -> bool:
    """Chỉ coi URL là định danh tin đơn lẻ khi đường dẫn chứa mã bài / trang chi tiết (không phải trang chủ hay danh mục)."""
    import re
    from urllib.parse import urlparse

    if not url:
        return False
    base = str(url).strip().split("#")[0].split("?")[0].rstrip("/")
    parsed = urlparse(base)
    path = (parsed.path or "").strip("/")
    if not path:
        return False
    low = base.lower()
    if re.search(r"(?:chotot\.com|nhatot\.com)/.*?[/\-]\d{6,15}\.htm$", low):
        return True
    if re.search(r"muaban\.net/.*?-id\d{6,15}$", low):
        return True
    if re.search(r"facebook\.com/.*?/(?:posts|permalink)/\d+", low):
        return True
    if "/rentals/" in low and path.count("/") >= 3:
        return True
    if "/property/" in low and path.count("/") >= 1:
        return True
    if re.search(r"(?:\.html?$|\d{4,})", path):
        return True
    return False


def canonical_source_key(url: str | None) -> str:
    """Chuẩn hóa URL gốc về khóa định danh duy nhất (chỉ áp dụng cho URL bài chi tiết, bỏ qua URL trang chủ/danh mục)."""
    import re

    if not is_specific_post_url(url):
        return ""
    base = str(url).strip().split("#")[0].split("?")[0].rstrip("/")
    low = base.lower()
    if m_ct := re.search(r"(?:chotot\.com|nhatot\.com)/.*?[/\-](\d{6,15})\.htm$", low):
        return f"chotot:{m_ct.group(1)}"
    if m_mb := re.search(r"muaban\.net/.*?-id(\d{6,15})$", low):
        return f"muaban:{m_mb.group(1)}"
    low = re.sub(r"^http://", "https://", low)
    low = re.sub(r"^https://(?:www\.|web\.|m\.)facebook\.com/", "https://facebook.com/", low)
    return low


def find_duplicate_by_url(db: Session, url: str | None) -> Listing | None:
    """Bắt trùng tuyệt đối theo URL / mã bài đăng gốc trước khi tốn lượt gọi LLM."""
    import re

    if not is_specific_post_url(url):
        return None
    base = str(url).strip().split("#")[0].split("?")[0].rstrip("/")
    low = base.lower()

    q = db.query(Listing).join(ListingSource, ListingSource.listing_id == Listing.id).filter(Listing.status != "hidden")
    if m_ct := re.search(r"(?:chotot\.com|nhatot\.com)/.*?[/\-](\d{6,15})\.htm$", low):
        lid_code = m_ct.group(1)
        q = q.filter(
            or_(
                ListingSource.url.like(f"%/{lid_code}.htm%"),
                ListingSource.url.like(f"%-{lid_code}.htm%"),
            )
        )
    elif m_mb := re.search(r"muaban\.net/.*?-id(\d{6,15})$", low):
        mb_code = m_mb.group(1)
        q = q.filter(ListingSource.url.like(f"%-id{mb_code}%"))
    else:
        q = q.filter(
            or_(
                ListingSource.url == base,
                ListingSource.url == base + "/",
                ListingSource.url.like(base + "?%"),
            )
        )
    return q.order_by(Listing.id.asc()).first()


def find_duplicate(
    db: Session,
    district: str | None,
    price: int,
    text: str,
    street: str | None = None,
    area: float | None = None,
    title: str | None = None,
    image_fingerprint: str | None = None,
) -> Listing | None:
    """Tin trùng: khớp hash nội dung, ảnh, tiêu đề đặc trưng, hoặc Jaccard mô tả ≥ 72% cùng khu vực & giá ±5%."""
    eff_district = district or "Hải Châu"
    cands = (
        db.query(Listing)
        .filter(
            Listing.district == eff_district,
            Listing.price.between(int(price * 0.95), int(price * 1.05)),
            Listing.posted_at >= utcnow() - timedelta(days=60),
            Listing.status != "hidden",
        )
        .order_by(Listing.id.asc())
        .all()
    )
    if not cands:
        return None

    raw_hash = normalized_post_content_hash(text)
    tk = _tokens(text)
    norm_title = norm(title or "").strip()
    meaningful_title = len(norm_title) >= 20 and norm_title not in _GENERIC_TITLES

    for c in cands:
        # 1. Khớp tuyệt đối nội dung đã chuẩn hóa (bất kể street/area thiếu ở 1 trong 2 lần bóc)
        if c.description and normalized_post_content_hash(c.description) == raw_hash:
            return c

        # 2. Khớp vân tay ảnh thật + không lệch diện tích
        if image_fingerprint and c.image_fingerprint and c.image_fingerprint == image_fingerprint:
            if not (area and c.area and abs(c.area - area) > 3):
                return c

        # 3. Khớp tiêu đề đặc trưng cùng quận & giá
        if meaningful_title and norm(c.title or "").strip() == norm_title:
            if not (area and c.area and abs(c.area - area) > 3):
                return c

        if street and c.street and c.street != street:
            continue
        if area and c.area and abs(c.area - area) > 2:
            continue

        # So sánh trực tiếp mô tả gốc (không ghép c.title làm dịch cửa sổ [:450])
        desc_tokens = _tokens(c.description or "")
        other = desc_tokens if desc_tokens else _tokens(f"{c.title or ''}. {c.description or ''}")
        if not tk or not other:
            continue
        union_len = len(tk | other)
        jaccard = len(tk & other) / union_len if union_len else 0.0
        strong_key_match = bool(street and c.street and c.street == street and area and c.area and abs(c.area - area) <= 2)
        overlap = len(tk & other) / min(len(tk), len(other))
        if jaccard >= 0.72 or (strong_key_match and (jaccard >= 0.45 or overlap >= 0.65)):
            return c
    return None


def _enrich_duplicate_listing(
    db: Session,
    dup: Listing,
    raw: RawPost,
    post_dt: datetime,
    contact: dict,
    price: int | None = None,
    area: float | None = None,
) -> dict:
    new_key = canonical_source_key(raw.url)
    existing_keys = {canonical_source_key(s.url) for s in dup.sources if s.url}
    if not new_key or new_key not in existing_keys:
        dup.sources.append(ListingSource(source_name=raw.source_name, url=raw.url, raw_text=raw.text, posted_at=post_dt))
        existing_keys.add(new_key)
    dup.source_count = max(1, len({k for k in existing_keys if k}) or len(dup.sources))

    if contact["contact_phone"] and not dup.contact_phone:
        dup.contact_phone = contact["contact_phone"]
        dup.has_zalo = contact["has_zalo"]
        dup.zalo_status = contact["zalo_status"]
        dup.zalo_url = contact["zalo_url"]
    elif (
        contact["zalo_status"] == "confirmed"
        and dup.zalo_status != "confirmed"
        and (not contact["contact_phone"] or contact["contact_phone"] == dup.contact_phone)
    ):
        dup.has_zalo = True
        dup.zalo_status = "confirmed"
        dup.zalo_url = contact["zalo_url"] or (f"https://zalo.me/{dup.contact_phone}" if dup.contact_phone else None)
    if contact["contact_name"] and not dup.contact_name:
        dup.contact_name = contact["contact_name"]
    if raw.images and not dup.images:
        dup.images = raw.images
        dup.image_fingerprint = hashlib.md5(raw.images[0].encode()).hexdigest()
        dup.quality_score = quality(dup)
    if area and not dup.area:
        dup.area = area
        dup.quality_score = quality(dup)
    if price and dup.price != price:
        db.add(ListingPriceHistory(listing_id=dup.id, price=price, area=area or dup.area, source_name=raw.source_name))
    db.commit()
    index_listing(dup)
    return {"status": "duplicate", "listing_id": dup.id}


import time


def process_raw(db: Session, raw: RawPost) -> dict:
    t0 = time.perf_counter()
    res = _process_raw_core(db, raw)
    try:
        from .live_system import record_trace_from_process_raw

        record_trace_from_process_raw(db, raw, res, elapsed_ms=round((time.perf_counter() - t0) * 1000))
    except Exception:
        pass
    return res


def _process_raw_core(db: Session, raw: RawPost) -> dict:
    raw.images = clean_listing_images(raw.images)
    if not is_relevant(raw.text):
        return {"status": "rejected", "stage": "clean"}
    expired, exp_reason = is_expired_or_stale_post(raw.text, max_age_days=settings.max_post_age_days, posted_at=raw.posted_at)
    if expired:
        return {"status": "rejected", "stage": "clean", "reason": exp_reason}
    cls = classify_post(raw.text)
    if not cls["is_rental"]:
        reason_label = "Tin tìm phòng" if cls["intent"] == "room_seeker" else "Tin spam / dịch vụ"
        return {"status": "rejected", "stage": "clean", "reason": f"Loại bởi ML CPU: {reason_label} ({cls['intent']})"}
    if not is_danang_post(raw):
        return {"status": "rejected", "stage": "scope", "reason": "Ngoài phạm vi Đà Nẵng"}

    post_dt = _to_naive_utc(raw.posted_at) or utcnow()
    contact = extract_contact_info(
        raw.text,
        explicit_phone=raw.contact_phone,
        explicit_zalo_url=raw.zalo_url,
        explicit_name=raw.contact_name,
    )

    # 1. Bắt trùng tức thì theo URL / ID bài gốc trước khi gọi LLM (tiết kiệm token & triệt tiêu trùng lặp nguồn)
    url_dup = find_duplicate_by_url(db, raw.url)
    if url_dup:
        rule_ex = extract_rule(raw.text)
        return _enrich_duplicate_listing(db, url_dup, raw, post_dt, contact, price=rule_ex.price, area=rule_ex.area)

    ex = extract(raw.text)
    if ex.contact_phone or ex.contact_name or ex.has_zalo:
        contact = extract_contact_info(
            raw.text,
            explicit_phone=raw.contact_phone or ex.contact_phone,
            explicit_zalo_url=raw.zalo_url,
            explicit_name=raw.contact_name or ex.contact_name,
            explicit_has_zalo=True if ex.has_zalo else None,
        )
    summary_items = list(ex.summary) if isinstance(ex.summary, list) else ([str(ex.summary)] if ex.summary else [])
    if cls["is_broker"] and not any("Môi giới" in s for s in summary_items):
        summary_items.append("Nguồn đăng: Môi giới / Hệ thống")
    ex.summary = summary_items
    if ex.price is None:
        db.add(ExtractionIssue(snippet=raw.text[:300], reason="Thiếu giá", payload=ex.model_dump()))
        db.commit()
        return {"status": "rejected", "stage": "extract", "reason": "Thiếu giá"}

    first_raw_img = raw.images[0] if raw.images else ""
    img_fp = (
        hashlib.md5(first_raw_img.encode()).hexdigest()
        if first_raw_img and not str(first_raw_img).startswith("/rooms/")
        else None
    )
    dup = find_duplicate(
        db,
        ex.district,
        ex.price,
        raw.text,
        ex.street,
        ex.area,
        title=ex.title,
        image_fingerprint=img_fp,
    )
    if dup:
        return _enrich_duplicate_listing(db, dup, raw, post_dt, contact, price=ex.price, area=ex.area)

    address = ", ".join(x for x in (ex.address, ex.district, "Đà Nẵng") if x)
    lat, lng = approx_location(ex.district, address)
    listing = Listing(
        title=ex.title,
        description=raw.text,
        price=ex.price,
        area=ex.area,
        district=ex.district or "Hải Châu",
        street=ex.street,
        address=address,
        lat=lat,
        lng=lng,
        room_type=ex.room_type,
        max_people=ex.max_people,
        amenities=ex.amenities,
        deposit_months=ex.deposit_months,
        electricity_price=ex.electricity_price,
        water_price=ex.water_price,
        images=raw.images,
        image_fingerprint=hashlib.md5(raw.images[0].encode()).hexdigest() if raw.images else None,
        contact_phone=contact["contact_phone"],
        contact_name=contact["contact_name"],
        has_zalo=contact["has_zalo"],
        zalo_status=contact["zalo_status"],
        zalo_url=contact["zalo_url"],
        poster_account_age_days=raw.poster_account_age_days,
        ai_summary=ex.summary,
        posted_at=post_dt,
        sources=[ListingSource(source_name=raw.source_name, url=raw.url, raw_text=raw.text, posted_at=post_dt)],
    )
    db.add(listing)
    db.flush()
    listing.quality_score = quality(listing)
    apply_risk(db, listing)
    db.add(ListingPriceHistory(listing_id=listing.id, price=listing.price, area=listing.area, source_name=raw.source_name))
    record_ml_corpus(
        db,
        listing_id=listing.id,
        text=raw.text,
        extracted_json=ex.model_dump(),
        label_intent="rental_offer",
        confidence=1.0,
        source_type="crawl",
    )
    db.commit()
    index_listing(listing)
    return {"status": "new", "listing_id": listing.id, "risk_level": listing.risk_level, "engine": ex.engine}


def _default_url_checker(url: str) -> tuple[int, str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    }
    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=10.0) as client:
            resp = client.get(url)
            return resp.status_code, resp.text[:4000]
    except Exception:
        return 0, ""


def archive_expired_listings(
    db: Session,
    *,
    max_age_days: int = settings.max_post_age_days,
    verify_live_urls: bool = False,
    url_checker: Callable[[str], tuple[int, str]] | None = None,
    reindex: bool = True,
    batch_limit: int = 80,
) -> dict:
    """Tự động ẩn tin thu thập quá max_age_days ngày, chứa dấu hiệu hết hạn, hoặc link gốc đã chết."""
    cutoff = utcnow() - timedelta(days=max_age_days)
    active_crawled = (
        db.query(Listing)
        .filter(Listing.status == "active", Listing.owner_id.is_(None))
        .all()
    )
    archived_stale = 0
    archived_dead_urls = 0
    changed: list[Listing] = []
    checker = url_checker or _default_url_checker
    checked_urls = 0

    for item in active_crawled:
        posted = _to_naive_utc(item.posted_at)
        expired_text, _ = is_expired_or_stale_post(f"{item.title or ''}. {item.description or ''}", max_age_days=max_age_days)
        if (posted is not None and posted < cutoff) or expired_text:
            item.status = "hidden"
            archived_stale += 1
            changed.append(item)
            continue

        if verify_live_urls and checked_urls < batch_limit:
            http_urls = [s.url for s in (item.sources or []) if (s.url or "").startswith(("http://", "https://"))]
            if http_urls and "facebook.com" not in http_urls[0]:
                checked_urls += 1
                code, body = checker(http_urls[0])
                dead_body, _ = is_expired_or_stale_post(body, max_age_days=max_age_days) if body else (False, "")
                if code in (404, 410) or dead_body:
                    item.status = "hidden"
                    archived_dead_urls += 1
                    changed.append(item)

    if changed:
        db.commit()
        if reindex:
            for item in changed:
                try:
                    index_listing(item)
                except Exception as exc:
                    log.debug("ES sync bỏ qua cho listing %s: %s", item.id, exc)

    return {"archived": archived_stale + archived_dead_urls, "stale_or_expired": archived_stale, "dead_urls": archived_dead_urls}


def purge_expired_listings(
    db: Session,
    *,
    delete_after_days: int = settings.hard_delete_age_days,
    reindex: bool = True,
) -> dict:
    """Tự động xóa vĩnh viễn các tin thu thập (không phải tin chính chủ) cũ quá delete_after_days ngày."""
    cutoff = utcnow() - timedelta(days=delete_after_days)
    stale_rows = (
        db.query(Listing)
        .filter(
            Listing.owner_id.is_(None),
            or_(
                and_(Listing.posted_at.is_not(None), Listing.posted_at < cutoff),
                and_(Listing.posted_at.is_(None), Listing.created_at < cutoff),
            ),
        )
        .all()
    )
    del_ids = [int(row.id) for row in stale_rows]

    if del_ids:
        db.query(FbCrawledPost).filter(FbCrawledPost.listing_id.in_(del_ids)).delete(synchronize_session=False)
        db.query(MLTrainingCorpus).filter(MLTrainingCorpus.listing_id.in_(del_ids)).update(
            {"listing_id": None}, synchronize_session=False
        )
        db.query(SavedListing).filter(SavedListing.listing_id.in_(del_ids)).delete(synchronize_session=False)
        db.query(Report).filter(Report.listing_id.in_(del_ids)).delete(synchronize_session=False)
        db.query(ListingMediaBlob).filter(ListingMediaBlob.listing_id.in_(del_ids)).delete(synchronize_session=False)
        db.query(ListingPriceHistory).filter(ListingPriceHistory.listing_id.in_(del_ids)).delete(synchronize_session=False)
        db.query(ListingSource).filter(ListingSource.listing_id.in_(del_ids)).delete(synchronize_session=False)
        db.query(Listing).filter(Listing.id.in_(del_ids)).delete(synchronize_session=False)

    deleted_fb_posts = (
        db.query(FbCrawledPost)
        .filter(
            or_(
                and_(FbCrawledPost.posted_at.is_not(None), FbCrawledPost.posted_at < cutoff),
                and_(FbCrawledPost.posted_at.is_(None), FbCrawledPost.first_seen_at < cutoff),
            )
        )
        .delete(synchronize_session=False)
    )
    deleted_snapshots = (
        db.query(CrawlRawSnapshot)
        .filter(CrawlRawSnapshot.captured_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.commit()
    db.expunge_all()

    if reindex and del_ids:
        for lid in del_ids:
            try:
                search.delete_listing_from_index(lid)
            except Exception as exc:
                log.debug("ES delete bỏ qua cho listing %s: %s", lid, exc)

    return {
        "deleted_listings": len(del_ids),
        "deleted_crawled_posts": int(deleted_fb_posts or 0),
        "deleted_snapshots": int(deleted_snapshots or 0),
    }
