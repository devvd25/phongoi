"""Tác vụ nền Celery: thu thập theo lịch, xử lý tin, đánh chỉ mục lại, chấm lại rủi ro.

Không cấu hình REDIS_URL thì Celery chạy đồng bộ (eager) để demo không cần Redis.
Chạy thật: celery -A app.worker worker -l info  và  celery -A app.worker beat -l info
"""

import json
import logging
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

from celery import Celery
from sqlalchemy import select

from . import catalog_store
from .config import settings
from .contact_utils import extract_contact_info, normalize_vn_phone
from .db import SessionLocal, utcnow
from .fb_group_bot import extract_group_id, extract_post_id, fetch_fb_group_posts, fetch_fb_group_posts_with_meta
from .media_store import cache_remote_images, save_raw_snapshot
from .models import CrawlRun, CrawlSource, FbAccountGroup, FbCrawledPost, Listing, ListingSource, PipelineRun
from .notify import notify_admins
from .pipeline import RawPost, archive_expired_listings, normalized_post_content_hash, process_raw, purge_expired_listings
from .risk import apply as apply_risk
from .search import index_listing, reindex_all
from .source_connectors import (
    API_CONNECTOR_TYPES,
    apply_run_health,
    fetch_chotot_gateway,
    fetch_helprent,
    fetch_nextjs_data,
    fetch_telegram_public,
    fetch_trpc_json,
    rate_limit_delay,
)
from .url_safety import validate_public_http_url

log = logging.getLogger(__name__)

celery_app = Celery("phongoi", broker=settings.redis_url or "memory://")
celery_app.conf.update(
    task_always_eager=not settings.redis_url,
    timezone="Asia/Ho_Chi_Minh",
    beat_schedule={
        "crawl-due-sources": {"task": "app.worker.crawl_due_sources", "schedule": 300.0},
        "reap-stale-runs": {"task": "app.worker.reap_stale_runs", "schedule": 300.0},
        "enrich-missing-phones": {"task": "app.worker.enrich_missing_phones_batch", "schedule": 600.0},
        "archive-expired-listings-hourly": {"task": "app.worker.archive_expired_listings", "schedule": 3600.0},
        "recompute-risk-nightly": {"task": "app.worker.recompute_risk", "schedule": 24 * 3600.0},
    },
)


MAX_WEB_SOURCES_PER_BEAT = 12
MAX_FB_SOURCES_PER_BEAT = 4
FB_BEAT_STAGGER_SECONDS = 65
_dedupe_redis = None
_local_crawler_paused = False


def _get_dedupe_redis():
    global _dedupe_redis
    if not settings.redis_url:
        return None
    if _dedupe_redis is None:
        import redis as redis_lib

        _dedupe_redis = redis_lib.Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2.0)
    return _dedupe_redis


def _acquire_source_queue_slot(source_id: int, ttl_s: int = 900) -> bool:
    """Chống xếp trùng cùng một nguồn vào hàng đợi Redis giữa các nhịp Celery Beat."""
    client = _get_dedupe_redis()
    if client is None:
        return True
    try:
        return bool(client.set(f"phongoi:q:{source_id}", "1", nx=True, ex=max(300, min(int(ttl_s), 1800))))
    except Exception:
        return True


def _release_source_queue_slot(source_id: int) -> None:
    client = _get_dedupe_redis()
    if client is None:
        return
    try:
        client.delete(f"phongoi:q:{source_id}")
    except Exception:
        pass


def set_crawler_paused(paused: bool) -> int:
    """Bật/tắt cờ dừng thu thập toàn cục và dọn hàng đợi Celery/Redis ngay lập tức khi dừng."""
    global _local_crawler_paused
    _local_crawler_paused = bool(paused)
    client = _get_dedupe_redis()
    if client is None:
        return 0
    purged = 0
    try:
        if paused:
            client.set("phongoi:crawl:paused", "1")
            purged = int(client.llen("celery") or 0)
            client.delete("celery")
            lock_keys = list(client.scan_iter(match="phongoi:q:*", count=100))
            if lock_keys:
                client.delete(*lock_keys)
        else:
            client.delete("phongoi:crawl:paused")
    except Exception:
        pass
    return purged


def is_crawler_paused() -> bool:
    client = _get_dedupe_redis()
    if client is not None:
        try:
            return client.get("phongoi:crawl:paused") == "1"
        except Exception:
            return _local_crawler_paused
    return _local_crawler_paused


_DEFAULT_FETCH_FB_GROUP_POSTS = fetch_fb_group_posts
SELECTOR_KEYS = ("item_selector", "link_selector", "text_selector", "image_selector", "next_selector")


def scrapy_run_failed(returncode: int, output: str) -> bool:
    """Treat downloader/spider failures as failures even when Scrapy exits 0."""
    if returncode != 0:
        return True
    return any(
        marker in output
        for marker in (
            "'downloader/exception_count':",
            '"downloader/exception_count":',
            "'spider_exceptions/count':",
            '"spider_exceptions/count":',
            "'item_error_count':",
            '"item_error_count":',
            "Unhandled error in Deferred",
        )
    )


def run_scrapy_process(cmd: list[str], env: dict[str, str]):
    return subprocess.run(
        cmd,
        cwd=settings.crawler_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )


def completed_run_status(error_count: int, collected: int, expects_items: bool) -> str:
    if error_count or (expects_items and collected == 0):
        return "partial"
    return "success"


def reap_stale_running_runs(db, stale_minutes: int = 15) -> int:
    """Đánh dấu timeout cho các CrawlRun bị treo ở trạng thái running quá stale_minutes phút."""
    cutoff = utcnow() - timedelta(minutes=stale_minutes)
    stale_runs = (
        db.query(CrawlRun)
        .filter(CrawlRun.status == "running", CrawlRun.started_at < cutoff)
        .all()
    )
    now = utcnow()
    for r in stale_runs:
        r.status = "error"
        r.finished_at = now
        r.message = (r.message or f"Quá thời gian xử lý (>{stale_minutes} phút) - tự động thu hồi")[:500]
        src = db.get(CrawlSource, r.source_id)
        if src and src.status == "running":
            src.status = "error"
    if stale_runs:
        db.commit()
    return len(stale_runs)


def finalize_scrapy_run(run: CrawlRun, source: CrawlSource, returncode: int, output: str) -> tuple[str, str]:
    """Hoàn tất trạng thái Scrapy run: giữ partial nếu đã lấy được tin hợp lệ dù trang sau gặp lỗi nhẹ."""
    collected_kept = (run.new_count or 0) + (run.dup_count or 0)
    total_seen = collected_kept + (run.filtered_count or 0) + (run.error_count or 0)
    if scrapy_run_failed(returncode, output):
        tail = "\n".join((output or "").strip().splitlines()[-4:])[-300:]
        if collected_kept > 0:
            run.status = "partial"
            run.finished_at = utcnow()
            run.message = f"Đã lưu {collected_kept} tin nhưng gặp lỗi phụ: {tail}"[:500]
            source.status = "ok"
            return run.status, run.message
        run.status = "error"
        run.finished_at = utcnow()
        run.message = tail or "Scrapy lỗi"
        source.status = "error"
        return run.status, run.message

    run.status = completed_run_status(run.error_count or 0, total_seen, expects_items=True)
    if run.status == "partial" and not run.message and total_seen == 0:
        run.message = "Không tìm thấy tin phù hợp; cần kiểm tra lại selector hoặc phản hồi của nguồn."
    source.status = "ok"
    return run.status, run.message or ""


def _cache_listing_gallery(db, listing_id: int | None, raw_images: list[str] | None, *, merge_existing: bool = False) -> None:
    if not raw_images or not listing_id:
        return
    db.commit()
    try:
        listing = db.get(Listing, listing_id)
        if not listing:
            return
        existing = list(listing.images or []) if merge_existing else []
        if merge_existing and len(existing) >= 12:
            return
        urls = existing + [u for u in raw_images if u not in existing]
        cache_remote_images(db, listing, urls, cookies_path=settings.fb_storage_state_path, max_images=12)
    except Exception as exc:
        log.warning("Lỗi cache ảnh listing=%s: %s", listing_id, exc)
        db.rollback()


def _record_post_result(db, run: CrawlRun, res: dict, *, raw_images: list[str] | None = None, cache_media: bool = False) -> int:
    if res["status"] == "new":
        run.new_count += 1
        if cache_media:
            _cache_listing_gallery(db, res.get("listing_id"), raw_images, merge_existing=False)
        return 1
    if res["status"] == "duplicate":
        run.dup_count += 1
        if cache_media:
            _cache_listing_gallery(db, res.get("listing_id"), raw_images, merge_existing=True)
        return 1
    if res.get("stage") in ("clean", "scope", "extract"):
        run.filtered_count = (run.filtered_count or 0) + 1
        return 0
    run.error_count += 1
    return 0


def _fixtures() -> list[dict]:
    path = Path(settings.crawler_dir) / "fixtures" / "sample_posts.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _get_or_create_fb_account_group(db, account_c_user: str, src: CrawlSource) -> FbAccountGroup | None:
    gid = extract_group_id(src.start_url or "")
    if not account_c_user or not gid:
        return None
    row = db.query(FbAccountGroup).filter_by(account_c_user=account_c_user, group_id=gid).first()
    if row is None:
        origin = (src.config or {}).get("origin") or "system_preset"
        row = FbAccountGroup(
            account_c_user=account_c_user,
            group_id=gid,
            group_name=(src.name or f"Group {gid}").replace("AI Bot · FB ", "")[:255],
            group_url=(src.start_url or "").split("?")[0][:500],
            source_id=src.id,
            origin_type=origin if origin in ("system_preset", "account_discovered") else "system_preset",
            membership_status="joined",
            is_rental_relevant=True,
        )
        db.add(row)
        db.flush()
    elif row.source_id is None:
        row.source_id = src.id
    return row


def _attach_duplicate_source_url(db, listing_id: int | None, post: RawPost) -> None:
    if not listing_id:
        return
    listing = db.get(Listing, listing_id)
    if not listing:
        return
    norm_new = (post.url or "").split("?")[0].rstrip("/").lower()
    existing_urls = {(s.url or "").split("?")[0].rstrip("/").lower() for s in listing.sources if s.url}
    if norm_new and norm_new not in existing_urls:
        listing.sources.append(
            ListingSource(
                source_name=post.source_name,
                url=post.url,
                raw_text=post.text,
                posted_at=post.posted_at or utcnow(),
            )
        )
        listing.source_count = len(listing.sources)
        db.commit()


def _load_known_fb_post_ids(db, group_url: str, limit: int = 200) -> set[str]:
    gid = extract_group_id(group_url)
    if not gid:
        return set()
    rows = (
        db.query(FbCrawledPost.fb_post_id)
        .filter(FbCrawledPost.group_id == gid, FbCrawledPost.fb_post_id.is_not(None))
        .order_by(FbCrawledPost.id.desc())
        .limit(limit)
        .all()
    )
    return {r[0] for r in rows if r[0]}


def _ingest_raw_posts(db, run: CrawlRun, src: CrawlSource, posts, *, account_c_user: str | None = None) -> tuple[int, int]:
    collected = cleaned = 0
    snapshot_items: list[dict] = []
    is_fb = "facebook.com/groups/" in (src.start_url or "").lower() or src.connector_type == "fb_group"
    gid = extract_group_id(src.start_url or "") if is_fb else ""
    acc_group = _get_or_create_fb_account_group(db, account_c_user, src) if (is_fb and account_c_user) else None
    newest_pid_in_run: str | None = None

    for post in posts:
        if is_crawler_paused():
            run.message = "Đã dừng thu thập theo yêu cầu của Quản trị viên"
            break
        collected += 1
        now = utcnow()
        fb_pid: str | None = None
        chash: str | None = None

        if is_fb:
            raw_pid = extract_post_id(post.url)
            fb_pid = f"fb_post_{raw_pid}" if raw_pid else None
            if fb_pid and not newest_pid_in_run:
                newest_pid_in_run = fb_pid
            chash = normalized_post_content_hash(post.text)

            # Tầng 1: Trùng chính xác theo Facebook Post ID
            if fb_pid:
                existing_id = db.query(FbCrawledPost).filter(FbCrawledPost.fb_post_id == fb_pid).first()
                if existing_id is not None:
                    existing_id.hit_count = int(existing_id.hit_count or 1) + 1
                    existing_id.last_seen_at = now
                    run.dup_count += 1
                    cleaned += 1
                    if post.images and existing_id.listing_id:
                        _cache_listing_gallery(db, existing_id.listing_id, post.images, merge_existing=True)
                    if acc_group is not None:
                        acc_group.posts_crawled_total = int(acc_group.posts_crawled_total or 0) + 1
                        acc_group.posts_dup_id_total = int(acc_group.posts_dup_id_total or 0) + 1
                        acc_group.last_crawled_at = now
                    if len(snapshot_items) < 500:
                        snapshot_items.append({
                            "url": post.url,
                            "text": post.text[:2500],
                            "images": post.images[:12],
                            "posted_at": post.posted_at.isoformat() if post.posted_at else None,
                            "result": "dup_post_id",
                        })
                    continue

            # Tầng 2: Trùng nội dung tuyệt đối theo SHA-256 văn bản chuẩn hóa (bắt đăng chéo nhiều Group)
            existing_hash = db.query(FbCrawledPost).filter(FbCrawledPost.content_hash == chash).first()
            if existing_hash is not None:
                existing_hash.hit_count = int(existing_hash.hit_count or 1) + 1
                existing_hash.last_seen_at = now
                run.dup_count += 1
                cleaned += 1
                if existing_hash.listing_id:
                    _attach_duplicate_source_url(db, existing_hash.listing_id, post)
                    if post.images:
                        _cache_listing_gallery(db, existing_hash.listing_id, post.images, merge_existing=True)
                if acc_group is not None:
                    acc_group.posts_crawled_total = int(acc_group.posts_crawled_total or 0) + 1
                    acc_group.posts_dup_content_total = int(acc_group.posts_dup_content_total or 0) + 1
                    acc_group.last_crawled_at = now
                if len(snapshot_items) < 500:
                    snapshot_items.append({
                        "url": post.url,
                        "text": post.text[:2500],
                        "images": post.images[:12],
                        "posted_at": post.posted_at.isoformat() if post.posted_at else None,
                        "result": "dup_content_hash",
                    })
                continue

        res = process_raw(db, post)
        cleaned += _record_post_result(db, run, res, raw_images=post.images, cache_media=bool(post.images))

        if is_fb and chash:
            status = res.get("status")
            dedup_result = "new" if status == "new" else ("dup_semantic" if status == "duplicate" else "filtered")
            db.add(
                FbCrawledPost(
                    fb_post_id=fb_pid,
                    content_hash=chash,
                    text_snippet=(post.text or "")[:235],
                    group_id=gid,
                    source_id=src.id,
                    account_c_user=account_c_user,
                    listing_id=res.get("listing_id"),
                    dedup_result=dedup_result,
                    posted_at=post.posted_at,
                    first_seen_at=now,
                    last_seen_at=now,
                    hit_count=1,
                )
            )
            if acc_group is not None:
                acc_group.posts_crawled_total = int(acc_group.posts_crawled_total or 0) + 1
                acc_group.last_crawled_at = now
                if dedup_result == "new":
                    acc_group.posts_new_total = int(acc_group.posts_new_total or 0) + 1
                    acc_group.last_new_post_at = now
                elif dedup_result == "dup_semantic":
                    acc_group.posts_dup_content_total = int(acc_group.posts_dup_content_total or 0) + 1
                else:
                    acc_group.posts_filtered_total = int(acc_group.posts_filtered_total or 0) + 1

        if len(snapshot_items) < 500:
            snapshot_items.append({
                "url": post.url,
                "text": post.text[:2500],
                "images": post.images[:12],
                "posted_at": post.posted_at.isoformat() if post.posted_at else None,
                "result": res.get("status"),
            })

    if acc_group is not None and newest_pid_in_run:
        acc_group.last_post_id = newest_pid_in_run

    if snapshot_items and src.start_url:
        try:
            save_raw_snapshot(
                db,
                source_id=src.id,
                run_id=run.id,
                url=src.start_url,
                payload=json.dumps(snapshot_items, ensure_ascii=False),
            )
        except Exception:
            pass
    return collected, cleaned


def _cache_new_scrapy_images(db, run: CrawlRun, source_name: str) -> None:
    since = (run.started_at or utcnow()) - timedelta(seconds=5)
    matching_ids = select(ListingSource.listing_id).where(ListingSource.source_name == source_name)
    rows = (
        db.query(Listing)
        .filter(Listing.id.in_(matching_ids), Listing.created_at >= since)
        .all()
    )
    for lst in rows:
        imgs = lst.images or []
        if any(isinstance(u, str) and u.startswith("http") for u in imgs):
            try:
                cache_remote_images(db, lst, imgs)
            except Exception as exc:
                log.warning("Lỗi cache ảnh Scrapy listing=%s: %s", lst.id, exc)
                db.rollback()


@celery_app.task(name="app.worker.crawl_source")
def crawl_source(source_id: int) -> dict:
    db = SessionLocal()
    catalog_store.apply(db)
    t0 = time.time()
    src = db.get(CrawlSource, source_id)
    run = CrawlRun(source_id=source_id)
    db.add(run)
    src.status = "running"
    db.commit()
    run_id = run.id
    collected = cleaned = 0
    try:
        if src.connector_type == "rest_api":
            collected, cleaned = _ingest_raw_posts(db, run, src, fetch_helprent(src.start_url, src.name, src.max_pages))
        elif src.connector_type == "chotot_gateway":
            collected, cleaned = _ingest_raw_posts(db, run, src, fetch_chotot_gateway(src.start_url, src.name, max_pages=src.max_pages))
        elif src.connector_type == "trpc_json":
            collected, cleaned = _ingest_raw_posts(db, run, src, fetch_trpc_json(src.start_url, src.name))
        elif src.connector_type == "nextjs_data":
            collected, cleaned = _ingest_raw_posts(db, run, src, fetch_nextjs_data(src.start_url, src.name, max_pages=src.max_pages))
        elif src.connector_type == "community_api":
            collected, cleaned = _ingest_raw_posts(db, run, src, fetch_telegram_public(src.start_url, src.name, max_pages=src.max_pages))
        elif src.kind in ("internal", "manual"):
            pass  # tin chính chủ đăng trực tiếp trên hệ thống, không cần thu thập
        elif src.kind == "sample":
            for post in _fixtures():
                collected += 1
                raw_obj = RawPost(**{**post, "source_name": post.get("source_name") or src.name})
                res = process_raw(db, raw_obj)
                cleaned += _record_post_result(db, run, res)
        elif "facebook.com/groups/" in (src.start_url or "").lower():
            known_ids = _load_known_fb_post_ids(db, src.start_url or "")
            # Theo dõi bài mới nhẹ nhàng: khi đã có sổ cái bài đã quét chỉ lấy tối đa ~25 bài đầu feed;
            # lần quét đầu tối đa 45 bài để tránh cuộn sâu bất thường gây checkpoint cookie.
            max_fb = min(25, max(12, src.max_pages * 6)) if known_ids else min(45, max(20, src.max_pages * 10))
            if fetch_fb_group_posts is not _DEFAULT_FETCH_FB_GROUP_POSTS:
                fb_posts = fetch_fb_group_posts(src.start_url, src.name, max_posts=max_fb)
                fb_meta = {}
            else:
                fb_posts, fb_meta = fetch_fb_group_posts_with_meta(
                    src.start_url,
                    src.name,
                    max_posts=max_fb,
                    db=db,
                    known_post_ids=known_ids,
                )
            collected, cleaned = _ingest_raw_posts(
                db,
                run,
                src,
                fb_posts,
                account_c_user=fb_meta.get("account_c_user"),
            )
        else:
            validate_public_http_url(src.start_url, resolve_dns=True)
            env = {**os.environ, "BACKEND_URL": os.environ.get("BACKEND_URL", "http://localhost:8000"),
                   "INGEST_TOKEN": settings.ingest_token, "RUN_ID": str(run.id), "SOURCE_NAME": src.name}
            cmd = [sys.executable, "-m", "scrapy", "crawl", src.spider or "generic", "-a", f"start_url={src.start_url}",
                   "-a", f"max_pages={src.max_pages}", "-s", "ROBOTSTXT_OBEY=True",
                   "-s", f"DOWNLOAD_DELAY={rate_limit_delay(src.rate_limit)}", "-s", "CONCURRENT_REQUESTS_PER_DOMAIN=1"]
            for k in SELECTOR_KEYS:
                if (src.config or {}).get(k):
                    cmd += ["-a", f"{k}={src.config[k]}"]
            if src.kind == "playwright":
                cmd += ["-a", "use_playwright=1"]
            proc = run_scrapy_process(cmd, env)
            output = f"{proc.stdout}\n{proc.stderr}"
            db.refresh(run)
            collected = run.new_count + run.dup_count + (run.filtered_count or 0) + run.error_count
            cleaned = run.new_count + run.dup_count
            fin_status, fin_msg = finalize_scrapy_run(run, src, proc.returncode, output)
            if fin_status == "error":
                raise RuntimeError(fin_msg or "Scrapy lỗi")
            _cache_new_scrapy_images(db, run, src.name)
        if src.connector_type not in API_CONNECTOR_TYPES and src.kind in ("internal", "manual"):
            run.status = "success"
            src.status = "ok"
        elif src.kind == "sample" or src.connector_type in API_CONNECTOR_TYPES or "facebook.com/groups/" in (src.start_url or "").lower():
            expects_items = src.connector_type in API_CONNECTOR_TYPES or src.kind not in ("internal", "manual")
            run.status = completed_run_status(run.error_count, collected, expects_items)
            if run.status == "partial" and not run.message and collected == 0:
                run.message = "Không tìm thấy tin phù hợp; cần kiểm tra lại selector hoặc phản hồi của nguồn."
            src.status = "ok"
    except Exception as exc:
        db.rollback()
        run = db.get(CrawlRun, run_id) or run
        src = db.get(CrawlSource, source_id) or src
        run.status = "error"
        run.message = str(exc)[:500]
        src.status = "error"
        notify_admins(db, "source_error", f"Nguồn {src.name} thu thập lỗi: {run.message[:120]}", "/admin/nguon", "source_error")
    finally:
        apply_run_health(src, run.status)
        run.finished_at = utcnow()
        src.last_run_at = run.finished_at
        valid = run.new_count
        db.add(PipelineRun(duration_s=int(time.time() - t0), collected=collected, cleaned=cleaned, extracted=cleaned - 0,
                           deduped=valid, scored=valid, indexed=valid, status=run.status))
        db.commit()
        out = {"run_id": run.id, "status": run.status, "new": run.new_count, "dup": run.dup_count, "filtered": run.filtered_count or 0, "errors": run.error_count}
        db.close()
        _release_source_queue_slot(source_id)
    return out


def _is_fb_source(s: CrawlSource) -> bool:
    return (s.connector_type == "fb_group") or ("facebook.com/groups/" in (s.start_url or "").lower())


@celery_app.task(name="app.worker.crawl_due_sources")
def crawl_due_sources() -> list[int]:
    if is_crawler_paused():
        return []
    db = SessionLocal()
    try:
        reap_stale_running_runs(db, stale_minutes=15)
        now = utcnow()
        web_candidates: list[CrawlSource] = []
        fb_candidates: list[CrawlSource] = []
        for s in db.query(CrawlSource).filter(CrawlSource.enabled.is_(True), CrawlSource.status != "running").all():
            is_collector = (s.kind in ("scrapy", "playwright")) or (s.connector_type in API_CONNECTOR_TYPES)
            if not is_collector:
                continue
            if not s.last_run_at or s.last_run_at < now - timedelta(minutes=s.frequency_minutes):
                if _is_fb_source(s):
                    fb_candidates.append(s)
                else:
                    web_candidates.append(s)
        # Xoay vòng nguồn lâu nhất chưa quét + giới hạn theo nhịp để không phình hàng đợi Redis
        web_candidates.sort(key=lambda s: (s.last_run_at is not None, s.last_run_at or now, s.id))
        fb_candidates.sort(key=lambda s: (s.last_run_at is not None, s.last_run_at or now, s.id))
        web_due: list[int] = []
        for s in web_candidates:
            if len(web_due) >= MAX_WEB_SOURCES_PER_BEAT:
                break
            if _acquire_source_queue_slot(s.id, s.frequency_minutes * 60):
                web_due.append(s.id)
        fb_due: list[int] = []
        for s in fb_candidates:
            if len(fb_due) >= MAX_FB_SOURCES_PER_BEAT:
                break
            if _acquire_source_queue_slot(s.id, s.frequency_minutes * 60):
                fb_due.append(s.id)
    finally:
        db.close()

    for sid in web_due:
        crawl_source.delay(sid)
    for idx, sid in enumerate(fb_due):
        crawl_source.apply_async(args=[sid], countdown=idx * FB_BEAT_STAGGER_SECONDS)
    return web_due + fb_due


@celery_app.task(name="app.worker.reap_stale_runs")
def reap_stale_runs_task() -> int:
    db = SessionLocal()
    try:
        return reap_stale_running_runs(db, stale_minutes=15)
    finally:
        db.close()


@celery_app.task(name="app.worker.archive_expired_listings")
def archive_expired_listings_task(verify_live_urls: bool = False) -> dict:
    db = SessionLocal()
    try:
        archived = archive_expired_listings(db, max_age_days=settings.max_post_age_days, verify_live_urls=verify_live_urls, reindex=True)
        purged = purge_expired_listings(db, delete_after_days=settings.hard_delete_age_days, reindex=True)
        return {**archived, **purged}
    finally:
        db.close()


@celery_app.task(name="app.worker.reindex")
def reindex() -> int:
    db = SessionLocal()
    try:
        return reindex_all(db)
    finally:
        db.close()


@celery_app.task(name="app.worker.recompute_risk")
def recompute_risk() -> int:
    db = SessionLocal()
    try:
        catalog_store.apply(db)
        rows = db.query(Listing).filter(Listing.status.in_(["active", "pending"])).all()
        for l in rows:
            apply_risk(db, l)
        db.commit()
        return len(rows)
    finally:
        db.close()


_CHOTOT_DETAIL_ID_RE = __import__("re").compile(r"(?:chotot\.com|nhatot\.com)/.*?[/\-](\d{6,15})\.htm", __import__("re").I)
_SKIP_ENRICH_DOMAINS = ("helprentdanang.com", "muaban.net", "facebook.com", "fb.com")


@celery_app.task(name="app.worker.enrich_missing_phones_batch")
def enrich_missing_phones_batch(
    batch_limit: int = 35,
    target_ids: list[int] | None = None,
    http_get=None,
) -> dict:
    """Bồi đắp tuần tự SĐT & Zalo cho các tin cũ chưa có SĐT ở tốc độ an toàn (tránh 429 Chợ Tốt)."""
    if http_get is None and is_crawler_paused():
        return {"paused": True, "checked": 0, "enriched": 0}

    import httpx
    from parsel import Selector

    r_client = _get_dedupe_redis() if http_get is None else None
    attempted_key = "phongoi:phone_enrich:attempted"
    attempted_ids: set[int] = set()
    if r_client is not None:
        try:
            attempted_ids = {int(x) for x in (r_client.smembers(attempted_key) or set()) if str(x).isdigit()}
        except Exception:
            attempted_ids = set()

    db = SessionLocal()
    checked = 0
    enriched = 0
    chotot_rate_limited = False
    try:
        q = (
            db.query(Listing.id, ListingSource.url)
            .join(ListingSource, ListingSource.listing_id == Listing.id)
            .filter(Listing.status == "active", Listing.contact_phone.is_(None))
        )
        if target_ids:
            q = q.filter(Listing.id.in_(target_ids))
        q = q.order_by(Listing.id.desc()).limit(max(batch_limit * 8, 200))

        candidates: list[tuple[int, str]] = []
        seen: set[int] = set()
        for lid, url in q.all():
            if lid in seen or lid in attempted_ids or not url:
                continue
            low = url.lower()
            if any(dom in low for dom in _SKIP_ENRICH_DOMAINS) and not _CHOTOT_DETAIL_ID_RE.search(url):
                continue
            seen.add(lid)
            candidates.append((lid, url))
            if len(candidates) >= batch_limit:
                break

        client_ctx = (
            None
            if http_get is not None
            else httpx.Client(
                timeout=10.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0.0.0"},
            )
        )
        try:
            client = client_ctx.__enter__() if client_ctx else None
            for lid, url in candidates:
                m_ct = _CHOTOT_DETAIL_ID_RE.search(url)
                if m_ct and chotot_rate_limited:
                    continue

                if client is not None and checked > 0:
                    time.sleep(1.2)

                row = db.get(Listing, lid)
                if not row or row.contact_phone:
                    continue

                checked += 1
                try:
                    if m_ct:
                        api_url = f"https://gateway.chotot.com/v1/public/ad-listing/{m_ct.group(1)}"
                        resp = http_get(api_url) if http_get is not None else client.get(api_url)
                        if resp.status_code == 429:
                            chotot_rate_limited = True
                            continue
                        if r_client is not None:
                            r_client.sadd(attempted_key, str(lid))
                            r_client.expire(attempted_key, 7 * 86400)
                        if resp.status_code != 200:
                            continue
                        ad = (resp.json() or {}).get("ad") or {}
                        if not isinstance(ad, dict):
                            continue
                        info = extract_contact_info(
                            f"{row.description or ''}\n{ad.get('body') or ''}",
                            explicit_phone=str(ad.get("phone") or ad.get("contact_phone") or "") or None,
                            explicit_name=str(ad.get("account_name") or ad.get("full_name") or "").strip() or row.contact_name,
                        )
                    else:
                        resp = http_get(url) if http_get is not None else client.get(url)
                        if resp.status_code == 429:
                            continue
                        if r_client is not None:
                            r_client.sadd(attempted_key, str(lid))
                            r_client.expire(attempted_key, 7 * 86400)
                        if resp.status_code != 200 or not getattr(resp, "text", ""):
                            continue
                        sel = Selector(text=resp.text)
                        bx = "//*[not(ancestor-or-self::header) and not(ancestor-or-self::footer) and not(ancestor-or-self::nav)]"
                        found_p = None
                        for raw_h in sel.xpath(f"{bx}/self::a[starts-with(@href, 'tel:')]/@href | {bx}/@data-phone").getall():
                            cp, _ = normalize_vn_phone(raw_h)
                            if cp:
                                found_p = cp
                                break
                        found_z = sel.xpath(f"{bx}/self::a[contains(@href, 'zalo.me/')]/@href").get()
                        info = extract_contact_info(
                            row.description,
                            explicit_phone=found_p,
                            explicit_zalo_url=found_z,
                            explicit_name=row.contact_name,
                        )

                    if info["contact_phone"]:
                        row.contact_phone = info["contact_phone"]
                        row.contact_name = info["contact_name"]
                        row.has_zalo = bool(info["has_zalo"])
                        row.zalo_status = info["zalo_status"]
                        row.zalo_url = info["zalo_url"]
                        db.commit()
                        index_listing(row)
                        enriched += 1
                except Exception:
                    db.rollback()
        finally:
            if client_ctx:
                client_ctx.__exit__(None, None, None)
    finally:
        db.close()

    return {"paused": False, "checked": checked, "enriched": enriched, "chotot_rate_limited": chotot_rate_limited}

