"""Tải và lưu trữ nhị phân ảnh phòng trọ (BYTEA), snapshot thu thập và dữ liệu ML có thật."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
from pathlib import Path
from typing import Callable

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import CrawlRawSnapshot, Listing, ListingMediaBlob, MLTrainingCorpus
from .serializers import clean_listing_images

log = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIN_IMAGE_BYTES = 1024
DEFAULT_IMAGE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}


def _default_image_fetcher(url: str, cookies: dict[str, str] | None = None) -> tuple[bytes, str]:
    headers = dict(DEFAULT_IMAGE_HEADERS)
    if "fbcdn" in url or "facebook" in url:
        headers["Referer"] = "https://www.facebook.com/"
    with httpx.Client(headers=headers, cookies=cookies or None, follow_redirects=True, timeout=15.0) as client:
        resp = client.get(url)
        resp.raise_for_status()
        ct = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip().lower()
        return resp.content, ct


def _cookies_for_storage(cookies_path: str | None) -> dict[str, str]:
    if not cookies_path:
        return {}
    p = Path(cookies_path)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        accounts = raw.get("accounts")
        if isinstance(accounts, list) and accounts:
            # Ưu tiên tài khoản LIVE để tải ảnh fbcdn
            ordered = sorted(
                (a for a in accounts if isinstance(a, dict)),
                key=lambda a: (0 if a.get("live_status") == "live" else (1 if a.get("live_status") != "die" else 2)),
            )
            for acc in ordered:
                items = (acc.get("storage_state") or {}).get("cookies", [])
                parsed = {c["name"]: c["value"] for c in items if isinstance(c, dict) and c.get("name") and c.get("value")}
                if parsed.get("c_user") or parsed.get("xs"):
                    return parsed
        items = raw.get("cookies", [])
        return {c["name"]: c["value"] for c in items if isinstance(c, dict) and c.get("name") and c.get("value")}
    except Exception:
        return {}


def _is_valid_image_bytes(data: bytes, content_type: str) -> bool:
    if not data or len(data) < MIN_IMAGE_BYTES or len(data) > MAX_IMAGE_BYTES:
        return False
    if not content_type.startswith("image/"):
        return False
    if "svg" in content_type:
        return False
    return True


def cache_remote_images(
    db: Session,
    listing: Listing,
    urls: list[str] | None = None,
    *,
    cookies_path: str | None = None,
    max_images: int = 12,
    fetcher: Callable[[str], tuple[bytes, str]] | None = None,
) -> list[str]:
    """Tải ảnh ngoại vi thật về bảng BYTEA listing_media_blobs và trả danh sách URL nội bộ /api/media/{id}."""
    candidates = clean_listing_images(urls if urls is not None else (listing.images or []))
    if not candidates:
        return []

    cookies = _cookies_for_storage(cookies_path) if fetcher is None else {}
    resolved: list[str] = []
    seen_out: set[str] = set()

    for url in candidates[: max_images * 2]:
        if url.startswith(("/api/media/", "/uploads/", "/rooms/")):
            if url not in seen_out:
                seen_out.add(url)
                resolved.append(url)
            if len(resolved) >= max_images:
                break
            continue
        if not url.startswith(("http://", "https://")):
            continue
        existing_by_url = db.query(ListingMediaBlob).filter_by(listing_id=listing.id, source_url=url[:500]).first()
        if existing_by_url is not None:
            media_url = f"/api/media/{existing_by_url.id}"
            if media_url not in seen_out:
                seen_out.add(media_url)
                resolved.append(media_url)
            if len(resolved) >= max_images:
                break
            continue
        try:
            data, ct = fetcher(url) if fetcher else _default_image_fetcher(url, cookies=cookies)
        except Exception as exc:
            log.debug("Không tải được ảnh %s: %s", url, exc)
            continue
        if not _is_valid_image_bytes(data, ct):
            continue

        digest = hashlib.sha256(data).hexdigest()
        blob = db.query(ListingMediaBlob).filter_by(sha256=digest).first()
        if blob is None:
            candidate = ListingMediaBlob(
                listing_id=listing.id,
                source_url=url[:500],
                sha256=digest,
                content_type=ct[:80],
                size_bytes=len(data),
                data=data,
            )
            try:
                with db.begin_nested():
                    db.add(candidate)
                    db.flush()
                blob = candidate
            except IntegrityError:
                blob = db.query(ListingMediaBlob).filter_by(sha256=digest).first()
                if blob is None:
                    continue

        media_url = f"/api/media/{blob.id}"
        if media_url not in seen_out:
            seen_out.add(media_url)
            resolved.append(media_url)
        if len(resolved) >= max_images:
            break

    if resolved:
        listing.images = resolved
        db.commit()
    return resolved


def save_raw_snapshot(
    db: Session,
    *,
    source_id: int,
    url: str,
    payload: bytes | str,
    run_id: int | None = None,
    status_code: int = 200,
) -> CrawlRawSnapshot:
    """Lưu snapshot HTML/JSON nén gzip (chống trùng theo source_id + content_hash)."""
    raw_bytes = payload.encode("utf-8", errors="replace") if isinstance(payload, str) else payload
    digest = hashlib.sha256(raw_bytes).hexdigest()
    existing = db.query(CrawlRawSnapshot).filter_by(source_id=source_id, content_hash=digest).first()
    if existing is not None:
        return existing
    compressed = gzip.compress(raw_bytes, compresslevel=6)
    snap = CrawlRawSnapshot(
        run_id=run_id,
        source_id=source_id,
        url=url[:500],
        content_hash=digest,
        raw_html_or_json=compressed,
        status_code=status_code,
    )
    try:
        with db.begin_nested():
            db.add(snap)
            db.flush()
        db.commit()
        db.refresh(snap)
        return snap
    except IntegrityError:
        existing = db.query(CrawlRawSnapshot).filter_by(source_id=source_id, content_hash=digest).first()
        if existing is not None:
            return existing
        raise


def record_ml_corpus(
    db: Session,
    *,
    listing_id: int | None,
    text: str,
    extracted_json: dict,
    label_intent: str = "rental_offer",
    confidence: float = 1.0,
    source_type: str = "crawl",
) -> MLTrainingCorpus:
    row = MLTrainingCorpus(
        listing_id=listing_id,
        text=text,
        label_intent=label_intent,
        extracted_json=extracted_json,
        confidence=confidence,
        source_type=source_type,
    )
    db.add(row)
    return row

