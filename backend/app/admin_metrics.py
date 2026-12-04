"""Nguồn số liệu dùng chung cho các trang Admin (Tổng quan, Pipeline, Kiểm duyệt).

Mọi con số "24 giờ qua" đều tính từ bảng ``crawl_runs`` qua ``crawl_window_summary`` để
Tổng quan và trang Pipeline luôn hiển thị cùng một kết quả. Phễu xử lý được dựng bởi
``pipeline_funnel`` theo đúng nghĩa giảm dần: Thu thập → Sau lọc → Trích xuất → Tin mới
sau gộp trùng → Chấm rủi ro → Đánh chỉ mục.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Callable

from sqlalchemy import and_, case, func
from sqlalchemy.orm import Session

from .config import settings
from .db import utcnow
from .models import CrawlRun, CrawlSource, Listing, Report

GROUPS = ("website", "fb_group")


def _empty_bucket() -> dict:
    return {"runs": 0, "collected": 0, "new": 0, "dup": 0, "filtered": 0, "errors": 0}


def service_status() -> dict:
    """Trạng thái thật của các dịch vụ phụ trợ (không gán cứng)."""
    from .llm import active_ai_label, llm_available
    from .search import es

    return {
        "elasticsearch": bool(es()),
        "llm": bool(llm_available()),
        "llm_model": active_ai_label(),
        "queue": "redis" if settings.redis_url else "eager",
    }


def crawl_window_summary(db: Session, is_fb_fn: Callable[[CrawlSource], bool], hours: int = 24) -> dict:
    """Tổng hợp kết quả thu thập trong ``hours`` giờ qua, tách Website và Group FB."""
    now = utcnow()
    since = now - timedelta(hours=hours)
    rows = (
        db.query(
            CrawlRun.source_id,
            func.count(CrawlRun.id),
            func.coalesce(func.sum(CrawlRun.new_count), 0),
            func.coalesce(func.sum(CrawlRun.dup_count), 0),
            func.coalesce(func.sum(CrawlRun.filtered_count), 0),
            func.coalesce(func.sum(CrawlRun.error_count), 0),
        )
        .filter(CrawlRun.started_at >= since)
        .group_by(CrawlRun.source_id)
        .all()
    )
    sources = {s.id: s for s in db.query(CrawlSource).filter(CrawlSource.id.in_([r[0] for r in rows])).all()} if rows else {}

    by_group = {g: _empty_bucket() for g in GROUPS}
    for source_id, runs, new, dup, filtered, errors in rows:
        src = sources.get(source_id)
        group = "fb_group" if (src is not None and is_fb_fn(src)) else "website"
        bucket = by_group[group]
        bucket["runs"] += int(runs or 0)
        bucket["new"] += int(new or 0)
        bucket["dup"] += int(dup or 0)
        bucket["filtered"] += int(filtered or 0)
        bucket["errors"] += int(errors or 0)
    for bucket in by_group.values():
        bucket["collected"] = bucket["new"] + bucket["dup"] + bucket["filtered"] + bucket["errors"]

    total = _empty_bucket()
    for bucket in by_group.values():
        for key in total:
            total[key] += bucket[key]

    last_run_at = db.query(func.max(CrawlRun.finished_at)).filter(CrawlRun.started_at >= since).scalar()
    return {
        **total,
        "hours": hours,
        "since": since.isoformat() + "Z",
        "until": now.isoformat() + "Z",
        "last_run_at": last_run_at.isoformat() + "Z" if last_run_at else None,
        "by_group": by_group,
    }


def _stages(collected: int, kept: int, extracted: int, unique_new: int, merged: int, scored: int, indexed: int, services: dict) -> list[dict]:
    llm_on = bool(services.get("llm"))
    es_on = bool(services.get("elasticsearch"))
    return [
        {"key": "collect", "label": "Thu thập", "tool": "Scrapy / Playwright / API", "count": collected},
        {"key": "clean", "label": "Làm sạch, lọc", "tool": "Bộ lọc luật + ML CPU", "count": kept, "removed": max(0, collected - kept)},
        {
            "key": "extract",
            "label": "Trích xuất LLM" if llm_on else "Trích xuất thông tin",
            "tool": "JSON có cấu trúc (LLM)" if llm_on else "Bộ luật + ML CPU",
            "count": extracted,
        },
        {"key": "dedupe", "label": "Gộp tin trùng", "tool": "Ảnh + văn bản", "count": unique_new, "merged": merged},
        {"key": "risk", "label": "Chấm rủi ro", "tool": "Mô hình phân loại", "count": scored},
        {"key": "index", "label": "Đánh chỉ mục", "tool": "Elasticsearch" if es_on else "Chỉ mục SQL", "count": indexed},
    ]


def pipeline_funnel(window: dict, services: dict) -> dict:
    """Phễu 24 giờ dựng từ ``crawl_window_summary`` (cùng số với các thẻ KPI)."""
    collected = int(window["collected"])
    kept = int(window["new"]) + int(window["dup"])
    new = int(window["new"])
    if window["runs"] == 0:
        status = "idle"
    elif window["errors"] and not kept:
        status = "error"
    elif window["errors"]:
        status = "partial"
    else:
        status = "success"
    return {
        "scope": "24h",
        "window_hours": window["hours"],
        "started_at": window["since"],
        "ended_at": window["until"],
        "last_run_at": window["last_run_at"],
        "runs": window["runs"],
        "status": status,
        "stages": _stages(collected, kept, kept, new, int(window["dup"]), new, new, services),
    }


def run_funnel(run, services: dict) -> dict:
    """Phễu của một lượt ``PipelineRun`` lẻ với cùng ngữ nghĩa như phễu 24 giờ."""
    collected = int(run.collected or 0)
    kept = min(collected, int(run.cleaned or 0))
    extracted = min(kept, int(run.extracted or 0))
    unique_new = min(extracted, int(run.deduped or 0))
    scored = min(unique_new, int(run.scored or 0))
    indexed = min(scored, int(run.indexed or 0))
    return {
        "scope": "run",
        "id": run.id,
        "started_at": run.started_at.isoformat() + "Z",
        "duration_s": run.duration_s,
        "status": run.status,
        "stages": _stages(collected, kept, extracted, unique_new, max(0, kept - unique_new), scored, indexed, services),
    }


def kpis_from_window(window: dict) -> dict:
    """4 nhóm kết quả cộng lại đúng bằng tổng thu thập: mới, trùng, đã lọc/lỗi."""
    collected = int(window["collected"])
    new = int(window["new"])
    dup = int(window["dup"])
    filtered = int(window["filtered"]) + int(window["errors"])

    def pct(x: int) -> float:
        return round(x / collected * 100, 1) if collected else 0

    return {
        "collected_24h": collected,
        "valid_24h": new,
        "valid_rate": pct(new),
        "merged_24h": dup,
        "merged_rate": pct(dup),
        "filtered_24h": filtered,
        "filtered_rate": pct(filtered),
        "errors_24h": int(window["errors"]),
    }


def recent_crawl_runs(db: Session, is_fb_fn: Callable[[CrawlSource], bool], limit: int = 12) -> list[dict]:
    rows = (
        db.query(CrawlRun, CrawlSource)
        .join(CrawlSource, CrawlSource.id == CrawlRun.source_id)
        .order_by(CrawlRun.started_at.desc(), CrawlRun.id.desc())
        .limit(limit)
        .all()
    )
    out = []
    for run, src in rows:
        new, dup = int(run.new_count or 0), int(run.dup_count or 0)
        filtered, errors = int(run.filtered_count or 0), int(run.error_count or 0)
        out.append(
            {
                "id": run.id,
                "source_id": src.id,
                "source_name": src.name,
                "source_group": "fb_group" if is_fb_fn(src) else "website",
                "started_at": run.started_at.isoformat() + "Z",
                "duration_s": int((run.finished_at - run.started_at).total_seconds()) if run.finished_at else None,
                "status": run.status,
                "collected": new + dup + filtered + errors,
                "new": new,
                "dup": dup,
                "filtered": filtered,
                "errors": errors,
                "message": run.message or "",
            }
        )
    return out


def moderation_counts(db: Session) -> dict:
    """Số đếm kiểm duyệt khớp đúng trang Kiểm duyệt & trang Báo cáo vi phạm."""
    flagged_cond = and_(Listing.status == "active", Listing.risk_score >= 50, Listing.risk_dismissed.is_(False))
    reported_ids = {lid for (lid,) in db.query(Report.listing_id).filter(Report.status.in_(["new", "processing"])).distinct().all()}
    ai_flagged_raw, pending_raw, high_risk_raw, reported_also_raw = db.query(
        func.coalesce(func.sum(case((flagged_cond, 1), else_=0)), 0),
        func.coalesce(func.sum(case((Listing.status == "pending", 1), else_=0)), 0),
        func.coalesce(func.sum(case((Listing.risk_level == "high", 1), else_=0)), 0),
        func.coalesce(func.sum(case((and_(flagged_cond, Listing.id.in_(list(reported_ids))), 1), else_=0)), 0)
        if reported_ids
        else func.coalesce(0, 0),
    ).one()
    ai_flagged = int(ai_flagged_raw or 0)
    reported_also_flagged = int(reported_also_raw or 0) if reported_ids else 0
    since_30d = utcnow() - timedelta(days=30)
    return {
        "queue": ai_flagged + len(reported_ids) - reported_also_flagged,
        "ai_flagged": ai_flagged,
        "reported_listings": len(reported_ids),
        "pending": int(pending_raw or 0),
        "reports_new": int(db.query(func.count(Report.id)).filter(Report.created_at >= since_30d, Report.status == "new").scalar() or 0),
        "high_risk": int(high_risk_raw or 0),
    }
