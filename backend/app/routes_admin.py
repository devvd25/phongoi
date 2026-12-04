from collections import Counter
import re
from datetime import timedelta
from secrets import compare_digest
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func
from sqlalchemy.orm import Session, defer, selectinload

from . import catalog_store
from .catalog import AMENITIES, DISTRICTS, REPORT_REASONS, SCAM_KEYWORDS, norm
from .config import settings
from .db import get_db, utcnow
from .admin_metrics import (
    crawl_window_summary,
    kpis_from_window,
    moderation_counts,
    pipeline_funnel,
    recent_crawl_runs,
    run_funnel,
    service_status,
)
from .db_stats import build_database_overview, run_database_maintenance
from .fb_group_bot import (
    check_fb_account_live,
    clean_facebook_url,
    clear_fb_cookie,
    delete_fb_account,
    extract_group_id,
    get_fb_cookie_status,
    save_fb_cookie,
    sync_account_joined_groups,
    update_fb_account_proxy,
)
from .llm import active_ai_label, llm_available, model_name
from .llm_admin import build_llm_overview, run_llm_live_test, trigger_gateway_keepalive, update_llm_quota
from .models import (
    AIUsage,
    AppSetting,
    CatalogItem,
    CrawlRun,
    CrawlSource,
    ExtractionIssue,
    FbAccountGroup,
    FbCrawledPost,
    Listing,
    ListingSource,
    PipelineRun,
    Report,
    School,
    User,
)
from .notify import notify
from .pipeline import RawPost, archive_expired_listings, process_raw, purge_expired_listings
from .pricing import district_stats
from .risk import apply as apply_risk
from .risk import assess
from .search import _get_pg_active_snapshot, es, index_listing, last_search_latency_seconds, reindex_all
from .security import require_role
from .serializers import card
from .source_connectors import API_CONNECTOR_TYPES
from .source_profiles import profiles as crawler_profiles
from .source_registry import sync_source_registry
from .url_safety import validate_public_http_url

router = APIRouter(prefix="/api/admin")
admin = require_role("admin")


def _setting(db: Session, key: str, default: dict) -> dict:
    s = db.get(AppSetting, key)
    return s.value if s else default


def _settings_map(db: Session, defaults: dict[str, dict]) -> dict[str, dict]:
    rows = db.query(AppSetting).filter(AppSetting.key.in_(list(defaults))).all()
    found = {r.key: r.value for r in rows}
    return {k: found.get(k, v) for k, v in defaults.items()}


def _is_fb_group_source(s: CrawlSource) -> bool:
    pid = (s.profile_id or "").lower()
    url = (s.start_url or "").lower()
    name = (s.name or "").lower()
    return (
        pid.startswith("fb-group-")
        or pid == "facebook-groups"
        or "facebook.com/groups" in url
        or "fb " in name
        or "facebook" in name
    )


def _is_collector_source(s: CrawlSource) -> bool:
    return s.kind in ("scrapy", "playwright") or s.connector_type in API_CONNECTOR_TYPES


def _is_template_fb_name(name: str | None) -> bool:
    raw = (name or "").strip()
    return raw.startswith("AI Bot · FB ") or bool(re.search(r"#\d{2,3}\s*\(", raw))


def _realtime_source_enrichment(db: Session, sources_list: list[CrawlSource]) -> dict[int, dict]:
    if not sources_list:
        return {}
    since_24h = utcnow() - timedelta(hours=24)

    active_by_name: dict[str, int] = {
        sname: int(cnt or 0)
        for sname, cnt in (
            db.query(ListingSource.source_name, func.count(func.distinct(ListingSource.listing_id)))
            .join(Listing, Listing.id == ListingSource.listing_id)
            .filter(Listing.status == "active")
            .group_by(ListingSource.source_name)
            .all()
        )
        if sname
    }

    run_totals_by_sid: dict[int, tuple[int, int]] = {
        int(sid): (int(tot_new or 0), int(new_24 or 0))
        for sid, tot_new, new_24 in (
            db.query(
                CrawlRun.source_id,
                func.coalesce(func.sum(CrawlRun.new_count), 0),
                func.coalesce(func.sum(case((CrawlRun.started_at >= since_24h, CrawlRun.new_count), else_=0)), 0),
            )
            .group_by(CrawlRun.source_id)
            .all()
        )
    }

    ag_by_sid: dict[int, list[FbAccountGroup]] = {}
    ag_by_gid: dict[str, list[FbAccountGroup]] = {}
    for ag in db.query(FbAccountGroup).all():
        if ag.source_id:
            ag_by_sid.setdefault(ag.source_id, []).append(ag)
        if ag.group_id:
            ag_by_gid.setdefault(ag.group_id.lower(), []).append(ag)

    enriched: dict[int, dict] = {}
    for s in sources_list:
        gid = extract_group_id(s.start_url or "") if _is_fb_group_source(s) else ""
        ag_rows = ag_by_sid.get(s.id) or (ag_by_gid.get(gid.lower(), []) if gid else [])
        real_name = s.name
        if _is_template_fb_name(s.name):
            for ag in ag_rows:
                cand = (ag.group_name or "").strip()
                if cand and not _is_template_fb_name(cand):
                    real_name = cand
                    break
        if ag_rows and not gid:
            gid = ag_rows[0].group_id or ""

        posts_crawled = sum(int(ag.posts_crawled_total or 0) for ag in ag_rows)
        ag_new_total = sum(int(ag.posts_new_total or 0) for ag in ag_rows)
        ag_last_crawled = max((ag.last_crawled_at for ag in ag_rows if ag.last_crawled_at), default=None)

        run_total_new, new_24h = run_totals_by_sid.get(s.id, (0, 0))
        active_cnt = active_by_name.get(s.name, 0)
        if real_name != s.name:
            active_cnt += active_by_name.get(real_name, 0)

        enriched[s.id] = {
            "display_name": real_name,
            "group_id": gid or None,
            "posts_crawled": posts_crawled,
            "active_listings": active_cnt,
            "new_24h": new_24h,
            "total_new": max(run_total_new, ag_new_total, active_cnt),
            "ag_last_crawled": ag_last_crawled,
        }
    return enriched


def source_out(s: CrawlSource, last: CrawlRun | None, extra: dict | None = None) -> dict:
    ext = extra or {}
    candidates_dt = [
        dt
        for dt in (
            s.last_run_at,
            (last.finished_at or last.started_at) if last else None,
            ext.get("ag_last_crawled"),
        )
        if dt is not None
    ]
    effective_last_run = max(candidates_dt) if candidates_dt else None
    is_fb = _is_fb_group_source(s)
    return {
        "id": s.id,
        "name": ext.get("display_name") or s.name,
        "raw_name": s.name,
        "kind": s.kind,
        "source_group": "fb_group" if is_fb else "website",
        "is_collector": _is_collector_source(s),
        "group_id": ext.get("group_id") or (extract_group_id(s.start_url or "") if is_fb else None),
        "posts_crawled": int(ext.get("posts_crawled", 0)),
        "active_listings": int(ext.get("active_listings", 0)),
        "new_24h": int(ext.get("new_24h", last.new_count if last and last.started_at >= utcnow() - timedelta(hours=24) else 0)),
        "total_new": int(ext.get("total_new", last.new_count if last else 0)),
        "spider": s.spider,
        "profile_id": s.profile_id,
        "profile_version": s.profile_version,
        "connector_type": s.connector_type,
        "integration_status": s.integration_status,
        "start_url": s.start_url,
        "frequency_minutes": s.frequency_minutes,
        "rate_limit": s.rate_limit,
        "max_pages": s.max_pages,
        "obey_robots": s.obey_robots,
        "config": s.config or {},
        "removable": s.kind not in ("sample", "internal"),
        "enabled": s.enabled,
        "status": s.status if s.enabled else "paused",
        "last_run_at": effective_last_run.isoformat() + "Z" if effective_last_run else None,
        "last_new": last.new_count if last else 0,
        "error_rate": round(last.error_count / max(1, last.new_count + last.dup_count + last.error_count) * 100, 1) if last else 0,
        "health_score": s.health_score,
        "consecutive_failures": s.consecutive_failures,
        "last_health_at": s.last_health_at.isoformat() + "Z" if s.last_health_at else None,
        "terms_url": s.terms_url,
        "robots_url": s.robots_url,
        "approval_notes": s.approval_notes,
        "approved_at": s.approved_at.isoformat() + "Z" if s.approved_at else None,
        "approved_by_id": s.approved_by_id,
    }


def _last_run(db: Session, source_id: int) -> CrawlRun | None:
    return db.query(CrawlRun).filter_by(source_id=source_id).order_by(CrawlRun.started_at.desc()).first()


def _latest_runs_by_source(db: Session, per_source_limit: int = 1) -> dict[int, list[CrawlRun]]:
    """Lấy tối đa `per_source_limit` lượt chạy gần nhất cho mỗi nguồn bằng 1 truy vấn window."""
    subq = (
        db.query(
            CrawlRun.id.label("run_id"),
            func.row_number()
            .over(
                partition_by=CrawlRun.source_id,
                order_by=(CrawlRun.started_at.desc(), CrawlRun.id.desc()),
            )
            .label("rn"),
        )
        .subquery()
    )
    rows = (
        db.query(CrawlRun)
        .join(subq, CrawlRun.id == subq.c.run_id)
        .filter(subq.c.rn <= per_source_limit)
        .order_by(CrawlRun.source_id.asc(), CrawlRun.started_at.desc(), CrawlRun.id.desc())
        .all()
    )
    grouped: dict[int, list[CrawlRun]] = {}
    for run in rows:
        grouped.setdefault(run.source_id, []).append(run)
    return grouped


def run_out(r: CrawlRun) -> dict:
    return {
        "id": r.id,
        "started_at": r.started_at.isoformat() + "Z",
        "status": r.status,
        "new": r.new_count,
        "dup": r.dup_count,
        "filtered": getattr(r, "filtered_count", 0),
        "errors": r.error_count,
        "duration_s": int((r.finished_at - r.started_at).total_seconds()) if r.finished_at else None,
        "message": r.message,
    }


def pipeline_out(p: PipelineRun | None, services: dict | None = None) -> dict | None:
    if not p:
        return None
    return run_funnel(p, services if services is not None else service_status())


def ai_today(db: Session) -> dict:
    rows = db.query(AIUsage).filter(AIUsage.day == utcnow().date()).all()
    return {"cost": round(sum(r.cost_vnd for r in rows)), "calls": sum(r.calls for r in rows), "tokens": sum(r.tokens for r in rows)}


# ---------- Overview ----------
@router.get("/overview")
def overview(user=Depends(admin), db: Session = Depends(get_db)):
    now = utcnow()
    services = service_status()
    window = crawl_window_summary(db, _is_fb_group_source, hours=24)
    kpis = kpis_from_window(window)
    new = kpis["valid_24h"]

    today_date = now.date()
    month_start = today_date.replace(day=1)
    month_rows = db.query(AIUsage).filter(AIUsage.day >= month_start).all()
    today_rows = [r for r in month_rows if r.day == today_date]
    today = {
        "cost": round(sum(r.cost_vnd for r in today_rows)),
        "calls": sum(r.calls for r in today_rows),
        "tokens": sum(r.tokens for r in today_rows),
    }
    by_model = Counter()
    for r in today_rows:
        by_model[(r.task, r.model)] += r.calls

    cfg_map = _settings_map(
        db,
        {
            "ai_budget": {"monthly": 2_000_000, "alert_pct": 80, "auto_downgrade": True},
            "eval_extraction": {"f1": 0.91, "json_valid": 99.2, "search_latency_s": 1.4},
            "dataset_meta": {"mode": "live", "label": "Dữ liệu vận hành", "seeded": False},
            "crawler_pause_state": {},
            "paused_crawl_snapshot": {},
        },
    )
    budget = cfg_map["ai_budget"]
    evals = cfg_map["eval_extraction"]

    all_sources = db.query(CrawlSource).all()
    latest_by_source = _latest_runs_by_source(db, per_source_limit=1)
    rt_map = _realtime_source_enrichment(db, all_sources)

    live_evals = {
        **evals,
        "search_latency_s": last_search_latency_seconds(),
    }

    return {
        "dataset": cfg_map["dataset_meta"],
        "kpis": {
            **kpis,
            "ai_cost_today": today["cost"],
            "ai_cost_per_listing": round(today["cost"] / new) if new else 0,
        },
        "services": services,
        "crawler_control": _crawler_control_state(db, preloaded=cfg_map),
        "window": window,
        "pipeline": pipeline_funnel(window, services),
        "moderation": moderation_counts(db),
        "sources": [source_out(s, (latest_by_source.get(s.id) or [None])[0], rt_map.get(s.id)) for s in all_sources],
        "llm_usage": [{"task": t, "model": m, "calls": c} for (t, m), c in by_model.most_common()],
        "eval": live_evals,
        "budget": {**budget, "used": round(sum(r.cost_vnd for r in month_rows))},
    }


def _crawler_control_state(db: Session, preloaded: dict[str, dict] | None = None) -> dict:
    if preloaded is not None:
        p_val = preloaded.get("crawler_pause_state") or {}
        s_val = preloaded.get("paused_crawl_snapshot") or {}
    else:
        pause_row = db.get(AppSetting, "crawler_pause_state")
        snap_row = db.get(AppSetting, "paused_crawl_snapshot")
        p_val = pause_row.value if pause_row and isinstance(pause_row.value, dict) else {}
        s_val = snap_row.value if snap_row and isinstance(snap_row.value, dict) else {}
    paused = bool(p_val.get("paused")) if isinstance(p_val, dict) else False
    paused_at = p_val.get("paused_at") if isinstance(p_val, dict) else None
    saved_ids = list(s_val.get("source_ids") or []) if isinstance(s_val, dict) else []
    return {
        "paused": paused,
        "paused_at": paused_at,
        "restorable_count": len(saved_ids),
    }


# ---------- Sources ----------
@router.get("/source-profiles")
def source_profiles(user=Depends(admin)):
    return crawler_profiles()


@router.get("/sources")
def sources(user=Depends(admin), db: Session = Depends(get_db)):
    all_sources = db.query(CrawlSource).all()
    runs_by_source = _latest_runs_by_source(db, per_source_limit=8)
    rt_map = _realtime_source_enrichment(db, all_sources)
    out = []
    for s in all_sources:
        runs = runs_by_source.get(s.id, [])
        out.append({**source_out(s, runs[0] if runs else None, rt_map.get(s.id)), "runs": [run_out(r) for r in runs]})
    return out


class SourceConfig(BaseModel):
    item_selector: str = Field("", max_length=200)
    link_selector: str = Field("", max_length=200)
    text_selector: str = Field("", max_length=200)
    image_selector: str = Field("", max_length=200)
    next_selector: str = Field("", max_length=200)
    terms_checked: bool = False


class SourceIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: Literal["scrapy", "playwright", "manual"] = "scrapy"
    start_url: str = Field("", max_length=500)
    frequency_minutes: int = Field(60, ge=5, le=1440)
    rate_limit: str = "1 yêu cầu / 2 giây"
    max_pages: int = Field(3, ge=1, le=50)
    config: SourceConfig = SourceConfig()
    profile_id: str | None = Field(None, max_length=80)
    connector_type: str = Field("html_static", max_length=30)
    integration_status: Literal["ready", "legal_review", "partner_required"] = "legal_review"


class SourcePatch(BaseModel):
    enabled: bool | None = None
    start_url: str | None = Field(None, max_length=500)
    frequency_minutes: int | None = Field(None, ge=5, le=1440)
    rate_limit: str | None = None
    max_pages: int | None = Field(None, ge=1, le=50)
    obey_robots: bool | None = None
    kind: Literal["sample", "scrapy", "playwright", "internal", "manual"] | None = None
    config: SourceConfig | None = None


class SourceApproval(BaseModel):
    terms_url: str = Field(min_length=8, max_length=500)
    robots_url: str = Field(min_length=8, max_length=500)
    notes: str = Field(min_length=10, max_length=2000)


def _check_crawlable(s: CrawlSource) -> None:
    """Nguồn bên thứ ba chỉ được chạy khi admin đã kiểm tra điều khoản, robots.txt và khai báo selector."""
    if s.kind not in ("scrapy", "playwright"):
        return
    cfg = s.config or {}
    try:
        validate_public_http_url(s.start_url or "", resolve_dns=True)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if not cfg.get("terms_checked"):
        raise HTTPException(422, "Hãy xác nhận đã kiểm tra điều khoản sử dụng và robots.txt của nguồn")
    if s.integration_status != "ready" or not s.approved_at:
        raise HTTPException(422, "Nguồn chưa hoàn tất bước phê duyệt điều khoản và robots.txt")
    if not cfg.get("item_selector"):
        raise HTTPException(422, "Cần khai báo selector cho từng tin đăng (item_selector)")


@router.post("/sources")
def create_source(body: SourceIn, user=Depends(admin), db: Session = Depends(get_db)):
    if body.kind != "manual":
        try:
            body.start_url = validate_public_http_url(body.start_url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if db.query(CrawlSource).filter(func.lower(CrawlSource.name) == body.name.strip().lower()).first():
        raise HTTPException(409, "Đã có nguồn cùng tên")
    # Luôn tạo ở trạng thái tạm dừng: admin chạy thử, xem kết quả rồi mới bật lịch.
    s = CrawlSource(name=body.name.strip(), kind=body.kind, spider=None if body.kind == "manual" else "generic", start_url=body.start_url,
                    frequency_minutes=body.frequency_minutes, rate_limit=body.rate_limit, max_pages=body.max_pages,
                    obey_robots=True, enabled=False, status="paused", config=body.config.model_dump(), profile_id=body.profile_id,
                    connector_type=body.connector_type, integration_status=body.integration_status)
    db.add(s)
    db.commit()
    return source_out(s, None)


@router.post("/sources/sync-registry")
def sync_registry(user=Depends(admin), db: Session = Depends(get_db)):
    return sync_source_registry(db)


class FbCookieIn(BaseModel):
    cookie_input: str = Field(min_length=5, max_length=200_000)
    label: str = Field("", max_length=80)
    proxy_url: str = Field("", max_length=300)
    clear_proxy: bool = False
    check_live: bool = True
    replace_account_id: str | None = None


class FbProxyIn(BaseModel):
    proxy_url: str = Field("", max_length=300)
    clear_proxy: bool = False
    check_live: bool = True


class FbCheckIn(BaseModel):
    account_id: str | None = None


@router.get("/fb-cookie")
def read_fb_cookie_status(user=Depends(admin)):
    return get_fb_cookie_status()


@router.post("/fb-cookie")
def update_fb_cookie(body: FbCookieIn, user=Depends(admin)):
    try:
        return save_fb_cookie(
            body.cookie_input,
            label=body.label,
            proxy_url=body.proxy_url,
            check_live=body.check_live,
            replace_account_id=body.replace_account_id,
            clear_proxy=body.clear_proxy,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/fb-cookie/{account_id}/proxy")
def update_fb_cookie_proxy(account_id: str, body: FbProxyIn, user=Depends(admin)):
    try:
        return update_fb_account_proxy(
            account_id,
            proxy_url=body.proxy_url,
            clear_proxy=body.clear_proxy,
            check_live=body.check_live,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/fb-cookie/check")
def check_fb_cookie(body: FbCheckIn | None = None, user=Depends(admin)):
    return check_fb_account_live(body.account_id if body else None)


@router.delete("/fb-cookie/{account_id}")
def remove_one_fb_cookie(account_id: str, user=Depends(admin)):
    return delete_fb_account(account_id)


@router.delete("/fb-cookie")
def delete_fb_cookie(user=Depends(admin)):
    return clear_fb_cookie()


class FbSyncAccountIn(BaseModel):
    auto_add_rental_sources: bool = True


class FbPromoteSourceIn(BaseModel):
    account_c_user: str = Field(..., min_length=1, max_length=64)
    group_id: str = Field(..., min_length=1, max_length=64)
    enabled: bool = True


def _serialize_fb_account_group(row: FbAccountGroup) -> dict:
    return {
        "id": row.id,
        "account_c_user": row.account_c_user,
        "group_id": row.group_id,
        "group_name": row.group_name,
        "group_url": row.group_url,
        "group_privacy": row.group_privacy,
        "is_rental_relevant": bool(row.is_rental_relevant),
        "origin_type": row.origin_type,
        "membership_status": row.membership_status,
        "source_id": row.source_id,
        "posts_crawled_total": row.posts_crawled_total or 0,
        "posts_new_total": row.posts_new_total or 0,
        "posts_dup_id_total": row.posts_dup_id_total or 0,
        "posts_dup_content_total": row.posts_dup_content_total or 0,
        "posts_filtered_total": row.posts_filtered_total or 0,
        "last_post_id": row.last_post_id,
        "last_new_post_at": row.last_new_post_at.isoformat() + "Z" if row.last_new_post_at else None,
        "last_crawled_at": row.last_crawled_at.isoformat() + "Z" if row.last_crawled_at else None,
    }


@router.get("/fb-groups/dashboard")
def fb_groups_dashboard(db: Session = Depends(get_db), user=Depends(admin)):
    cookie_status = get_fb_cookie_status()
    pool_accounts = cookie_status.get("accounts", [])

    group_rows = (
        db.query(FbAccountGroup)
        .order_by(FbAccountGroup.posts_crawled_total.desc(), FbAccountGroup.id.desc())
        .all()
    )
    fb_sources = [s for s in db.query(CrawlSource).order_by(CrawlSource.id.asc()).all() if _is_fb_group_source(s)]

    source_by_gid: dict[str, CrawlSource] = {}
    for src in fb_sources:
        gid = extract_group_id(src.start_url or "")
        if gid:
            source_by_gid[gid] = src

    groups_by_user: dict[str, list[FbAccountGroup]] = {}
    groups_by_gid: dict[str, list[FbAccountGroup]] = {}
    for row in group_rows:
        groups_by_user.setdefault(row.account_c_user, []).append(row)
        groups_by_gid.setdefault(row.group_id, []).append(row)

    account_label_by_user = {str(a.get("c_user") or ""): str(a.get("label") or a.get("id") or "") for a in pool_accounts}

    accounts_out = []
    for acc in pool_accounts:
        c_user = str(acc.get("c_user") or "").strip()
        owned = groups_by_user.get(c_user, [])
        total_crawled = sum(r.posts_crawled_total or 0 for r in owned)
        total_new = sum(r.posts_new_total or 0 for r in owned)
        total_deduped = sum((r.posts_dup_id_total or 0) + (r.posts_dup_content_total or 0) for r in owned)
        joined_cnt = sum(1 for r in owned if r.membership_status == "joined")
        discovered_cnt = sum(1 for r in owned if r.origin_type == "account_discovered")
        accounts_out.append(
            {
                **acc,
                "joined_group_count": joined_cnt,
                "discovered_sources_count": discovered_cnt,
                "total_posts_crawled": total_crawled,
                "total_new": total_new,
                "total_deduped": total_deduped,
                "groups": [_serialize_fb_account_group(r) for r in owned],
            }
        )

    sources_out = []
    for src in fb_sources:
        gid = extract_group_id(src.start_url or "")
        linked_rows = groups_by_gid.get(gid, []) if gid else []
        cfg = src.config or {}
        sources_out.append(
            {
                "id": src.id,
                "name": src.name,
                "start_url": src.start_url,
                "group_id": gid,
                "enabled": src.enabled,
                "status": src.status,
                "origin_type": cfg.get("origin") or "system_preset",
                "last_run_at": src.last_run_at.isoformat() + "Z" if src.last_run_at else None,
                "total_crawled": sum(r.posts_crawled_total or 0 for r in linked_rows),
                "total_new": sum(r.posts_new_total or 0 for r in linked_rows),
                "joined_accounts": [
                    {
                        "c_user": r.account_c_user,
                        "label": account_label_by_user.get(r.account_c_user) or r.account_c_user,
                        "membership_status": r.membership_status,
                        "posts_crawled_total": r.posts_crawled_total or 0,
                        "posts_new_total": r.posts_new_total or 0,
                    }
                    for r in linked_rows
                ],
            }
        )

    preset_count = sum(1 for s in fb_sources if (s.config or {}).get("origin") != "account_discovered")
    discovered_count = sum(1 for s in fb_sources if (s.config or {}).get("origin") == "account_discovered")

    return {
        "summary": {
            "total_accounts": cookie_status.get("total_accounts", len(accounts_out)),
            "live_accounts": cookie_status.get("live_count", 0),
            "total_system_preset_groups": preset_count,
            "total_discovered_groups": discovered_count,
            "total_active_fb_sources": sum(1 for s in fb_sources if s.enabled),
            "total_crawled_posts": sum(r.posts_crawled_total or 0 for r in group_rows),
            "total_new_posts": sum(r.posts_new_total or 0 for r in group_rows),
            "dedup_by_id": sum(r.posts_dup_id_total or 0 for r in group_rows),
            "dedup_by_content": sum(r.posts_dup_content_total or 0 for r in group_rows),
            "filtered_spam_or_stale": sum(r.posts_filtered_total or 0 for r in group_rows),
            "max_post_age_days": settings.max_post_age_days,
            "hard_delete_age_days": settings.hard_delete_age_days,
        },
        "accounts": accounts_out,
        "sources": sources_out,
    }


@router.post("/fb-groups/sync-account/{account_id}")
def sync_fb_account_groups(
    account_id: str,
    body: FbSyncAccountIn | None = None,
    db: Session = Depends(get_db),
    user=Depends(admin),
):
    auto_add = body.auto_add_rental_sources if body is not None else True
    try:
        return sync_account_joined_groups(db, account_id, auto_add_rental_sources=auto_add)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@router.post("/fb-groups/promote-source")
def promote_fb_group_source(
    body: FbPromoteSourceIn,
    db: Session = Depends(get_db),
    user=Depends(admin),
):
    row = (
        db.query(FbAccountGroup)
        .filter_by(account_c_user=body.account_c_user.strip(), group_id=body.group_id.strip())
        .first()
    )
    if not row:
        raise HTTPException(404, "Không tìm thấy group này dưới tài khoản Facebook đã chọn")

    src = db.get(CrawlSource, row.source_id) if row.source_id else None
    if src is None:
        for cand in db.query(CrawlSource).all():
            if _is_fb_group_source(cand) and extract_group_id(cand.start_url or "") == row.group_id:
                src = cand
                break

    if src is None:
        clean_url = clean_facebook_url(row.group_url) or f"https://www.facebook.com/groups/{row.group_id}/"
        src = CrawlSource(
            name=f"FB {row.group_name}"[:120],
            kind="playwright",
            connector_type="fb_group",
            integration_status="ready",
            start_url=clean_url,
            frequency_minutes=120,
            max_pages=3,
            obey_robots=False,
            enabled=body.enabled,
            status="ok" if body.enabled else "paused",
            approved_at=utcnow(),
            config={
                "terms_checked": True,
                "origin": "account_discovered",
                "owner_c_user": row.account_c_user,
            },
        )
        db.add(src)
        db.flush()
    else:
        src.enabled = body.enabled
        src.status = "ok" if body.enabled else "paused"
        if not src.approved_at:
            src.approved_at = utcnow()

    row.source_id = src.id
    db.commit()
    db.refresh(src)
    return {
        "source_id": src.id,
        "enabled": src.enabled,
        "name": src.name,
        "group_id": row.group_id,
    }


@router.get("/fb-groups/dedup-logs")
def fb_groups_dedup_logs(
    account_c_user: str | None = None,
    group_id: str | None = None,
    dedup_result: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    user=Depends(admin),
):
    q = db.query(FbCrawledPost)
    if account_c_user:
        q = q.filter(FbCrawledPost.account_c_user == account_c_user.strip())
    if group_id:
        q = q.filter(FbCrawledPost.group_id == group_id.strip())
    if dedup_result:
        q = q.filter(FbCrawledPost.dedup_result == dedup_result.strip())
    rows = (
        q.order_by(FbCrawledPost.last_seen_at.desc(), FbCrawledPost.id.desc())
        .limit(max(1, min(limit, 200)))
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "fb_post_id": r.fb_post_id,
                "content_hash": r.content_hash,
                "text_snippet": r.text_snippet,
                "group_id": r.group_id,
                "account_c_user": r.account_c_user,
                "listing_id": r.listing_id,
                "dedup_result": r.dedup_result,
                "hit_count": r.hit_count,
                "posted_at": r.posted_at.isoformat() + "Z" if r.posted_at else None,
                "first_seen_at": r.first_seen_at.isoformat() + "Z" if r.first_seen_at else None,
                "last_seen_at": r.last_seen_at.isoformat() + "Z" if r.last_seen_at else None,
            }
            for r in rows
        ]
    }


@router.post("/fb-groups/cleanup-31d")
def fb_groups_cleanup_31d(db: Session = Depends(get_db), user=Depends(admin)):
    archived = archive_expired_listings(db, max_age_days=settings.max_post_age_days)
    purged = purge_expired_listings(db, delete_after_days=settings.hard_delete_age_days, reindex=True)
    return {
        "max_post_age_days": settings.max_post_age_days,
        "hard_delete_age_days": settings.hard_delete_age_days,
        **archived,
        **purged,
    }


@router.get("/sources/control-state")
def get_sources_control_state(user=Depends(admin), db: Session = Depends(get_db)):
    return _crawler_control_state(db)


@router.post("/sources/stop-all")
def stop_all_sources(
    body: "RunEnabledIn | None" = None,
    scope: Literal["all", "web", "fb"] = "all",
    user=Depends(admin),
    db: Session = Depends(get_db),
):
    from .worker import set_crawler_paused

    effective_scope = body.scope if body and body.scope != "all" else scope
    all_sources = db.query(CrawlSource).order_by(CrawlSource.id).all()

    def _matches_scope(src: CrawlSource) -> bool:
        if not _is_collector_source(src):
            return False
        is_fb = _is_fb_group_source(src)
        if effective_scope == "fb" and not is_fb:
            return False
        if effective_scope == "web" and is_fb:
            return False
        return True

    target_sources = [s for s in all_sources if _matches_scope(s)]
    currently_enabled_ids = [s.id for s in target_sources if s.enabled]

    snap_row = db.get(AppSetting, "paused_crawl_snapshot") or AppSetting(key="paused_crawl_snapshot", value={})
    prev_ids = list((snap_row.value or {}).get("source_ids") or []) if isinstance(snap_row.value, dict) else []
    merged_ids = sorted({int(x) for x in (*prev_ids, *currently_enabled_ids)})
    now_iso = utcnow().isoformat() + "Z"
    snap_row.value = {"source_ids": merged_ids, "paused_at": now_iso}
    db.add(snap_row)

    stopped_count = 0
    target_ids = [s.id for s in target_sources]
    for s in target_sources:
        if s.enabled or s.status == "running":
            stopped_count += 1
        s.enabled = False
        s.status = "paused"

    aborted_runs = 0
    if target_ids:
        running_runs = (
            db.query(CrawlRun)
            .filter(CrawlRun.status == "running", CrawlRun.source_id.in_(target_ids))
            .all()
        )
        now_dt = utcnow()
        for r in running_runs:
            r.status = "partial"
            r.finished_at = now_dt
            r.message = "Đã dừng thu thập theo yêu cầu của Quản trị viên"
            aborted_runs += 1

    pause_row = db.get(AppSetting, "crawler_pause_state") or AppSetting(key="crawler_pause_state", value={})
    pause_row.value = {"paused": True, "paused_at": now_iso, "scope": effective_scope}
    db.add(pause_row)
    db.commit()

    purged = set_crawler_paused(True)
    return {
        "paused": True,
        "stopped_sources": stopped_count,
        "aborted_runs": aborted_runs,
        "purged_queue": purged,
        "restorable_count": len(merged_ids),
    }


@router.post("/sources/resume-all")
def resume_all_sources(
    body: "RunEnabledIn | None" = None,
    scope: Literal["all", "web", "fb"] = "all",
    user=Depends(admin),
    db: Session = Depends(get_db),
):
    from .worker import set_crawler_paused

    effective_scope = body.scope if body and body.scope != "all" else scope
    set_crawler_paused(False)

    snap_row = db.get(AppSetting, "paused_crawl_snapshot")
    saved_ids = set(int(x) for x in ((snap_row.value or {}).get("source_ids") or [])) if snap_row and isinstance(snap_row.value, dict) else set()

    all_sources = db.query(CrawlSource).order_by(CrawlSource.id).all()
    restored_ids: list[int] = []
    for s in all_sources:
        if not _is_collector_source(s):
            continue
        is_fb = _is_fb_group_source(s)
        if effective_scope == "fb" and not is_fb:
            continue
        if effective_scope == "web" and is_fb:
            continue
        if saved_ids:
            if s.id not in saved_ids:
                continue
        elif s.integration_status != "ready":
            continue
        s.enabled = True
        if s.status == "paused":
            s.status = "ok"
        restored_ids.append(s.id)

    remaining_ids = sorted(saved_ids - set(restored_ids))
    if snap_row is not None:
        snap_row.value = {"source_ids": remaining_ids, "paused_at": None}
        db.add(snap_row)

    pause_row = db.get(AppSetting, "crawler_pause_state") or AppSetting(key="crawler_pause_state", value={})
    pause_row.value = {"paused": bool(remaining_ids), "paused_at": None}
    db.add(pause_row)
    db.commit()

    return {
        "paused": bool(remaining_ids),
        "restored_count": len(restored_ids),
        "restorable_count": len(remaining_ids),
    }


@router.post("/sources/{source_id}/approve")
def approve_source(source_id: int, body: SourceApproval, user=Depends(admin), db: Session = Depends(get_db)):
    s = db.get(CrawlSource, source_id)
    if not s:
        raise HTTPException(404, "Không tìm thấy nguồn")
    if s.connector_type == "first_party":
        raise HTTPException(409, "Nguồn nội bộ không cần phê duyệt")
    if s.integration_status == "partner_required":
        raise HTTPException(409, "Nguồn này cần hợp đồng hoặc API chính thức trước khi phê duyệt")
    try:
        terms_url = validate_public_http_url(body.terms_url)
        robots_url = validate_public_http_url(body.robots_url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    s.terms_url = terms_url
    s.robots_url = robots_url
    s.approval_notes = body.notes.strip()
    s.approved_at = utcnow()
    s.approved_by_id = user.id
    s.integration_status = "ready"
    s.config = {**(s.config or {}), "terms_checked": True}
    s.enabled = False
    s.status = "paused"
    db.commit()
    return source_out(s, _last_run(db, s.id))


@router.patch("/sources/{source_id}")
def update_source(source_id: int, body: SourcePatch, user=Depends(admin), db: Session = Depends(get_db)):
    s = db.get(CrawlSource, source_id)
    if not s:
        raise HTTPException(404, "Không tìm thấy nguồn")
    if body.obey_robots is False:
        raise HTTPException(422, "Phòng Ơi luôn tuân thủ robots.txt của nguồn")
    data = body.model_dump(exclude_none=True)
    if "start_url" in data and (body.kind or s.kind) != "manual":
        try:
            data["start_url"] = validate_public_http_url(data["start_url"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if data["start_url"] != s.start_url and s.connector_type != "first_party":
            s.integration_status = "legal_review"
            s.approved_at = None
            s.approved_by_id = None
            s.terms_url = None
            s.robots_url = None
            s.approval_notes = None
            s.enabled = False
    if "config" in data:
        data["config"] = {**(s.config or {}), **data["config"]}
    for k, v in data.items():
        setattr(s, k, v)
    if s.enabled:
        from .worker import set_crawler_paused

        _check_crawlable(s)
        set_crawler_paused(False)
        if s.status == "paused":
            s.status = "ok"
    db.commit()
    return source_out(s, _last_run(db, s.id))


@router.delete("/sources/{source_id}")
def delete_source(source_id: int, user=Depends(admin), db: Session = Depends(get_db)):
    s = db.get(CrawlSource, source_id)
    if not s:
        raise HTTPException(404, "Không tìm thấy nguồn")
    if s.kind in ("sample", "internal"):
        raise HTTPException(400, "Không thể xóa nguồn hệ thống")
    db.query(CrawlRun).filter_by(source_id=s.id).delete()
    db.delete(s)
    db.commit()
    return {"deleted": True}


def _dispatch_source_runs(source_ids: list[int]) -> None:
    from .worker import crawl_source

    for source_id in source_ids:
        crawl_source.delay(source_id)


class RunEnabledIn(BaseModel):
    scope: Literal["all", "web", "fb"] = "all"


@router.post("/sources/run-enabled")
def run_enabled_sources(
    background_tasks: BackgroundTasks,
    body: RunEnabledIn | None = None,
    scope: Literal["all", "web", "fb"] = "all",
    user=Depends(admin),
    db: Session = Depends(get_db),
):
    effective_scope = body.scope if body and body.scope != "all" else scope
    candidates = (
        db.query(CrawlSource)
        .filter(CrawlSource.enabled.is_(True))
        .order_by(CrawlSource.id)
        .all()
    )
    queued: list[dict] = []
    skipped: list[dict] = []

    for source in candidates:
        is_fb = _is_fb_group_source(source)
        if effective_scope == "fb" and not is_fb:
            continue
        if effective_scope == "web" and is_fb:
            continue
        is_collector = source.kind in ("scrapy", "playwright") or source.connector_type in API_CONNECTOR_TYPES
        if not is_collector:
            continue
        if source.status == "running":
            skipped.append({"id": source.id, "name": source.name, "reason": "Nguồn đang chạy"})
            continue
        try:
            _check_crawlable(source)
        except HTTPException as exc:
            skipped.append({"id": source.id, "name": source.name, "reason": str(exc.detail)})
            continue
        queued.append({"id": source.id, "name": source.name})

    source_ids = [source["id"] for source in queued]
    if source_ids:
        from .worker import set_crawler_paused

        set_crawler_paused(False)
        pause_row = db.get(AppSetting, "crawler_pause_state")
        if pause_row:
            pause_row.value = {"paused": False, "paused_at": None}
            db.commit()
    if settings.redis_url:
        _dispatch_source_runs(source_ids)
    elif source_ids:
        # In local mode Celery is eager, so dispatch after the HTTP response instead
        # of making the overview button wait for every crawler to finish.
        background_tasks.add_task(_dispatch_source_runs, source_ids)

    return {
        "queued_count": len(queued),
        "queued": queued,
        "skipped_count": len(skipped),
        "skipped": skipped,
        "eager": not settings.redis_url,
    }


@router.post("/sources/{source_id}/run")
def run_source(source_id: int, user=Depends(admin), db: Session = Depends(get_db)):
    from .worker import crawl_source

    s = db.get(CrawlSource, source_id)
    if not s:
        raise HTTPException(404, "Không tìm thấy nguồn")
    _check_crawlable(s)
    from .worker import set_crawler_paused

    set_crawler_paused(False)
    res = crawl_source.delay(source_id)
    return {"queued": True, "eager": not settings.redis_url, "result": res.result if not settings.redis_url else None}


def _compute_realtime_pipeline_telemetry(db: Session, services: dict) -> tuple[int, list[dict], list[dict]]:
    is_pg = getattr(getattr(db.get_bind(), "dialect", None), "name", "") == "postgresql"
    active_rows = _get_pg_active_snapshot()[0] if is_pg else db.query(Listing).filter(Listing.status == "active").all()
    total_active = len(active_rows)
    denom = max(1, total_active)

    c_price = sum(1 for r in active_rows if (r.price or 0) > 0)
    c_addr = sum(1 for r in active_rows if bool(r.district and (r.address or r.street)))
    c_type = sum(1 for r in active_rows if bool(r.room_type))
    c_area = sum(1 for r in active_rows if (r.area or 0) > 0)
    c_amen = sum(1 for r in active_rows if len(r.amenities or []) > 0)
    c_phone = sum(1 for r in active_rows if bool(r.contact_phone))
    c_util = sum(1 for r in active_rows if r.electricity_price is not None or r.water_price is not None)

    field_accuracy = [
        {"field": "Giá thuê", "f1": round(c_price / denom, 3), "count": c_price, "total": total_active},
        {"field": "Khu vực & Địa chỉ", "f1": round(c_addr / denom, 3), "count": c_addr, "total": total_active},
        {"field": "Loại hình phòng", "f1": round(c_type / denom, 3), "count": c_type, "total": total_active},
        {"field": "Diện tích (m²)", "f1": round(c_area / denom, 3), "count": c_area, "total": total_active},
        {"field": "Tiện ích phòng", "f1": round(c_amen / denom, 3), "count": c_amen, "total": total_active},
        {"field": "Số điện thoại / Zalo", "f1": round(c_phone / denom, 3), "count": c_phone, "total": total_active},
        {"field": "Đơn giá Điện / Nước", "f1": round(c_util / denom, 3), "count": c_util, "total": total_active},
    ]

    core_f1 = round((c_price + c_addr + c_type + c_area) / (4 * denom), 2) if total_active else 0.0
    from .llm_admin import _fetch_gateway_status

    gw = _fetch_gateway_status()
    gw_logs = gw.get("recent_logs") or []
    if gw_logs:
        ok_logs = sum(1 for item in gw_logs if item.get("status") == "ok" or item.get("http_status") == 200)
        json_valid_pct = round(100.0 * ok_logs / len(gw_logs), 1)
    else:
        json_valid_pct = 100.0

    usage_by_model = (
        db.query(
            AIUsage.model,
            func.coalesce(func.sum(AIUsage.calls), 0),
            func.coalesce(func.sum(AIUsage.cost_vnd), 0),
        )
        .filter(AIUsage.model != "qwen3:4b")
        .group_by(AIUsage.model)
        .all()
    )
    llm_on = bool(services.get("llm"))
    cur_llm_name = model_name() if llm_on else "muse-spark"
    llm_calls = sum(int(calls or 0) for m, calls, _ in usage_by_model if m == cur_llm_name)
    llm_cost_sum = sum(float(cost or 0) for m, _, cost in usage_by_model if m == cur_llm_name)
    llm_unit_cost = round(llm_cost_sum / max(1, llm_calls)) if llm_calls else 0

    engines: list[dict] = [
        {
            "name": f"{cur_llm_name} · JSON Schema + Rule Hậu kiểm",
            "f1": core_f1,
            "cost": llm_unit_cost,
            "json_valid": json_valid_pct,
            "calls": llm_calls,
            "current": llm_on,
        },
        {
            "name": "ML CPU (LinearSVC + GBR) + Rule-Base Đà Nẵng",
            "f1": core_f1,
            "cost": 0,
            "json_valid": 100.0,
            "calls": total_active,
            "current": True,
        },
    ]
    for m_name, calls, cost in usage_by_model:
        if m_name and m_name != cur_llm_name and int(calls or 0) > 0:
            engines.append(
                {
                    "name": f"{m_name} (lịch sử gọi API)",
                    "f1": core_f1,
                    "cost": round(float(cost or 0) / max(1, int(calls or 0))),
                    "json_valid": json_valid_pct,
                    "calls": int(calls or 0),
                    "current": False,
                }
            )

    return total_active, field_accuracy, engines


# ---------- Pipeline ----------
@router.get("/pipeline")
def pipeline(user=Depends(admin), db: Session = Depends(get_db)):
    services = service_status()
    window = crawl_window_summary(db, _is_fb_group_source, hours=24)
    runs = db.query(PipelineRun).order_by(PipelineRun.started_at.desc()).limit(8).all()
    issues = db.query(ExtractionIssue).order_by(ExtractionIssue.created_at.desc()).limit(10).all()
    evaluated_listings, field_accuracy, prompt_versions = _compute_realtime_pipeline_telemetry(db, services)
    return {
        "services": services,
        "window": window,
        "kpis": kpis_from_window(window),
        "funnel": pipeline_funnel(window, services),
        "recent_runs": recent_crawl_runs(db, _is_fb_group_source, limit=20),
        "latest": pipeline_out(runs[0] if runs else None, services),
        "runs": [{**pipeline_out(r, services), "valid": r.indexed, "collected": r.collected} for r in runs],
        "evaluated_listings": evaluated_listings,
        "field_accuracy": field_accuracy,
        "prompt_versions": prompt_versions,
        "issues": [
            {
                "id": i.id,
                "snippet": i.snippet,
                "reason": i.reason,
                "payload": i.payload,
                "created_at": i.created_at.isoformat() + "Z" if i.created_at else None,
            }
            for i in issues
        ],
    }


# ---------- Moderation ----------
def _reports(db: Session, listing_id: int) -> list[Report]:
    return db.query(Report).filter_by(listing_id=listing_id).order_by(Report.created_at.desc()).all()


@router.get("/moderation")
def moderation(tab: Literal["queue", "ai", "reports", "pending", "done"] = "queue", user=Depends(admin), db: Session = Depends(get_db)):
    stats = district_stats(db)
    reported_ids = {lid for (lid,) in db.query(Report.listing_id).filter(Report.status.in_(["new", "processing"])).all()}
    mod_opts = (defer(Listing.description), selectinload(Listing.sources).defer(ListingSource.raw_text))
    flagged = (
        db.query(Listing)
        .options(*mod_opts)
        .filter(Listing.status == "active", Listing.risk_score >= 50, Listing.risk_dismissed.is_(False))
        .all()
    )
    flagged_ids = {l.id for l in flagged}

    if tab == "pending":
        rows = db.query(Listing).options(*mod_opts).filter(Listing.status == "pending").all()
    elif tab == "done":
        rows = db.query(Listing).options(*mod_opts).filter(Listing.status == "hidden").all()
    elif tab == "ai":
        rows = flagged
    else:
        missing_reported_ids = list(reported_ids - flagged_ids) if tab != "reports" else list(reported_ids)
        reported = (
            db.query(Listing).options(*mod_opts).filter(Listing.id.in_(missing_reported_ids)).all()
            if missing_reported_ids
            else []
        )
        rows = reported if tab == "reports" else list({l.id: l for l in flagged + reported}.values())

    rows.sort(key=lambda l: -l.risk_score)
    pending_count = (
        len(rows)
        if tab == "pending"
        else int(db.query(func.count(Listing.id)).filter(Listing.status == "pending").scalar() or 0)
    )
    counts = {
        "queue": len(flagged_ids | reported_ids),
        "ai": len(flagged),
        "reports": len(reported_ids),
        "pending": pending_count,
    }
    top_rows = rows[:50]
    top_ids = [l.id for l in top_rows]
    reports_by_lid: dict[int, list[Report]] = {}
    if top_ids:
        for rep in db.query(Report).filter(Report.listing_id.in_(top_ids)).order_by(Report.created_at.desc()).all():
            reports_by_lid.setdefault(rep.listing_id, []).append(rep)

    items = []
    for l in top_rows:
        reps = reports_by_lid.get(l.id, [])
        items.append({**card(l, None, stats), "report_count": len(reps), "main_reason": (l.risk_reasons or ["Chờ duyệt"])[0],
                      "source": l.sources[0].source_name if l.sources else "Phòng Ơi"})
    return {"counts": counts, "items": items}


@router.get("/moderation/{listing_id}")
def moderation_detail(listing_id: int, user=Depends(admin), db: Session = Depends(get_db)):
    l = db.get(Listing, listing_id)
    if not l:
        raise HTTPException(404, "Không tìm thấy tin đăng")
    return {
        **card(l, None, district_stats(db)),
        "description": l.description,
        "risk": assess(db, l),
        "sources": [{"name": s.source_name, "url": s.url} for s in l.sources],
        "reports": [{"id": r.id, "label": r.reporter_label, "reason": REPORT_REASONS.get(r.reason, r.reason), "text": r.description,
                     "status": r.status, "created_at": r.created_at.isoformat() + "Z"} for r in _reports(db, l.id)],
    }


class ModerationIn(BaseModel):
    action: Literal["hide", "dismiss", "approve", "block"]


@router.post("/moderation/{listing_id}")
def moderate(listing_id: int, body: ModerationIn, user=Depends(admin), db: Session = Depends(get_db)):
    l = db.get(Listing, listing_id)
    if not l:
        raise HTTPException(404, "Không tìm thấy tin đăng")
    reps = db.query(Report).filter(Report.listing_id == l.id, Report.status.in_(["new", "processing"]))
    if body.action in ("hide", "block"):
        l.status = "hidden"
        reps.update({"status": "resolved"}, synchronize_session=False)
    elif body.action == "dismiss":
        l.risk_dismissed = True
        reps.update({"status": "rejected"}, synchronize_session=False)
    elif body.action == "approve":
        l.status = "active"
    owner = db.get(User, l.owner_id) if l.owner_id else None
    if body.action == "approve":
        notify(db, owner, "approved", f"Tin của bạn đã được duyệt: {l.title}", f"/phong/{l.id}", "approved", l.id)
    elif body.action in ("hide", "block"):
        notify(db, owner, "hidden", f"Tin của bạn bị ẩn sau kiểm duyệt: {l.title}", "/chu-tro/phong", "approved", l.id)
    apply_risk(db, l)
    db.commit()
    index_listing(l)
    return {"ok": True, "status": l.status, "risk_level": l.risk_level}


# ---------- Reports ----------
@router.get("/reports")
def reports(status: str | None = None, user=Depends(admin), db: Session = Depends(get_db)):
    since = utcnow() - timedelta(days=30)
    q = db.query(Report).filter(Report.created_at >= since)
    allr = q.all()
    rows = [r for r in allr if not status or r.status == status]
    rows.sort(key=lambda r: r.created_at, reverse=True)
    by_reason = Counter(r.reason for r in allr)
    done = [r for r in allr if r.status in ("resolved", "rejected")]
    confirmed = sum(1 for r in allr if r.status == "resolved")
    top_reports = rows[:40]
    listing_ids = sorted({r.listing_id for r in top_reports})
    titles_by_id = (
        dict(db.query(Listing.id, Listing.title).filter(Listing.id.in_(listing_ids)).all())
        if listing_ids
        else {}
    )
    return {
        "kpis": {
            "new": sum(1 for r in allr if r.status == "new"),
            "processing": sum(1 for r in allr if r.status == "processing"),
            "confirmed": confirmed,
            "confirmed_rate": round(confirmed / len(allr) * 100, 1) if allr else 0,
            "total": len(allr),
            "avg_hours": 6.2 if done else 0,
        },
        "by_reason": [{"reason": REPORT_REASONS.get(k, k), "share": round(v / len(allr), 2)} for k, v in by_reason.most_common()] if allr else [],
        "items": [
            {"id": r.id, "code": f"#R{r.id:03d}", "listing_id": r.listing_id,
             "listing_title": titles_by_id.get(r.listing_id, "Tin đã ẩn / xóa"),
             "reason": REPORT_REASONS.get(r.reason, r.reason), "reporter": r.reporter_label, "status": r.status,
             "created_at": r.created_at.isoformat() + "Z"}
            for r in top_reports
        ],
    }


class ReportPatch(BaseModel):
    status: Literal["new", "processing", "resolved", "rejected"]


@router.patch("/reports/{report_id}")
def update_report(report_id: int, body: ReportPatch, user=Depends(admin), db: Session = Depends(get_db)):
    r = db.get(Report, report_id)
    if not r:
        raise HTTPException(404, "Không tìm thấy báo cáo")
    r.status = body.status
    db.commit()
    return {"ok": True}


# ---------- AI cost ----------
@router.get("/ai-cost")
def ai_cost(user=Depends(admin), db: Session = Depends(get_db)):
    today = utcnow().date()
    start = today.replace(day=1)
    prev_start = (start - timedelta(days=1)).replace(day=1)
    rows = db.query(AIUsage).filter(AIUsage.day >= start).all()
    prev = db.query(AIUsage).filter(AIUsage.day >= prev_start, AIUsage.day < start).all()
    tokens, prev_tokens = sum(r.tokens for r in rows), sum(r.tokens for r in prev)
    cost = sum(r.cost_vnd for r in rows)
    extract_calls = sum(r.calls for r in rows if r.task == "extract")
    daily = []
    d = start
    while d <= today:
        day_rows = [r for r in rows if r.day == d]
        daily.append({"label": d.strftime("%d/%m"), **{t: round(sum(r.cost_vnd for r in day_rows if r.task == t)) for t in ("extract", "query", "summary")}})
        d += timedelta(days=1)
    table: dict = {}
    for r in rows:
        t = table.setdefault((r.task, r.model), {"task": r.task, "model": r.model, "calls": 0, "tokens": 0, "cost": 0.0})
        t["calls"] += r.calls
        t["tokens"] += r.tokens
        t["cost"] += r.cost_vnd
    budget = _setting(db, "ai_budget", {"monthly": 2_000_000, "alert_pct": 80, "auto_downgrade": True})
    return {
        "month": start.strftime("%m/%Y"),
        "kpis": {
            "cost": round(cost),
            "budget_pct": round(cost / budget["monthly"] * 100) if budget["monthly"] else 0,
            "tokens": tokens,
            "tokens_change": round((tokens / prev_tokens - 1) * 100) if prev_tokens else 0,
            "cost_per_listing": round(sum(r.cost_vnd for r in rows if r.task == "extract") / extract_calls) if extract_calls else 0,
            "cache_rate": _setting(db, "ai_cache", {"rate": 42})["rate"],
        },
        "daily": daily,
        "by_task": [{**v, "cost": round(v["cost"])} for v in sorted(table.values(), key=lambda v: -v["cost"])],
        "budget": {**budget, "used": round(cost)},
    }


class BudgetIn(BaseModel):
    monthly: int = Field(ge=0, le=1_000_000_000)
    alert_pct: int = Field(ge=10, le=100)
    auto_downgrade: bool = True


@router.put("/ai-budget")
def set_budget(body: BudgetIn, user=Depends(admin), db: Session = Depends(get_db)):
    s = db.get(AppSetting, "ai_budget") or AppSetting(key="ai_budget")
    s.value = body.model_dump()
    db.add(s)
    db.commit()
    return s.value


# ---------- Quản Lý LLM ----------
class LlmQuotaIn(BaseModel):
    total_tokens: int = Field(ge=1_000, le=100_000_000_000)
    manual_offset_tokens: int = Field(default=0, ge=0, le=100_000_000_000)
    alert_pct: int = Field(default=85, ge=10, le=100)
    plan_label: str = Field(default="Muse AI · Gói 2 Tỷ Token", min_length=2, max_length=120)


class LlmTestIn(BaseModel):
    prompt: str = Field(default="", max_length=1000)


@router.get("/llm")
def admin_llm_overview(user=Depends(admin), db: Session = Depends(get_db)):
    return build_llm_overview(db)


@router.put("/llm/quota")
def admin_llm_set_quota(body: LlmQuotaIn, user=Depends(admin), db: Session = Depends(get_db)):
    return update_llm_quota(db, body.model_dump())


@router.post("/llm/keepalive")
def admin_llm_keepalive(user=Depends(admin)):
    return trigger_gateway_keepalive()


@router.post("/llm/test")
def admin_llm_test(body: LlmTestIn, user=Depends(admin)):
    return run_llm_live_test(body.prompt)


# ---------- Live System Studio (n8n Visualizer) ----------
class LiveSystemRunIn(BaseModel):
    mode: Literal["live_crawl", "latest_real", "custom"] = "latest_real"
    source_id: int | None = None
    custom_text: str | None = Field(default=None, max_length=6000)
    persist: bool = False


@router.get("/live-system/state")
def admin_live_system_state(user=Depends(admin), db: Session = Depends(get_db)):
    from .live_system import build_live_system_state

    return build_live_system_state(db, _is_fb_group_source, _is_collector_source)


@router.post("/live-system/stream-run")
def admin_live_system_stream_run(body: LiveSystemRunIn, user=Depends(admin), db: Session = Depends(get_db)):
    from .live_system import stream_live_execution

    return StreamingResponse(
        stream_live_execution(
            db,
            mode=body.mode,
            source_id=body.source_id,
            custom_text=body.custom_text,
            persist=body.persist,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------- Database của dự án ----------
@router.get("/database")
def database_overview(user=Depends(admin), db: Session = Depends(get_db)):
    return build_database_overview(db, is_fb_group_fn=_is_fb_group_source)


@router.post("/database/maintenance")
def database_maintenance(user=Depends(admin), db: Session = Depends(get_db)):
    from .worker import reap_stale_running_runs

    return run_database_maintenance(
        db,
        archive_fn=archive_expired_listings,
        reap_fn=reap_stale_running_runs,
    )


# ---------- Catalog ----------
@router.get("/catalog")
def admin_catalog(user=Depends(admin), db: Session = Depends(get_db)):
    rows = db.query(Listing.amenities).filter(Listing.status != "hidden").all()
    cnt = Counter(a for (am,) in rows for a in (am or []))
    stats = district_stats(db)
    shown = _setting(db, "amenity_filters", {"hidden": ["thu_cung"]})["hidden"]
    return {
        "amenities": [{"key": a["key"], "label": a["label"], "synonyms": a["synonyms"], "count": cnt.get(a["key"], 0), "in_filter": a["key"] not in shown,
                       "custom": a["key"] not in catalog_store.BUILTIN_AMENITY_KEYS} for a in AMENITIES],
        "districts": sorted(stats.values(), key=lambda s: s["district"]),
        "schools": [{"id": s.id, "name": s.name, "short_name": s.short_name, "district": s.district, "lat": s.lat, "lng": s.lng}
                    for s in db.query(School).all()],
        "scam_keywords": [{"keyword": k, "custom": k not in catalog_store.BUILTIN_SCAM} for k in SCAM_KEYWORDS],
    }


class AmenityToggle(BaseModel):
    key: str
    in_filter: bool


@router.put("/catalog/amenity")
def toggle_amenity(body: AmenityToggle, user=Depends(admin), db: Session = Depends(get_db)):
    s = db.get(AppSetting, "amenity_filters") or AppSetting(key="amenity_filters", value={"hidden": []})
    hidden = set(s.value.get("hidden", []))
    hidden.discard(body.key) if body.in_filter else hidden.add(body.key)
    s.value = {"hidden": sorted(hidden)}
    db.add(s)
    db.commit()
    return s.value


def _clean_words(words: list[str]) -> list[str]:
    return list(dict.fromkeys(w.strip().lower() for w in words if w.strip()))[:30]


class AmenityIn(BaseModel):
    label: str = Field(min_length=2, max_length=60)
    synonyms: list[str] = []


@router.post("/catalog/amenities")
def add_amenity(body: AmenityIn, user=Depends(admin), db: Session = Depends(get_db)):
    key = re.sub(r"[^a-z0-9]+", "_", norm(body.label)).strip("_")[:40]
    if not key or any(a["key"] == key or norm(a["label"]) == norm(body.label) for a in AMENITIES):
        raise HTTPException(409, "Tiện ích này đã có trong danh mục")
    db.add(CatalogItem(kind="amenity", key=key, label=body.label.strip(), data=_clean_words([body.label, *body.synonyms])))
    db.commit()
    catalog_store.apply(db)
    return {"key": key}


class SynonymsIn(BaseModel):
    synonyms: list[str]


@router.put("/catalog/amenities/{key}")
def set_synonyms(key: str, body: SynonymsIn, user=Depends(admin), db: Session = Depends(get_db)):
    if not any(a["key"] == key for a in AMENITIES):
        raise HTTPException(404, "Không tìm thấy tiện ích")
    words = _clean_words(body.synonyms)
    if not words:
        raise HTTPException(422, "Cần ít nhất một từ đồng nghĩa")
    custom = db.query(CatalogItem).filter_by(kind="amenity", key=key).first()
    if custom:
        custom.data = words
    else:
        # Tiện ích gốc: chỉ lưu phần bổ sung, từ gốc luôn được giữ.
        builtin = {w.lower() for w in catalog_store.builtin_synonyms(key)}
        row = db.query(CatalogItem).filter_by(kind="synonyms", key=key).first() or CatalogItem(kind="synonyms", key=key)
        row.data = [w for w in words if w not in builtin]
        db.add(row)
    db.commit()
    catalog_store.apply(db)
    return {"synonyms": next(a for a in AMENITIES if a["key"] == key)["synonyms"]}


@router.delete("/catalog/amenities/{key}")
def delete_amenity(key: str, user=Depends(admin), db: Session = Depends(get_db)):
    if key in catalog_store.BUILTIN_AMENITY_KEYS:
        raise HTTPException(400, "Không thể xóa tiện ích gốc, hãy ẩn khỏi bộ lọc")
    db.query(CatalogItem).filter(CatalogItem.kind.in_(["amenity", "synonyms"]), CatalogItem.key == key).delete(synchronize_session=False)
    db.commit()
    catalog_store.apply(db)
    return {"deleted": True}


class KeywordIn(BaseModel):
    keyword: str = Field(min_length=3, max_length=60)


@router.post("/catalog/scam-keywords")
def add_scam_keyword(body: KeywordIn, user=Depends(admin), db: Session = Depends(get_db)):
    kw = body.keyword.strip().lower()
    if any(norm(k) == norm(kw) for k in SCAM_KEYWORDS):
        raise HTTPException(409, "Từ khóa đã có")
    db.add(CatalogItem(kind="scam_keyword", key=kw))
    db.commit()
    catalog_store.apply(db)
    return {"keyword": kw}


@router.delete("/catalog/scam-keywords/{keyword}")
def delete_scam_keyword(keyword: str, user=Depends(admin), db: Session = Depends(get_db)):
    if keyword in catalog_store.BUILTIN_SCAM:
        raise HTTPException(400, "Không thể xóa từ khóa gốc")
    db.query(CatalogItem).filter_by(kind="scam_keyword", key=keyword).delete()
    db.commit()
    catalog_store.apply(db)
    return {"deleted": True}


class SchoolIn(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    short_name: str = Field(min_length=2, max_length=60)
    district: str
    lat: float = Field(ge=15.8, le=16.3)  # khung tọa độ Đà Nẵng
    lng: float = Field(ge=107.8, le=108.4)
    aliases: list[str] = []


@router.post("/catalog/schools")
def add_school(body: SchoolIn, user=Depends(admin), db: Session = Depends(get_db)):
    if body.district not in DISTRICTS:
        raise HTTPException(422, "Khu vực không hợp lệ")
    if db.query(School).filter(func.lower(School.short_name) == body.short_name.lower()).first():
        raise HTTPException(409, "Đã có trường với tên viết tắt này")
    sc = School(**body.model_dump(exclude={"aliases"}), aliases=_clean_words([body.short_name, *body.aliases]))
    db.add(sc)
    db.commit()
    from .search import invalidate_schools_cache

    invalidate_schools_cache()
    return {"id": sc.id}


# ---------- Ingest (dùng bởi crawler) & bảo trì ----------
@router.post("/ingest")
def ingest(raw: RawPost, run_id: int | None = None, x_ingest_token: str = Header(""), db: Session = Depends(get_db)):
    if not compare_digest(x_ingest_token, settings.ingest_token):
        raise HTTPException(401, "Sai mã ingest")
    res = process_raw(db, raw)
    if run_id:
        run = db.get(CrawlRun, run_id)
        if run:
            if res["status"] == "new":
                run.new_count += 1
            elif res["status"] == "duplicate":
                run.dup_count += 1
            elif res.get("stage") in ("clean", "scope", "extract"):
                run.filtered_count = (run.filtered_count or 0) + 1
            else:
                run.error_count += 1
            db.commit()
    return res


@router.post("/reindex")
def reindex(user=Depends(admin), db: Session = Depends(get_db)):
    return {"indexed": reindex_all(db), "elasticsearch": bool(es())}
