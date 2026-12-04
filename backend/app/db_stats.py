"""Thống kê dung lượng, bản ghi và sức khỏe thực tế của cơ sở dữ liệu."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import re
import time
from pathlib import Path
from typing import Callable

from sqlalchemy import func, inspect as sa_inspect, text
from sqlalchemy.orm import Session

from .config import settings
from .models import (
    AppSetting,
    CrawlRawSnapshot,
    CrawlRun,
    CrawlSource,
    ExtractionIssue,
    Listing,
    ListingMediaBlob,
    ListingPriceHistory,
    ListingSource,
    MLTrainingCorpus,
    utcnow,
)

log = logging.getLogger(__name__)

TARGET_DB_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LARGE_TABLE_CACHE: dict[tuple[str, str, str | None], tuple[float, int, int]] = {}
_LARGE_TABLE_CACHE_TTL = 300.0
_DB_OVERVIEW_CACHE: dict[str, tuple[float, dict]] = {}
_DB_OVERVIEW_CACHE_TTL = 180.0

_TABLE_META: dict[str, tuple[str, str]] = {
    "listings": ("tin & ảnh", "Tin đăng phòng trọ đã chuẩn hóa & làm sạch"),
    "listing_media_blobs": ("tin & ảnh", "Kho nhị phân ảnh phòng trọ (BYTEA)"),
    "listing_sources": ("tin & ảnh", "Liên kết đa nguồn của từng tin đăng"),
    "listing_price_history": ("tin & ảnh", "Chuỗi thời gian biến động giá thuê"),
    "listing_stats": ("tin & ảnh", "Thống kê lượt xem / liên hệ / lưu theo ngày"),
    "crawl_sources": ("crawler", "Danh sách Website, API & Facebook Group"),
    "crawl_runs": ("crawler", "Nhật ký từng lần thu thập dữ liệu"),
    "crawl_raw_snapshots": ("crawler", "Snapshot HTML/JSON thô nén gzip"),
    "pipeline_runs": ("crawler", "Nhật ký chạy pipeline xử lý dữ liệu"),
    "extraction_issues": ("crawler", "Lỗi trích xuất / bản ghi cần kiểm tra"),
    "ml_training_corpus": ("ai & ml", "Tập dữ liệu gán nhãn NLP & định giá ML"),
    "ai_usage": ("ai & ml", "Nhật ký token LLM (Gemini / Groq / Ollama)"),
    "recommendation_feedback": ("ai & ml", "Phản hồi gợi ý phòng từ sinh viên"),
    "search_logs": ("ai & ml", "Nhật ký tìm kiếm ngữ nghĩa & bộ lọc"),
    "users": ("người dùng & hệ thống", "Tài khoản admin, chủ trọ & sinh viên"),
    "schools": ("người dùng & hệ thống", "Danh mục trường ĐH / CĐ tại Đà Nẵng"),
    "catalog_items": ("người dùng & hệ thống", "Danh mục quận, tiện ích & bộ lọc"),
    "needs_profiles": ("người dùng & hệ thống", "Hồ sơ nhu cầu tìm phòng của sinh viên"),
    "saved_listings": ("người dùng & hệ thống", "Danh sách tin đã lưu của sinh viên"),
    "notifications": ("người dùng & hệ thống", "Thông báo hệ thống & biến động phòng"),
    "reports": ("người dùng & hệ thống", "Báo cáo tin giả / vi phạm cần duyệt"),
    "password_resets": ("người dùng & hệ thống", "Token đặt lại mật khẩu tạm thời"),
    "app_settings": ("người dùng & hệ thống", "Cấu hình hệ thống lưu trong DB"),
    "alembic_version": ("người dùng & hệ thống", "Phiên bản migration schema Alembic"),
}


def _iso(dt) -> str | None:
    return dt.isoformat() if dt is not None else None


def _safe_table_counts_and_bytes(
    db: Session,
    table_name: str,
    byte_expr: str | None = None,
    step: int = 400,
    min_cache_rows: int = 1000,
) -> tuple[int, int]:
    """Đếm số dòng (và tổng byte nếu có) với fallback quét phân đoạn theo id cho TiDB Cloud."""
    if not _SAFE_IDENT_RE.fullmatch(table_name):
        raise ValueError(f"Unsafe table identifier: {table_name}")

    bind = getattr(db, "get_bind", lambda: None)()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    cache_key = (str(getattr(bind, "url", "")), table_name, byte_expr) if bind is not None else None
    if cache_key and cache_key in _LARGE_TABLE_CACHE:
        ts, cached_cnt, cached_bytes = _LARGE_TABLE_CACHE[cache_key]
        if time.monotonic() - ts < _LARGE_TABLE_CACHE_TTL:
            return cached_cnt, cached_bytes

    # Tối ưu đặc biệt cho bảng nhị phân lớn append-only listing_media_blobs trên TiDB Cloud:
    # Lưu watermark (max_id, count, bytes) trong app_settings để chỉ quét phần đuôi PK mới phát sinh (~15 ms thay vì 31s).
    if dialect_name == "postgresql" and table_name == "listing_media_blobs" and byte_expr == "size_bytes":
        try:
            wm_row = db.get(AppSetting, "media_blobs_stats_watermark")
            wm = wm_row.value if (wm_row and isinstance(wm_row.value, dict)) else None
            if wm and int(wm.get("max_id") or 0) > 0:
                last_max = int(wm["max_id"])
                d_cnt, d_bytes, new_max = db.execute(
                    text(
                        f'SELECT COUNT(*), COALESCE(SUM(size_bytes), 0), COALESCE(MAX(id), {last_max}) '
                        f'FROM "listing_media_blobs" WHERE id > {last_max}'
                    )
                ).one()
                tot_c = int(wm.get("count") or 0) + int(d_cnt or 0)
                tot_b = int(wm.get("bytes") or 0) + int(d_bytes or 0)
                if int(d_cnt or 0) > 0:
                    wm_row.value = {"max_id": int(new_max or last_max), "count": tot_c, "bytes": tot_b}
                    db.commit()
                if cache_key:
                    _LARGE_TABLE_CACHE[cache_key] = (time.monotonic(), tot_c, tot_b)
                return tot_c, tot_b
        except Exception:
            db.rollback()

    select_cols = f"COUNT(*), COALESCE(SUM({byte_expr}), 0)" if byte_expr else "COUNT(*)"
    try:
        res = db.execute(text(f'SELECT {select_cols} FROM "{table_name}"'))
        if byte_expr:
            row = res.one()
            cnt_direct, bytes_direct = int(row[0] or 0), int(row[1] or 0)
        else:
            cnt_direct, bytes_direct = int(res.scalar() or 0), 0
        if dialect_name == "postgresql" and table_name == "listing_media_blobs" and byte_expr == "size_bytes" and cnt_direct > 0:
            try:
                cur_max = int(db.execute(text('SELECT COALESCE(MAX(id), 0) FROM "listing_media_blobs"')).scalar() or 0)
                wm_row = db.get(AppSetting, "media_blobs_stats_watermark") or AppSetting(key="media_blobs_stats_watermark", value={})
                wm_row.value = {"max_id": cur_max, "count": cnt_direct, "bytes": bytes_direct}
                db.add(wm_row)
                db.commit()
            except Exception:
                db.rollback()
        if cache_key and cnt_direct >= min_cache_rows:
            _LARGE_TABLE_CACHE[cache_key] = (time.monotonic(), cnt_direct, bytes_direct)
        return cnt_direct, bytes_direct
    except Exception:
        db.rollback()

    total_cnt = 0
    total_bytes = 0
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    can_parallel = (
        dialect_name == "postgresql"
        and hasattr(bind, "connect")
        and getattr(bind.connect, "__module__", "") != "unittest.mock"
    )
    if can_parallel:
        def _probe_slice(lo_i: int, hi_i: int) -> tuple[int, int]:
            with bind.connect() as conn:
                res = conn.execute(text(f'SELECT {select_cols} FROM "{table_name}" WHERE id > {lo_i} AND id <= {hi_i}'))
                if byte_expr:
                    r = res.one()
                    return int(r[0] or 0), int(r[1] or 0)
                return int(res.scalar() or 0), 0

        lo = 0
        empty_waves = 0
        wave_size = 4
        with ThreadPoolExecutor(max_workers=wave_size) as pool:
            while empty_waves < 1:
                slices = [(lo + i * step, lo + (i + 1) * step) for i in range(wave_size)]
                wave_cnt = 0
                try:
                    for cnt, bsum in pool.map(lambda se: _probe_slice(se[0], se[1]), slices):
                        total_cnt += cnt
                        total_bytes += bsum
                        wave_cnt += cnt
                    lo += wave_size * step
                    empty_waves = 0 if wave_cnt > 0 else empty_waves + 1
                except Exception:
                    # Fallback đơn luồng tự chia nhỏ nếu gặp dải có blob quá lớn
                    total_cnt = 0
                    total_bytes = 0
                    can_parallel = False
                    break

    if not can_parallel:
        lo = 0
        cur_step = step
        empty_streak = 0
        while empty_streak < 3:
            lo_i = int(lo)
            hi_i = int(lo + cur_step)
            try:
                # Literal integer bounds giúp TiDB PostgreSQL-compatible prune theo PK thay vì Seq Scan
                res = db.execute(
                    text(f'SELECT {select_cols} FROM "{table_name}" WHERE id > {lo_i} AND id <= {hi_i}')
                )
                if byte_expr:
                    row = res.one()
                    cnt, bsum = int(row[0] or 0), int(row[1] or 0)
                else:
                    cnt, bsum = int(res.scalar() or 0), 0
                total_cnt += cnt
                total_bytes += bsum
                lo = hi_i
                cur_step = step
                empty_streak = 0 if cnt > 0 else empty_streak + 1
            except Exception:
                db.rollback()
                if cur_step <= 25:
                    raise
                cur_step = max(25, cur_step // 2)

    if cache_key and total_cnt >= min_cache_rows:
        _LARGE_TABLE_CACHE[cache_key] = (time.monotonic(), total_cnt, total_bytes)
    return total_cnt, total_bytes


def _batch_count_tables(db: Session, table_names: list[str]) -> dict[str, int]:
    """Đếm số dòng nhiều bảng nhỏ chỉ với 1 truy vấn UNION ALL thay vì N roundtrip."""
    safe_names = [t for t in table_names if _SAFE_IDENT_RE.fullmatch(t)]
    if not safe_names:
        return {}
    union_sql = " UNION ALL ".join(f"SELECT '{t}' AS tbl, COUNT(*) AS cnt FROM \"{t}\"" for t in safe_names)
    try:
        rows = db.execute(text(union_sql)).fetchall()
        return {str(r[0]): int(r[1] or 0) for r in rows}
    except Exception:
        db.rollback()
        return {t: _count_rows_exact(db, t) for t in safe_names}


def _count_rows_exact(db: Session, table_name: str) -> int:
    """Đếm chính xác số dòng bằng SELECT COUNT(*) trên tên bảng đã kiểm tra."""
    return _safe_table_counts_and_bytes(db, table_name)[0]


def _measure_uploads(upload_dir: Path) -> tuple[int, int]:
    """Đo tổng dung lượng và số file ảnh/upload cục bộ trên ổ đĩa."""
    if not upload_dir.exists():
        return 0, 0
    total_bytes = 0
    file_count = 0
    for item in upload_dir.rglob("*"):
        if item.is_file():
            try:
                total_bytes += item.stat().st_size
                file_count += 1
            except OSError:
                continue
    return total_bytes, file_count


def _postgres_storage_metrics(
    db: Session,
    table_names: list[str],
    row_counts: dict[str, int],
    known_byte_totals: dict[str, int] | None = None,
) -> tuple[dict, dict[str, dict]]:
    """Đọc dung lượng chính xác từ PostgreSQL (có fallback cho TiDB PostgreSQL-compatible)."""
    version = str(db.execute(text("SELECT current_setting('server_version')")).scalar() or "PostgreSQL")
    db_name = str(db.execute(text("SELECT current_database()")).scalar() or "postgres")
    try:
        db_size_bytes = int(db.execute(text("SELECT pg_database_size(current_database())")).scalar() or 0)
    except Exception:
        db.rollback()
        db_size_bytes = 0

    sizes: dict[str, dict] = {}
    try:
        rows = db.execute(
            text(
                """
                SELECT c.relname AS name,
                       pg_table_size(c.oid) AS data_bytes,
                       pg_indexes_size(c.oid) AS index_bytes,
                       pg_total_relation_size(c.oid) AS total_bytes
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                """
            )
        ).mappings()
        sizes = {
            r["name"]: {
                "data_bytes": int(r["data_bytes"] or 0),
                "index_bytes": int(r["index_bytes"] or 0),
                "total_bytes": int(r["total_bytes"] or 0),
            }
            for r in rows
        }
    except Exception:
        # TiDB Cloud PostgreSQL-compatible chưa hỗ trợ pg_indexes_size(oid)
        db.rollback()
        sizes = {}

    if not sizes or db_size_bytes == 0:
        binary_cols = {
            "listing_media_blobs": "data",
            "crawl_raw_snapshots": "raw_html_or_json",
        }
        computed_total = 0
        for tname in table_names:
            cnt = int(row_counts.get(tname, 0))
            est_data = cnt * 768 if cnt > 0 else 0
            bin_col = binary_cols.get(tname)
            if bin_col and cnt > 0:
                if known_byte_totals and tname in known_byte_totals:
                    est_data = max(est_data, int(known_byte_totals[tname]) + cnt * 180)
                else:
                    try:
                        raw_len = db.execute(text(f'SELECT COALESCE(SUM(octet_length({bin_col})), 0) FROM "{tname}"')).scalar()
                        est_data = max(est_data, int(raw_len or 0) + cnt * 180)
                    except Exception:
                        db.rollback()
                        try:
                            _, raw_len = _safe_table_counts_and_bytes(db, tname, f"octet_length({bin_col})")
                            est_data = max(est_data, int(raw_len) + cnt * 180)
                        except Exception:
                            db.rollback()
            sizes[tname] = {"data_bytes": est_data, "index_bytes": 0, "total_bytes": est_data}
            computed_total += est_data
        if db_size_bytes == 0:
            db_size_bytes = max(computed_total, 1)

    engine = {"kind": "postgresql", "version": version, "database_name": db_name}
    return {"engine": engine, "db_size_bytes": db_size_bytes}, sizes


def _sqlite_storage_metrics(db: Session, table_names: list[str], row_counts: dict[str, int]) -> tuple[dict, dict[str, dict]]:
    """Ước lượng dung lượng từng bảng và kích thước file cho SQLite."""
    version = str(db.execute(text("SELECT sqlite_version()")).scalar() or "SQLite")
    db_path_raw = getattr(db.get_bind().url, "database", None) or ":memory:"
    db_name = Path(db_path_raw).name if db_path_raw != ":memory:" else ":memory:"

    page_count = int(db.execute(text("PRAGMA page_count")).scalar() or 0)
    page_size = int(db.execute(text("PRAGMA page_size")).scalar() or 4096)
    file_bytes = Path(db_path_raw).stat().st_size if db_path_raw != ":memory:" and Path(db_path_raw).exists() else 0
    db_size_bytes = max(file_bytes, page_count * page_size, 1)

    sizes: dict[str, dict] = {}
    try:
        dbstat_rows = db.execute(text("SELECT name, SUM(pgsize) AS bytes FROM dbstat GROUP BY name")).mappings()
        for r in dbstat_rows:
            tname = str(r["name"])
            if tname in table_names:
                b = int(r["bytes"] or 0)
                sizes[tname] = {"data_bytes": b, "index_bytes": 0, "total_bytes": b}
    except Exception:
        sizes = {}

    if not sizes:
        total_rows = sum(row_counts.values()) or 1
        for tname in table_names:
            share = row_counts[tname] / total_rows
            est = int(db_size_bytes * share) if row_counts[tname] > 0 else 0
            sizes[tname] = {"data_bytes": est, "index_bytes": 0, "total_bytes": est}

    engine = {"kind": "sqlite", "version": version, "database_name": db_name}
    return {"engine": engine, "db_size_bytes": db_size_bytes}, sizes


def build_database_overview(db: Session, is_fb_group_fn: Callable[[CrawlSource], bool]) -> dict:
    """Tổng hợp đầy đủ thông tin engine, dung lượng và phân bố bảng dữ liệu."""
    bind = db.get_bind()
    dialect = bind.dialect.name
    ov_key = str(getattr(bind, "url", ""))
    if dialect == "postgresql" and ov_key in _DB_OVERVIEW_CACHE:
        ts, cached_payload = _DB_OVERVIEW_CACHE[ov_key]
        if time.monotonic() - ts < _DB_OVERVIEW_CACHE_TTL:
            return cached_payload
    table_names = sorted(sa_inspect(bind).get_table_names())
    blob_count, blob_raw_bytes = (
        _safe_table_counts_and_bytes(db, "listing_media_blobs", "size_bytes")
        if "listing_media_blobs" in table_names
        else (0, 0)
    )
    snapshot_count, snapshot_gzip_bytes = (
        _safe_table_counts_and_bytes(db, "crawl_raw_snapshots", "length(raw_html_or_json)")
        if "crawl_raw_snapshots" in table_names
        else (0, 0)
    )

    other_tables = [t for t in table_names if t not in ("listing_media_blobs", "crawl_raw_snapshots")]
    row_counts: dict[str, int] = _batch_count_tables(db, other_tables)
    if "listing_media_blobs" in table_names:
        row_counts["listing_media_blobs"] = blob_count
    if "crawl_raw_snapshots" in table_names:
        row_counts["crawl_raw_snapshots"] = snapshot_count

    if dialect == "postgresql":
        base_info, size_map = _postgres_storage_metrics(
            db,
            table_names,
            row_counts,
            known_byte_totals={
                "listing_media_blobs": blob_raw_bytes,
                "crawl_raw_snapshots": snapshot_gzip_bytes,
            },
        )
    else:
        base_info, size_map = _sqlite_storage_metrics(db, table_names, row_counts)

    db_size_bytes = int(base_info["db_size_bytes"])
    total_data_bytes = 0
    total_index_bytes = 0
    total_table_bytes = 0
    raw_tables: list[dict] = []

    for name in table_names:
        sz = size_map.get(name, {"data_bytes": 0, "index_bytes": 0, "total_bytes": 0})
        data_b = int(sz["data_bytes"])
        idx_b = int(sz["index_bytes"])
        tot_b = int(sz["total_bytes"])
        total_data_bytes += data_b
        total_index_bytes += idx_b
        total_table_bytes += tot_b
        category, description = _TABLE_META.get(name, ("hệ thống", f"Bảng dữ liệu {name}"))
        raw_tables.append(
            {
                "name": name,
                "category": category,
                "description": description,
                "row_count": row_counts[name],
                "data_bytes": data_b,
                "index_bytes": idx_b,
                "total_bytes": tot_b,
            }
        )

    denom = total_table_bytes or db_size_bytes or 1
    for item in raw_tables:
        item["share_pct"] = round(item["total_bytes"] / denom * 100, 2)
    raw_tables.sort(key=lambda t: (-t["total_bytes"], -t["row_count"], t["name"]))

    upload_dir = Path("uploads").resolve()
    uploads_bytes, uploads_files = _measure_uploads(upload_dir)

    # Thống kê tin đăng & độ tươi 30 ngày
    status_rows = db.query(Listing.status, func.count(Listing.id)).group_by(Listing.status).all()
    status_counts = {str(st): int(cnt) for st, cnt in status_rows}
    min_posted, max_posted = db.query(func.min(Listing.posted_at), func.max(Listing.posted_at)).one()
    listings_total = sum(status_counts.values())

    # Thống kê media BYTEA & snapshot gzip & corpus ML (tái sử dụng kết quả đã đo ở trên)

    # Thống kê nguồn thu thập & lượt chạy
    sources = db.query(CrawlSource).all()
    fb_sources = sum(1 for s in sources if is_fb_group_fn(s))
    run_rows = db.query(CrawlRun.status, func.count(CrawlRun.id)).group_by(CrawlRun.status).all()
    runs_by_status = {str(st): int(cnt) for st, cnt in run_rows}

    district_rows = (
        db.query(Listing.district, func.count(Listing.id))
        .filter(Listing.status == "active")
        .group_by(Listing.district)
        .order_by(func.count(Listing.id).desc())
        .limit(12)
        .all()
    )

    result_payload = {
        "engine": {
            **base_info["engine"],
            "max_post_age_days": settings.max_post_age_days,
            "measured_at": utcnow().isoformat(),
            "upload_dir": str(upload_dir),
        },
        "storage": {
            "db_size_bytes": db_size_bytes,
            "data_bytes": total_data_bytes,
            "index_bytes": total_index_bytes,
            "uploads_bytes": uploads_bytes,
            "uploads_files": uploads_files,
            "total_with_uploads_bytes": db_size_bytes + uploads_bytes,
            "target_bytes": TARGET_DB_BYTES,
            "target_pct": round(min(100.0, db_size_bytes / TARGET_DB_BYTES * 100), 2),
        },
        "listings_summary": {
            "active": status_counts.get("active", 0),
            "hidden": status_counts.get("hidden", 0),
            "pending": status_counts.get("pending", 0),
            "rented": status_counts.get("rented", 0),
            "total": listings_total,
            "min_posted_at": _iso(min_posted),
            "max_posted_at": _iso(max_posted),
            "source_links": row_counts.get("listing_sources", 0),
            "extraction_issues": row_counts.get("extraction_issues", 0),
        },
        "media_summary": {
            "blob_count": int(blob_count or 0),
            "blob_raw_bytes": int(blob_raw_bytes or 0),
            "avg_blob_bytes": int(int(blob_raw_bytes or 0) // int(blob_count)) if blob_count else 0,
            "snapshot_count": int(snapshot_count or 0),
            "snapshot_gzip_bytes": int(snapshot_gzip_bytes or 0),
            "price_history_count": row_counts.get("listing_price_history", 0),
            "ml_corpus_count": row_counts.get("ml_training_corpus", 0),
        },
        "crawler_summary": {
            "sources_total": len(sources),
            "website_sources": len(sources) - fb_sources,
            "fb_group_sources": fb_sources,
            "runs_total": sum(runs_by_status.values()),
            "runs_by_status": runs_by_status,
        },
        "districts": [{"district": str(d), "count": int(c)} for d, c in district_rows],
        "tables": raw_tables,
    }
    if dialect == "postgresql":
        _DB_OVERVIEW_CACHE[ov_key] = (time.monotonic(), result_payload)
    return result_payload


def run_database_maintenance(db: Session, archive_fn: Callable, reap_fn: Callable) -> dict:
    """Chạy dọn tin quá hạn 30 ngày, dọn tác vụ treo và ANALYZE cập nhật thống kê DB."""
    _LARGE_TABLE_CACHE.clear()
    _DB_OVERVIEW_CACHE.clear()
    try:
        wm_old = db.get(AppSetting, "media_blobs_stats_watermark")
        if wm_old:
            db.delete(wm_old)
            db.commit()
    except Exception:
        db.rollback()
    archive_detail = archive_fn(
        db,
        max_age_days=settings.max_post_age_days,
        verify_live_urls=False,
        reindex=True,
    )
    reaped = int(reap_fn(db, stale_minutes=15) or 0)

    analyzed = False
    bind = db.get_bind()
    try:
        if bind.dialect.name == "postgresql":
            with bind.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text("ANALYZE"))
        else:
            db.execute(text("ANALYZE"))
            db.commit()
        analyzed = True
    except Exception as exc:
        log.warning("ANALYZE thất bại trong lúc bảo trì DB: %s", exc)

    return {
        "ok": True,
        "archived": int(archive_detail.get("archived", 0)),
        "archive_detail": archive_detail,
        "reaped": reaped,
        "analyzed": analyzed,
    }

