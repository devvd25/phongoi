"""Gộp & xoá toàn bộ tin đăng trùng lặp hiện có trong DB (URL, hash mô tả, tiêu đề, ảnh) + dọn tin giả Unsplash."""

from __future__ import annotations

from collections import defaultdict
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dataclasses import dataclass
from datetime import datetime
from sqlalchemy import func, text  # noqa: E402

from app.catalog import norm  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Listing, ListingSource, SavedListing  # noqa: E402
from app.pipeline import _GENERIC_TITLES, canonical_source_key, normalized_post_content_hash  # noqa: E402
from app.search import reindex_all  # noqa: E402

_FB_POST_RE = re.compile(r"facebook\.com/.*?/posts/(\d{6,25})", re.I)


def _source_cluster_key(url: str | None) -> str:
    if not url:
        return ""
    if m_fb := _FB_POST_RE.search(url):
        return f"fbpost:{m_fb.group(1)}"
    return canonical_source_key(url)


def _exec_pk_chunks(db, sql_template: str, pk_ids: list[int], chunk_size: int = 500) -> None:
    if not pk_ids:
        return
    for start in range(0, len(pk_ids), chunk_size):
        csv_ids = ",".join(str(int(x)) for x in pk_ids[start : start + chunk_size])
        db.execute(text(sql_template.format(ids=csv_ids)))
        db.commit()


def _batch_hard_delete_listings(db, delete_ids: list[int], chunk_size: int = 500) -> None:
    if not delete_ids:
        return
    del_set = {int(x) for x in delete_ids}

    # Đọc cặp (id, listing_id) gọn nhẹ 1 lần cho mỗi bảng con -> cập nhật/xoá thẳng theo PRIMARY KEY (tốc độ cao trên TiDB)
    fb_pks = [
        pk for pk, lid in db.execute(text("SELECT id, listing_id FROM fb_crawled_posts WHERE listing_id IS NOT NULL")).all()
        if lid in del_set
    ]
    _exec_pk_chunks(db, "UPDATE fb_crawled_posts SET listing_id = NULL WHERE id IN ({ids})", fb_pks, chunk_size)

    ml_pks = [
        pk for pk, lid in db.execute(text("SELECT id, listing_id FROM ml_training_corpus WHERE listing_id IS NOT NULL")).all()
        if lid in del_set
    ]
    _exec_pk_chunks(db, "UPDATE ml_training_corpus SET listing_id = NULL WHERE id IN ({ids})", ml_pks, chunk_size)

    # Gỡ khóa ngoại listing_id trên listing_media_blobs theo lô nhỏ 60 listing_id/lần để không vượt giới hạn RAM giao dịch TiDB
    sorted_del = sorted(del_set)
    for start in range(0, len(sorted_del), 60):
        csv_lids = ",".join(str(x) for x in sorted_del[start : start + 60])
        db.execute(text(f"UPDATE listing_media_blobs SET listing_id = NULL WHERE listing_id IN ({csv_lids})"))
        db.commit()

    for child_tbl in ("reports", "listing_stats", "listing_price_history", "listing_sources"):
        child_pks = [
            pk for pk, lid in db.execute(text(f"SELECT id, listing_id FROM {child_tbl}")).all()
            if lid in del_set
        ]
        _exec_pk_chunks(db, f"DELETE FROM {child_tbl} WHERE id IN ({{ids}})", child_pks, chunk_size)

    saved_lids = [
        lid for (lid,) in db.execute(text("SELECT DISTINCT listing_id FROM saved_listings")).all()
        if lid in del_set
    ]
    _exec_pk_chunks(db, "DELETE FROM saved_listings WHERE listing_id IN ({ids})", saved_lids, chunk_size)

    _exec_pk_chunks(db, "DELETE FROM listings WHERE id IN ({ids})", sorted(del_set), chunk_size)


@dataclass
class _SrcLite:
    id: int
    listing_id: int
    source_name: str
    url: str
    raw_text: str
    posted_at: datetime | None


def run_cleanup(*, reindex_es: bool = True, scope_ids: list[int] | None = None) -> dict:
    removed_unsplash_ids: list[int] = []
    merged_delete_ids: list[int] = []
    clusters_merged = 0

    with SessionLocal() as db:
        q = db.query(Listing).filter(Listing.status.in_(["active", "pending"]))
        if scope_ids is not None:
            q = q.filter(Listing.id.in_(scope_ids))
        rows: list[Listing] = q.order_by(Listing.id.asc()).all()

        sources_by_lid: dict[int, list[_SrcLite]] = defaultdict(list)
        sq = db.query(
            ListingSource.id,
            ListingSource.listing_id,
            ListingSource.source_name,
            ListingSource.url,
            ListingSource.raw_text,
            ListingSource.posted_at,
        )
        if scope_ids is not None:
            sq = sq.filter(ListingSource.listing_id.in_(scope_ids))
        for sid, slid, sname, surl, sraw, sposted in sq.all():
            sources_by_lid[slid].append(_SrcLite(sid, slid, sname or "", surl or "", sraw or "", sposted))

        # 1. Tách và xoá tin giả mẫu dùng ảnh images.unsplash.com (không thuộc chủ trọ thật)
        real_rows: list[Listing] = []
        for r in rows:
            if r.owner_id is None and any("images.unsplash.com" in str(u).lower() for u in (r.images or [])):
                removed_unsplash_ids.append(r.id)
            else:
                real_rows.append(r)

        # 2. Union-Find gom cụm trùng lặp theo 4 khóa
        parent: dict[int, int] = {r.id: r.id for r in real_rows}
        by_id: dict[int, Listing] = {r.id: r for r in real_rows}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                # Giữ gốc nhỏ hơn tạm thời; lúc chọn master sẽ chấm điểm chi tiết
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb

        url_owner: dict[str, int] = {}
        hash_owner: dict[tuple[str, str, int], int] = {}
        title_owner: dict[tuple[str, str, int], list[int]] = defaultdict(list)
        fp_owner: dict[tuple[str, str, int], list[int]] = defaultdict(list)

        for r in real_rows:
            # Khóa 1: URL / ID bài gốc
            for s in sources_by_lid.get(r.id, []):
                sk = _source_cluster_key(s.url)
                if sk:
                    if sk in url_owner:
                        union(r.id, url_owner[sk])
                    else:
                        url_owner[sk] = r.id

            # Khóa 2: Hash nội dung mô tả đã chuẩn hóa + quận + bậc giá 100k
            desc_clean = (r.description or "").strip()
            if len(desc_clean) >= 35:
                ch = normalized_post_content_hash(desc_clean)
                hk = (ch, r.district or "", round((r.price or 0) / 100_000))
                if hk in hash_owner:
                    union(r.id, hash_owner[hk])
                else:
                    hash_owner[hk] = r.id

            # Khóa 3: Tiêu đề đặc trưng + quận + giá
            nt = norm(r.title or "").strip()
            if len(nt) >= 20 and nt not in _GENERIC_TITLES:
                tk = (nt, r.district or "", int(r.price or 0))
                for prev_id in title_owner[tk]:
                    prev = by_id[prev_id]
                    if not (r.area and prev.area and abs(r.area - prev.area) > 3):
                        union(r.id, prev_id)
                        break
                title_owner[tk].append(r.id)

            # Khóa 4: Vân tay ảnh thật + quận + giá (tránh ảnh nội bộ /rooms/)
            first_img = (r.images or [None])[0]
            if r.image_fingerprint and first_img and not str(first_img).startswith("/rooms/"):
                fk = (r.image_fingerprint, r.district or "", int(r.price or 0))
                for prev_id in fp_owner[fk]:
                    prev = by_id[prev_id]
                    if not (r.area and prev.area and abs(r.area - prev.area) > 3):
                        union(r.id, prev_id)
                        break
                fp_owner[fk].append(r.id)

        groups: dict[int, list[Listing]] = defaultdict(list)
        for r in real_rows:
            groups[find(r.id)].append(r)

        def _score_master(item: Listing) -> tuple:
            return (
                1 if item.owner_id is not None else 0,
                1 if item.contact_phone else 0,
                1 if item.zalo_status == "confirmed" else 0,
                1 if (item.images and len(item.images) > 0) else 0,
                1 if item.area else 0,
                1 if item.street else 0,
                item.posted_at.timestamp() if item.posted_at else 0.0,
                -item.id,
            )

        master_updates: list[dict] = []
        new_sources_to_insert: list[ListingSource] = []
        dup_source_row_ids_to_delete: list[int] = []
        saved_by_lid: dict[int, list[tuple[int, int | None, bool]]] = defaultdict(list)
        existing_saved_pairs: set[tuple[int, int]] = set()
        for sv in db.query(SavedListing).all():
            saved_by_lid[sv.listing_id].append((sv.user_id, sv.price_at_save, bool(sv.contacted)))
            existing_saved_pairs.add((sv.user_id, sv.listing_id))
        new_saved_to_insert: list[SavedListing] = []

        for members in groups.values():
            # Cũng làm sạch source_count bị phình ngay cả với nhóm 1 phần tử
            members_sorted = sorted(members, key=_score_master, reverse=True)
            master = members_sorted[0]
            dups = [m for m in members_sorted[1:] if m.owner_id is None]

            seen_src_keys: set[str] = set()
            kept_sources = 0
            for s in sources_by_lid.get(master.id, []):
                sk = _source_cluster_key(s.url) or f"id:{s.id}"
                if sk in seen_src_keys:
                    dup_source_row_ids_to_delete.append(s.id)
                else:
                    seen_src_keys.add(sk)
                    kept_sources += 1

            m_phone = master.contact_phone
            m_name = master.contact_name
            m_has_zalo = bool(master.has_zalo)
            m_zalo_status = master.zalo_status or "none"
            m_zalo_url = master.zalo_url
            m_images = list(master.images or [])
            m_fp = master.image_fingerprint
            m_area = master.area
            m_street = master.street

            if dups:
                clusters_merged += 1
                for d in dups:
                    merged_delete_ids.append(d.id)
                    if not m_phone and d.contact_phone:
                        m_phone = d.contact_phone
                        m_name = m_name or d.contact_name
                        m_has_zalo = bool(d.has_zalo)
                        m_zalo_status = d.zalo_status or "none"
                        m_zalo_url = d.zalo_url
                    elif d.zalo_status == "confirmed" and m_zalo_status != "confirmed" and (not d.contact_phone or d.contact_phone == m_phone):
                        m_has_zalo = True
                        m_zalo_status = "confirmed"
                        m_zalo_url = d.zalo_url or (f"https://zalo.me/{m_phone}" if m_phone else None)
                    if not m_name and d.contact_name:
                        m_name = d.contact_name
                    if not m_images and d.images:
                        m_images = list(d.images)
                        m_fp = d.image_fingerprint
                    if not m_area and d.area:
                        m_area = d.area
                    if not m_street and d.street:
                        m_street = d.street
                    for s in sources_by_lid.get(d.id, []):
                        sk = _source_cluster_key(s.url)
                        if sk and sk not in seen_src_keys and kept_sources < 10:
                            seen_src_keys.add(sk)
                            kept_sources += 1
                            new_sources_to_insert.append(
                                ListingSource(
                                    listing_id=master.id,
                                    source_name=s.source_name,
                                    url=s.url,
                                    raw_text=s.raw_text,
                                    posted_at=s.posted_at,
                                )
                            )

                # Chuyển mục yêu thích (SavedListing) từ bản trùng về bản gốc (đọc từ bộ nhớ, không truy vấn lặp)
                for d in dups:
                    for uid, sv_price, sv_contacted in saved_by_lid.get(d.id, []):
                        if (uid, master.id) not in existing_saved_pairs:
                            existing_saved_pairs.add((uid, master.id))
                            new_saved_to_insert.append(
                                SavedListing(
                                    user_id=uid,
                                    listing_id=master.id,
                                    price_at_save=int(sv_price if sv_price is not None else (master.price or 0)),
                                    contacted=sv_contacted,
                                )
                            )

            new_src_count = max(1, kept_sources)
            if (
                master.contact_phone != m_phone
                or master.contact_name != m_name
                or bool(master.has_zalo) != m_has_zalo
                or (master.zalo_status or "none") != m_zalo_status
                or master.zalo_url != m_zalo_url
                or (master.images or []) != m_images
                or master.area != m_area
                or master.street != m_street
                or master.source_count != new_src_count
            ):
                master_updates.append(
                    {
                        "id": master.id,
                        "contact_phone": m_phone,
                        "contact_name": m_name,
                        "has_zalo": m_has_zalo,
                        "zalo_status": m_zalo_status,
                        "zalo_url": m_zalo_url,
                        "images": m_images,
                        "image_fingerprint": m_fp,
                        "area": m_area,
                        "street": m_street,
                        "source_count": new_src_count,
                    }
                )

        if new_saved_to_insert:
            db.add_all(new_saved_to_insert)
            db.commit()

        # Lưu cập nhật master & nguồn bổ sung theo lô
        for start in range(0, len(master_updates), 250):
            db.bulk_update_mappings(Listing, master_updates[start : start + 250])
            db.commit()

        for start in range(0, len(new_sources_to_insert), 250):
            db.add_all(new_sources_to_insert[start : start + 250])
            db.commit()

        for start in range(0, len(dup_source_row_ids_to_delete), 250):
            csv_sids = ",".join(str(int(x)) for x in dup_source_row_ids_to_delete[start : start + 250])
            db.execute(text(f"DELETE FROM listing_sources WHERE id IN ({csv_sids})"))
            db.commit()

        # Xoá cứng toàn bộ tin giả Unsplash + bản trùng
        all_to_delete = removed_unsplash_ids + merged_delete_ids
        db.expunge_all()
        _batch_hard_delete_listings(db, all_to_delete)

        reindexed = reindex_all(db) if reindex_es else 0
        remaining_active = db.query(func.count(Listing.id)).filter(Listing.status == "active").scalar() or 0
        remaining_with_phone = (
            db.query(func.count(Listing.id))
            .filter(Listing.status == "active", Listing.contact_phone.isnot(None))
            .scalar()
            or 0
        )

    summary = {
        "scanned": len(rows),
        "removed_unsplash_mock": len(removed_unsplash_ids),
        "clusters_merged": clusters_merged,
        "merged_duplicates_deleted": len(merged_delete_ids),
        "total_deleted": len(removed_unsplash_ids) + len(merged_delete_ids),
        "remaining_active": remaining_active,
        "remaining_with_phone": remaining_with_phone,
        "es_reindexed": reindexed,
    }
    print("DEDUP_CLEANUP_SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    run_cleanup(reindex_es=True)
