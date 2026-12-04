"""Backfill SĐT & trạng thái Zalo (Phương án 1A) tốc độ cao cho toàn bộ tin đăng hiện có trong DB."""

from __future__ import annotations

import gzip
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import func  # noqa: E402

from app.contact_utils import extract_contact_info, normalize_vn_phone  # noqa: E402
from app.db import SessionLocal, engine, ensure_listing_contact_columns  # noqa: E402
from app.models import CrawlRawSnapshot, Listing, ListingSource, User  # noqa: E402

_SNAP_TEL_RE = re.compile(r'href=["\']tel:([^"\']+)["\']', re.I)
_SNAP_ZALO_RE = re.compile(r"https?://(?:www\.)?zalo\.me/[+0-9A-Za-z._-]+", re.I)
_SNAP_JSON_PHONE_RE = re.compile(r'"(?:phone|contact_phone|telephone)"\s*:\s*"([^"]{8,25})"', re.I)


def _extract_from_snapshot_blob(blob: bytes | None) -> tuple[str | None, str | None]:
    if not blob:
        return None, None
    try:
        raw_bytes = gzip.decompress(blob) if blob[:2] == b"\x1f\x8b" else blob
        content = raw_bytes.decode("utf-8", errors="ignore")
    except Exception:
        return None, None

    phone: str | None = None
    zalo_url: str | None = None

    if m_zl := _SNAP_ZALO_RE.search(content):
        zalo_url = m_zl.group(0)
        phone, _ = normalize_vn_phone(zalo_url)

    if not phone:
        for m_tel in _SNAP_TEL_RE.finditer(content):
            clean, _ = normalize_vn_phone(m_tel.group(1))
            if clean:
                phone = clean
                break

    if not phone:
        for m_jp in _SNAP_JSON_PHONE_RE.finditer(content):
            clean, _ = normalize_vn_phone(m_jp.group(1))
            if clean:
                phone = clean
                break

    return phone, zalo_url


def run_backfill(batch_size: int = 1000) -> dict:
    ensure_listing_contact_columns(engine)
    scanned = 0
    updated = 0
    last_id = 0

    with SessionLocal() as db:
        owners = {
            u.id: (u.phone, u.full_name)
            for u in db.query(User).filter(User.phone.isnot(None)).all()
        }

        # Đọc trước bảng snapshot nếu số lượng nhỏ để tránh quét lặp unindexed url
        snap_by_url: dict[str, tuple[str | None, str | None]] = {}
        snap_count = db.query(func.count(CrawlRawSnapshot.id)).scalar() or 0
        if 0 < snap_count <= 3000:
            for snap_url, snap_blob in db.query(CrawlRawSnapshot.url, CrawlRawSnapshot.raw_html_or_json).all():
                if snap_url and snap_url not in snap_by_url:
                    p_s, z_s = _extract_from_snapshot_blob(snap_blob)
                    if p_s or z_s:
                        snap_by_url[snap_url] = (p_s, z_s)

        while True:
            batch = (
                db.query(
                    Listing.id,
                    Listing.title,
                    Listing.description,
                    Listing.owner_id,
                    Listing.contact_phone,
                    Listing.contact_name,
                    Listing.has_zalo,
                    Listing.zalo_status,
                    Listing.zalo_url,
                )
                .filter(Listing.id > last_id)
                .order_by(Listing.id.asc())
                .limit(batch_size)
                .all()
            )
            if not batch:
                break

            min_id = batch[0].id
            max_id = batch[-1].id
            last_id = max_id

            sources_by_lid: dict[int, list[tuple[str, str]]] = defaultdict(list)
            for s_lid, s_url, s_raw in (
                db.query(ListingSource.listing_id, ListingSource.url, ListingSource.raw_text)
                .filter(ListingSource.listing_id.between(min_id, max_id))
                .all()
            ):
                sources_by_lid[s_lid].append((s_url or "", s_raw or ""))

            updates: list[dict] = []
            for row in batch:
                scanned += 1
                owner_phone, owner_name = owners.get(row.owner_id, (None, None)) if row.owner_id else (None, None)
                combined_text = "\n".join(
                    part for part in [row.title, row.description, *(sr for _, sr in sources_by_lid.get(row.id, []))] if part
                )
                # Chỉ truyền explicit_zalo_url khi link zalo.me khác dạng tự sinh từ SĐT
                auto_zalo = f"https://zalo.me/{row.contact_phone}" if row.contact_phone else None
                preserved_zalo_url = row.zalo_url if (row.zalo_url and row.zalo_url != auto_zalo) else None
                info = extract_contact_info(
                    combined_text,
                    explicit_phone=row.contact_phone or owner_phone,
                    explicit_zalo_url=preserved_zalo_url,
                    explicit_name=row.contact_name or owner_name,
                )
                if not info["contact_phone"] and snap_by_url:
                    for u, _ in sources_by_lid.get(row.id, []):
                        if u in snap_by_url:
                            p_s, z_s = snap_by_url[u]
                            info = extract_contact_info(
                                row.description,
                                explicit_phone=p_s,
                                explicit_zalo_url=z_s,
                                explicit_name=info["contact_name"],
                            )
                            break

                new_phone = info["contact_phone"]
                new_name = info["contact_name"]
                new_has_zalo = bool(info["has_zalo"])
                new_status = info["zalo_status"]
                new_zalo_url = info["zalo_url"]

                if (
                    row.contact_phone != new_phone
                    or row.contact_name != new_name
                    or bool(row.has_zalo) != new_has_zalo
                    or (row.zalo_status or "none") != new_status
                    or row.zalo_url != new_zalo_url
                ):
                    updates.append(
                        {
                            "id": row.id,
                            "contact_phone": new_phone,
                            "contact_name": new_name,
                            "has_zalo": new_has_zalo,
                            "zalo_status": new_status,
                            "zalo_url": new_zalo_url,
                        }
                    )

            if updates:
                for chunk_start in range(0, len(updates), 250):
                    db.bulk_update_mappings(Listing, updates[chunk_start : chunk_start + 250])
                    db.commit()
                updated += len(updates)

        active_total = db.query(func.count(Listing.id)).filter(Listing.status == "active").scalar() or 0
        with_phone = (
            db.query(func.count(Listing.id))
            .filter(Listing.status == "active", Listing.contact_phone.isnot(None))
            .scalar()
            or 0
        )
        with_zalo = (
            db.query(func.count(Listing.id))
            .filter(Listing.status == "active", Listing.has_zalo.is_(True))
            .scalar()
            or 0
        )
        zalo_confirmed = (
            db.query(func.count(Listing.id))
            .filter(Listing.status == "active", Listing.zalo_status == "confirmed")
            .scalar()
            or 0
        )
        zalo_probable = (
            db.query(func.count(Listing.id))
            .filter(Listing.status == "active", Listing.zalo_status == "probable")
            .scalar()
            or 0
        )

    summary = {
        "scanned": scanned,
        "updated": updated,
        "active_total": active_total,
        "active_with_phone": with_phone,
        "active_with_zalo": with_zalo,
        "zalo_confirmed": zalo_confirmed,
        "zalo_probable": zalo_probable,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    run_backfill()
