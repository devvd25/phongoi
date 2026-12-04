"""Đồng bộ an toàn toàn bộ dữ liệu từ PostgreSQL local lên TiDB Cloud (PostgreSQL-compatible).

Hỗ trợ:
- Tự động sắp xếp bảng theo thứ tự khóa ngoại (Base.metadata.sorted_tables).
- Batch nhỏ an toàn cho TiDB PostgreSQL Preview + tự chia nhỏ / retry khi rớt kết nối TLS.
- Đẩy toàn bộ bảng dữ liệu cốt lõi (~70 MB) trước với ON CONFLICT DO NOTHING (resumable).
- Stream song song (mặc định 4 luồng) bảng ảnh/snapshot theo dải id với giới hạn dung lượng mỗi transaction.
- Đồng bộ lại toàn bộ SERIAL sequence trên đích sau khi chép xong.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import sys
import threading
import time
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import models  # noqa: F401
from app.db import Base

BLOB_TABLES = {"listing_media_blobs", "crawl_raw_snapshots"}


def _row_payload_bytes(row: dict) -> int:
    total = 128
    for val in row.values():
        if isinstance(val, (bytes, bytearray, memoryview)):
            total += len(val)
        elif isinstance(val, str):
            total += len(val)
    return total


def _flush_chunk(dst_engine: sa.Engine, table: sa.Table, chunk: list[dict], retries: int = 4) -> int:
    if not chunk:
        return 0
    for attempt in range(retries):
        try:
            stmt = pg_insert(table).values(chunk).on_conflict_do_nothing()
            with dst_engine.begin() as conn:
                conn.execute(stmt)
            return len(chunk)
        except DBAPIError as exc:
            print(f"[RETRY-FLUSH {table.name} n={len(chunk)} try={attempt+1}] {str(exc).splitlines()[0]}", flush=True)
            dst_engine.dispose()
            if len(chunk) > 3 and attempt == 0:
                mid = len(chunk) // 2
                return _flush_chunk(dst_engine, table, chunk[:mid], retries=retries) + _flush_chunk(
                    dst_engine, table, chunk[mid:], retries=retries
                )
            if attempt + 1 >= retries:
                if len(chunk) > 1:
                    total = 0
                    for single in chunk:
                        total += _flush_chunk(dst_engine, table, [single], retries=3)
                    return total
                raise
            time.sleep(1.5 * (attempt + 1))
    return 0


def _fetch_existing_ids(dst_engine: sa.Engine, table: sa.Table, lo_excl: int, hi_incl: int, retries: int = 3) -> set[int]:
    lo_val = int(lo_excl)
    hi_val = int(hi_incl)
    if lo_val >= hi_val:
        return set()
    for attempt in range(retries):
        try:
            with dst_engine.connect() as dc:
                # Dung literal integer bounds de TiDB PG Preview prune PK range thay vi Seq Scan qua bind params
                sql = sa.text(f'SELECT id FROM "{table.name}" WHERE id > {lo_val} AND id <= {hi_val}')
                return {int(r[0]) for r in dc.execute(sql).fetchall()}
        except DBAPIError as exc:
            print(f"[RETRY-FETCH {table.name} ({lo_val},{hi_val}] try={attempt+1}] {str(exc).splitlines()[0]}", flush=True)
            dst_engine.dispose()
            if hi_val - lo_val > 40:
                mid = (lo_val + hi_val) // 2
                return _fetch_existing_ids(dst_engine, table, lo_val, mid, retries=retries) | _fetch_existing_ids(
                    dst_engine, table, mid, hi_val, retries=retries
                )
            if attempt + 1 >= retries:
                raise
            time.sleep(1.5 * (attempt + 1))
    return set()


def _copy_small_table(
    src_url: str,
    dst_url: str,
    src_engine: sa.Engine,
    dst_engine: sa.Engine,
    table: sa.Table,
    batch_rows: int = 50,
    workers: int = 6,
) -> tuple[int, int]:
    t0 = time.time()
    with src_engine.connect() as src_conn:
        total_src = int(src_conn.execute(sa.select(sa.func.count()).select_from(table)).scalar() or 0)
    if total_src == 0:
        return 0, 0

    with dst_engine.connect() as dst_conn:
        total_dst = int(dst_conn.execute(sa.select(sa.func.count()).select_from(table)).scalar() or 0)
    if total_dst >= total_src:
        print(f"[SKIP] {table.name:28s}: already synced ({total_dst}/{total_src})", flush=True)
        return total_src, 0

    if total_src >= 200 and "id" in table.c and workers > 1:
        return _copy_keyset_blob_table(
            src_url,
            dst_url,
            src_engine,
            dst_engine,
            table,
            workers=workers,
            max_batch_rows=60,
            fetch_limit=250,
            label="CORE-PAR",
        )

    with src_engine.connect() as src_conn:
        rows = [dict(r) for r in src_conn.execute(sa.select(table)).mappings().all()]

    inserted = 0
    for i in range(0, len(rows), batch_rows):
        chunk = rows[i : i + batch_rows]
        inserted += _flush_chunk(dst_engine, table, chunk)
        if inserted % 500 < batch_rows and len(rows) > 500:
            print(f"  -> {table.name}: {min(i + batch_rows, len(rows))}/{len(rows)} ({round(time.time() - t0, 1)}s)", flush=True)
    dt = round(time.time() - t0, 2)
    print(f"[CORE] {table.name:28s}: src={total_src:6d} pushed~={inserted:6d} ({dt}s)", flush=True)
    return total_src, inserted


_TLS = threading.local()


def _get_worker_engines(src_url: str, dst_url: str) -> tuple[sa.Engine, sa.Engine]:
    pair = getattr(_TLS, "engines", None)
    if pair is None:
        src_eng = sa.create_engine(src_url, pool_pre_ping=True, connect_args={"connect_timeout": 15})
        dst_eng = sa.create_engine(dst_url, pool_pre_ping=True, connect_args={"connect_timeout": 15})
        pair = (src_eng, dst_eng)
        _TLS.engines = pair
    return pair


def _copy_id_range(
    src_url: str,
    dst_url: str,
    table: sa.Table,
    start_id_excl: int,
    end_id_incl: int,
    max_batch_bytes: int = 900_000,
    max_batch_rows: int = 12,
    fetch_limit: int = 50,
) -> tuple[int, int]:
    src_engine, dst_engine = _get_worker_engines(src_url, dst_url)
    existing_ids = _fetch_existing_ids(dst_engine, table, start_id_excl, end_id_incl)
    with src_engine.connect() as sc:
        src_ids = {
            int(r[0])
            for r in sc.execute(
                sa.select(table.c.id).where(table.c.id > start_id_excl, table.c.id <= end_id_incl)
            ).fetchall()
        }
    if not (src_ids - existing_ids):
        return end_id_incl, 0
    cursor = start_id_excl
    pushed = 0
    while cursor < end_id_incl:
        with src_engine.connect() as sc:
            batch = [
                dict(r)
                for r in sc.execute(
                    sa.select(table)
                    .where(table.c.id > cursor, table.c.id <= end_id_incl)
                    .order_by(table.c.id.asc())
                    .limit(fetch_limit)
                )
                .mappings()
                .all()
            ]
        if not batch:
            break
        sub_chunk: list[dict] = []
        sub_bytes = 0
        for row in batch:
            rid = int(row["id"])
            cursor = rid
            if rid in existing_ids:
                continue
            rb = _row_payload_bytes(row)
            if sub_chunk and (len(sub_chunk) >= max_batch_rows or sub_bytes + rb > max_batch_bytes):
                pushed += _flush_chunk(dst_engine, table, sub_chunk)
                sub_chunk = []
                sub_bytes = 0
            sub_chunk.append(row)
            sub_bytes += rb
        if sub_chunk:
            pushed += _flush_chunk(dst_engine, table, sub_chunk)
    return end_id_incl, pushed


def _copy_keyset_blob_table(
    src_url: str,
    dst_url: str,
    src_engine: sa.Engine,
    dst_engine: sa.Engine,
    table: sa.Table,
    workers: int = 4,
    limit_rows: int | None = None,
    max_batch_rows: int = 8,
    fetch_limit: int = 32,
    label: str = "BLOB",
) -> tuple[int, int]:
    t0 = time.time()
    with src_engine.connect() as src_conn:
        total_src = int(src_conn.execute(sa.select(sa.func.count()).select_from(table)).scalar() or 0)
        max_id = int(src_conn.execute(sa.select(sa.func.coalesce(sa.func.max(table.c.id), 0))).scalar() or 0)
    if total_src == 0:
        return 0, 0

    existing_cnt: int | str = "skipped-check"
    if label != "BLOB" or table.name == "crawl_raw_snapshots":
        with dst_engine.connect() as dst_conn:
            cnt = int(dst_conn.execute(sa.select(sa.func.count()).select_from(table)).scalar() or 0)
        if cnt >= total_src:
            print(f"[SKIP] {table.name:28s}: already synced ({cnt}/{total_src})", flush=True)
            return total_src, 0
        existing_cnt = cnt

    effective_max = min(max_id, limit_rows) if limit_rows is not None else max_id
    chunk_span = 250 if label == "BLOB" else max(250, effective_max // max(workers * 4, 4))
    batch_bytes = 550_000 if label == "BLOB" else 900_000
    ranges: list[tuple[int, int]] = []
    cur = 0
    while cur < effective_max:
        nxt = min(effective_max, cur + chunk_span)
        ranges.append((cur, nxt))
        cur = nxt

    print(
        f"[{label}] {table.name:28s}: src={total_src}, dst_existing={existing_cnt}, max_id={effective_max}, ranges={len(ranges)}, workers={workers}",
        flush=True,
    )

    inserted = 0
    done_ranges = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = [
            pool.submit(
                _copy_id_range,
                src_url,
                dst_url,
                table,
                s,
                e,
                batch_bytes,
                max_batch_rows,
                fetch_limit,
            )
            for s, e in ranges
        ]
        for fut in as_completed(futs):
            _, cnt = fut.result()
            inserted += cnt
            done_ranges += 1
            if done_ranges <= 5 or done_ranges % 10 == 0 or done_ranges == len(ranges) or cnt > 0:
                print(
                    f"  -> {table.name}: chunk {done_ranges}/{len(ranges)} pushed+={cnt} total_session={inserted} ({round(time.time() - t0, 1)}s)",
                    flush=True,
                )

    dt = round(time.time() - t0, 1)
    print(f"[DONE] {table.name:28s}: pushed={inserted} ({dt}s)", flush=True)
    return total_src, inserted


def _sync_target_sequences(src_engine: sa.Engine, dst_engine: sa.Engine, tables: list[sa.Table]) -> None:
    """Đồng bộ SERIAL sequence trên TiDB dựa theo MAX(id) đọc từ PostgreSQL local."""
    max_ids: dict[str, int | None] = {}
    with src_engine.connect() as src_conn:
        for table in tables:
            if "id" in table.c and table.c.id.primary_key:
                max_ids[table.name] = src_conn.execute(sa.select(sa.func.max(table.c.id))).scalar()

    with dst_engine.begin() as dst_conn:
        for table in tables:
            if table.name not in max_ids:
                continue
            seq = dst_conn.execute(
                sa.text("SELECT pg_get_serial_sequence(:tbl, 'id')"),
                {"tbl": table.name},
            ).scalar()
            if not seq:
                continue
            max_id = max_ids[table.name]
            if max_id is None:
                dst_conn.execute(sa.text("SELECT setval(:seq, 1, false)"), {"seq": seq})
            else:
                dst_conn.execute(sa.text("SELECT setval(:seq, :val, true)"), {"seq": seq, "val": int(max_id)})


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate Phong Oi Postgres data to TiDB Cloud PostgreSQL")
    parser.add_argument("--src", default=os.environ.get("SRC_DATABASE_URL", ""))
    parser.add_argument("--dst", default=os.environ.get("DST_DATABASE_URL", ""))
    parser.add_argument("--skip-blobs", action="store_true", help="Chi day bang du lieu chu/cau hinh (~70MB), bo qua 2 bang blob lon")
    parser.add_argument("--only-blobs", action="store_true", help="Chi stream tiep 2 bang blob/snapshot")
    parser.add_argument("--workers", type=int, default=4, help="So luong upload song song")
    parser.add_argument("--blob-limit", type=int, default=None, help="Gioi han max id blob de test")
    args = parser.parse_args()

    if not args.src or not args.dst:
        raise SystemExit("Can --src / SRC_DATABASE_URL va --dst / DST_DATABASE_URL")

    src_engine = sa.create_engine(args.src, pool_pre_ping=True)
    dst_engine = sa.create_engine(args.dst, pool_pre_ping=True)
    try:
        tables = list(Base.metadata.sorted_tables)
        if not args.only_blobs:
            for tbl in tables:
                if tbl.name in BLOB_TABLES:
                    continue
                _copy_small_table(args.src, args.dst, src_engine, dst_engine, tbl, workers=args.workers)

        if not args.skip_blobs:
            for tbl in tables:
                if tbl.name not in BLOB_TABLES:
                    continue
                _copy_keyset_blob_table(
                    args.src,
                    args.dst,
                    src_engine,
                    dst_engine,
                    tbl,
                    workers=args.workers,
                    limit_rows=args.blob_limit,
                )

        _sync_target_sequences(src_engine, dst_engine, tables)
        print("[SEQ] All PostgreSQL sequences synced on TiDB Cloud.", flush=True)
    finally:
        src_engine.dispose()
        dst_engine.dispose()


if __name__ == "__main__":
    main()
