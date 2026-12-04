"""Kéo bù SĐT, tên người đăng và trạng thái Zalo trực tiếp từ API chi tiết Chợ Tốt & HTML gốc cho tin cũ thiếu SĐT."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from parsel import Selector  # noqa: E402
from sqlalchemy import func  # noqa: E402

from app.contact_utils import extract_contact_info, normalize_vn_phone  # noqa: E402
from app.db import SessionLocal, engine, ensure_listing_contact_columns  # noqa: E402
from app.models import Listing, ListingSource  # noqa: E402

_CHOTOT_ID_RE = re.compile(r"(?:chotot\.com|nhatot\.com)/.*?[/\-](\d{6,15})\.htm", re.I)
_SKIP_HTML_DOMAINS = ("helprentdanang.com", "muaban.net", "facebook.com", "fb.com")
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
}


def _extract_html_signals(html: str) -> tuple[str | None, str | None, str | None]:
    sel = Selector(text=html)
    body_xpath = "//*[not(ancestor-or-self::header) and not(ancestor-or-self::footer) and not(ancestor-or-self::nav)]"

    phones: list[str] = []
    zalo_url: str | None = None
    name: str | None = None

    for href in sel.xpath(f"{body_xpath}/self::a[starts-with(@href, 'tel:')]/@href").getall():
        clean, _ = normalize_vn_phone(href)
        if clean and clean not in phones:
            phones.append(clean)

    for attr_val in sel.xpath(f"{body_xpath}/@data-phone | {body_xpath}/@data-raw | {body_xpath}/@data-mobile").getall():
        clean, _ = normalize_vn_phone(attr_val)
        if clean and clean not in phones:
            phones.append(clean)

    for zl in sel.xpath(f"{body_xpath}/self::a[contains(@href, 'zalo.me/')]/@href | {body_xpath}/@data-zalo").getall():
        zl_s = str(zl or "").strip()
        if not zl_s:
            continue
        if "zalo.me/" in zl_s.lower():
            if not zalo_url:
                zalo_url = zl_s if zl_s.startswith("http") else f"https://{zl_s.lstrip('/')}"
            clean, _ = normalize_vn_phone(zl_s)
            if clean and clean not in phones:
                phones.append(clean)
        else:
            clean, kind = normalize_vn_phone(zl_s)
            if clean and clean not in phones:
                phones.append(clean)
            if clean and kind == "mobile" and not zalo_url:
                zalo_url = f"https://zalo.me/{clean}"

    for nm in sel.css(".author-name::text, .seller-name::text, .contact-name::text").getall():
        cleaned = " ".join(str(nm).split()).strip()
        if 2 <= len(cleaned) <= 80:
            name = cleaned
            break

    return (phones[0] if phones else None), name, zalo_url


async def _fetch_one(
    sem: asyncio.Semaphore,
    client: httpx.AsyncClient,
    lid: int,
    url: str,
    desc: str,
    cur_name: str | None,
) -> dict | None:
    async with sem:
        try:
            if m_ct := _CHOTOT_ID_RE.search(url):
                list_id = m_ct.group(1)
                r = await client.get(f"https://gateway.chotot.com/v1/public/ad-listing/{list_id}")
                if r.status_code != 200:
                    return None
                ad = (r.json() or {}).get("ad") or {}
                if not isinstance(ad, dict):
                    return None
                raw_phone = ad.get("phone") or ad.get("contact_phone")
                acc_name = str(ad.get("account_name") or ad.get("full_name") or "").strip() or cur_name
                body_extra = str(ad.get("body") or "")
                info = extract_contact_info(
                    f"{desc}\n{body_extra}",
                    explicit_phone=str(raw_phone) if raw_phone else None,
                    explicit_name=acc_name,
                )
                if not info["contact_phone"]:
                    return None
                return {
                    "id": lid,
                    "contact_phone": info["contact_phone"],
                    "contact_name": info["contact_name"],
                    "has_zalo": bool(info["has_zalo"]),
                    "zalo_status": info["zalo_status"],
                    "zalo_url": info["zalo_url"],
                }

            low_url = url.lower()
            if any(dom in low_url for dom in _SKIP_HTML_DOMAINS):
                return None

            r_html = await client.get(url, follow_redirects=True)
            if r_html.status_code != 200 or not r_html.text:
                return None
            p_html, n_html, z_html = _extract_html_signals(r_html.text)
            info = extract_contact_info(
                desc,
                explicit_phone=p_html,
                explicit_zalo_url=z_html,
                explicit_name=n_html or cur_name,
            )
            if not info["contact_phone"] and not info["has_zalo"]:
                return None
            return {
                "id": lid,
                "contact_phone": info["contact_phone"],
                "contact_name": info["contact_name"],
                "has_zalo": bool(info["has_zalo"]),
                "zalo_status": info["zalo_status"],
                "zalo_url": info["zalo_url"],
            }
        except Exception:
            return None


async def run_enrichment(concurrency: int = 12, skip_chotot: bool = False) -> dict:
    ensure_listing_contact_columns(engine)

    targets: list[tuple[int, str, str, str | None]] = []
    seen_lids: set[int] = set()
    with SessionLocal() as db:
        rows = (
            db.query(Listing.id, ListingSource.url, Listing.description, Listing.contact_name)
            .join(ListingSource, ListingSource.listing_id == Listing.id)
            .filter(Listing.status == "active", Listing.contact_phone.is_(None))
            .order_by(Listing.id.desc())
            .all()
        )
        for lid, url, desc, cname in rows:
            if lid in seen_lids or not url:
                continue
            low = url.lower()
            if skip_chotot and ("nhatot.com" in low or "chotot.com" in low):
                continue
            if any(dom in low for dom in _SKIP_HTML_DOMAINS) and not _CHOTOT_ID_RE.search(url):
                continue
            seen_lids.add(lid)
            targets.append((lid, url, desc or "", cname))

    print(f"TARGETS_TO_FETCH: {len(targets)}", flush=True)
    sem = asyncio.Semaphore(concurrency)
    enriched_total = 0
    processed = 0

    limits = httpx.Limits(max_connections=concurrency + 6, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(timeout=10.0, headers=_HEADERS, limits=limits) as client:
        for start in range(0, len(targets), 300):
            slice_targets = targets[start : start + 300]
            results = await asyncio.gather(
                *(_fetch_one(sem, client, lid, url, desc, cname) for lid, url, desc, cname in slice_targets)
            )
            updates = [r for r in results if r is not None]
            processed += len(slice_targets)
            if updates:
                with SessionLocal() as db:
                    db.bulk_update_mappings(Listing, updates)
                    db.commit()
                enriched_total += len(updates)
            print(f"[{processed}/{len(targets)}] newly_enriched={len(updates)} cumulative={enriched_total}", flush=True)

    with SessionLocal() as db:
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
        "targets_checked": len(targets),
        "newly_enriched": enriched_total,
        "active_total": active_total,
        "active_with_phone": with_phone,
        "active_with_zalo": with_zalo,
        "zalo_confirmed": zalo_confirmed,
        "zalo_probable": zalo_probable,
    }
    print("ENRICH_SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    asyncio.run(run_enrichment(skip_chotot="--skip-chotot" in sys.argv))
