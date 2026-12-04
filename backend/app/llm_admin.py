"""Quản trị & giám sát hạn mức Token LLM (Muse AI / Cloud LLM + ML CPU)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from . import llm
from .config import settings
from .db import utcnow
from .models import AIUsage, AppSetting

DEFAULT_LLM_QUOTA = {
    "total_tokens": 2_000_000_000,
    "manual_offset_tokens": 0,
    "alert_pct": 85,
    "plan_label": "Muse AI · Gói 2 Tỷ Token",
}

TASK_LABELS = {
    "extract": "Trích xuất thông tin tin đăng",
    "query": "Phân tích câu tìm kiếm tự nhiên",
    "parse": "Phân tích câu tìm kiếm tự nhiên",
    "summary": "Tóm tắt ưu nhược điểm AI",
    "risk": "Đánh giá rủi ro & tin ảo",
    "admin_test": "Kiểm thử trực tiếp từ Quản trị",
}


def _mask_email(raw: str) -> str:
    s = (raw or "").strip()
    if "@" not in s:
        return s[:3] + "***" if len(s) > 3 else "***"
    local, domain = s.split("@", 1)
    prefix = local[:3] if len(local) >= 3 else local[:1]
    return f"{prefix}***@{domain}"


def _safe_base_url(url: str) -> str:
    if not url:
        return ""
    try:
        sp = urlsplit(url)
        host = sp.hostname or ""
        netloc = f"{host}:{sp.port}" if sp.port else host
        return urlunsplit((sp.scheme, netloc, sp.path, "", ""))
    except Exception:
        return ""


def _provider_label() -> str:
    if settings.llm_provider == "ollama":
        return "Ollama Local"
    if settings.llm_provider == "gemini":
        return "Google Gemini API"
    if settings.llm_provider == "openai":
        base = (settings.openai_base_url or "").lower()
        model = (settings.openai_model or "").lower()
        if "8090" in base or "muse" in base or "muse" in model:
            return "Muse AI Gateway (Noise WebSocket)"
        if "groq" in base:
            return "Groq Cloud API"
        if "openrouter" in base:
            return "OpenRouter API"
        if "meta.ai" in base:
            return "Meta Model API"
        return "OpenAI-Compatible Cloud API"
    return "Chế độ ngoại tuyến (ML CPU)"


def _keys_stats() -> tuple[int, int]:
    now = time.time()
    if settings.llm_provider == "gemini":
        rot = llm._get_rotator("gemini", settings.gemini_api_key)
    elif settings.llm_provider == "openai":
        rot = llm._get_rotator("openai", settings.openai_api_key)
    else:
        return (1 if llm.llm_available() else 0, 1 if llm.llm_available() else 0)
    avail = sum(1 for k in rot.keys if rot.cooldown_until.get(k, 0.0) <= now)
    return (len(rot.keys), avail)


def _fetch_gateway_status() -> dict[str, Any]:
    default = {
        "reachable": False,
        "engine_backend": None,
        "accounts_total": 0,
        "accounts_online": 0,
        "accounts": [],
        "stats_24h": {"total_calls": 0, "ok_calls": 0, "fail_calls": 0, "success_rate": 100.0, "avg_latency_ms": 0},
        "recent_calls": [],
    }
    if settings.llm_provider != "openai" or not settings.openai_base_url or not settings.openai_api_key:
        return default
    first_key = (settings.openai_api_key.split(",")[0] or "").strip()
    if not first_key:
        return default
    url = f"{settings.openai_base_url.rstrip('/')}/pool-status"
    try:
        r = httpx.get(url, headers={"Authorization": f"Bearer {first_key}"}, timeout=2.5)
        if r.status_code != 200:
            return default
        data = r.json()
        if not isinstance(data, dict) or not data.get("ok"):
            return default
        accounts = [
            {
                "id": str(a.get("id") or ""),
                "label": _mask_email(str(a.get("label") or a.get("email") or "")),
                "ok": bool(a.get("ok")),
                "assigned": bool(a.get("assigned")),
                "enabled": bool(a.get("enabled")),
                "has_proxy": bool(a.get("has_proxy")),
                "use_count": int(a.get("use_count") or 0),
                "expires_at": a.get("expires_at"),
            }
            for a in (data.get("accounts") or [])
        ]
        return {
            "reachable": True,
            "engine_backend": data.get("engine_backend") or "protocol",
            "accounts_total": len(accounts),
            "accounts_online": sum(1 for a in accounts if a["enabled"] and a["ok"] and a["assigned"]),
            "accounts": accounts,
            "stats_24h": data.get("stats_24h") or default["stats_24h"],
            "recent_calls": data.get("recent_calls") or [],
        }
    except Exception:
        return default


def _load_quota_setting(db: Session) -> dict[str, Any]:
    row = db.get(AppSetting, "llm_quota")
    val = dict(DEFAULT_LLM_QUOTA)
    if row and isinstance(row.value, dict):
        val.update(row.value)
    val["total_tokens"] = max(1, int(val.get("total_tokens") or DEFAULT_LLM_QUOTA["total_tokens"]))
    val["manual_offset_tokens"] = max(0, int(val.get("manual_offset_tokens") or 0))
    val["alert_pct"] = max(10, min(100, int(val.get("alert_pct") or 85)))
    val["plan_label"] = str(val.get("plan_label") or DEFAULT_LLM_QUOTA["plan_label"])[:120]
    return val


def compute_quota_summary(db: Session, qcfg: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    cfg = qcfg or _load_quota_setting(db)
    active_mod = llm.model_name()
    today = utcnow().date()
    start_30d = today - timedelta(days=29)
    start_14d = today - timedelta(days=13)

    grouped = (
        db.query(
            AIUsage.task,
            AIUsage.model,
            func.coalesce(func.sum(AIUsage.calls), 0),
            func.coalesce(func.sum(AIUsage.tokens), 0),
        )
        .filter(AIUsage.model == active_mod)
        .group_by(AIUsage.task, AIUsage.model)
        .all()
    )

    system_tokens = sum(int(tok or 0) for _, _, _, tok in grouped)
    system_calls = sum(int(c or 0) for _, _, c, _ in grouped)

    recent_rows = db.query(AIUsage).filter(AIUsage.day >= start_30d, AIUsage.model == active_mod).all()
    tokens_30d = sum(int(r.tokens or 0) for r in recent_rows)
    calls_30d = sum(int(r.calls or 0) for r in recent_rows)
    tokens_today = sum(int(r.tokens or 0) for r in recent_rows if r.day == today)
    calls_today = sum(int(r.calls or 0) for r in recent_rows if r.day == today)

    total_tokens = cfg["total_tokens"]
    manual_offset = cfg["manual_offset_tokens"]
    used_tokens = min(total_tokens, system_tokens + manual_offset)
    remaining_tokens = max(0, total_tokens - used_tokens)
    used_pct = round(used_tokens / total_tokens * 100, 4) if total_tokens else 0.0
    remaining_pct = round(max(0.0, 100.0 - used_pct), 4)

    avg_tokens_per_call = round(system_tokens / system_calls) if system_calls > 0 else 320
    estimated_calls_left = remaining_tokens // max(1, avg_tokens_per_call)

    by_task: list[dict[str, Any]] = []
    for task, mod, calls, tok in sorted(grouped, key=lambda x: -int(x[3] or 0)):
        tok_i = int(tok or 0)
        by_task.append(
            {
                "task": task,
                "label": TASK_LABELS.get(task, task),
                "model": mod,
                "calls": int(calls or 0),
                "tokens": tok_i,
                "share_pct": round(tok_i / system_tokens * 100, 1) if system_tokens > 0 else 0.0,
            }
        )

    daily: list[dict[str, Any]] = []
    d = start_14d
    while d <= today:
        d_rows = [r for r in recent_rows if r.day == d]
        daily.append(
            {
                "date": d.isoformat(),
                "label": d.strftime("%d/%m"),
                "tokens": sum(int(r.tokens or 0) for r in d_rows),
                "calls": sum(int(r.calls or 0) for r in d_rows),
                "extract": sum(int(r.tokens or 0) for r in d_rows if r.task == "extract"),
                "query": sum(int(r.tokens or 0) for r in d_rows if r.task in ("query", "parse")),
                "other": sum(int(r.tokens or 0) for r in d_rows if r.task not in ("extract", "query", "parse")),
            }
        )
        d += timedelta(days=1)

    quota = {
        "total_tokens": total_tokens,
        "used_tokens": used_tokens,
        "system_tokens": system_tokens,
        "system_calls": system_calls,
        "manual_offset_tokens": manual_offset,
        "remaining_tokens": remaining_tokens,
        "used_pct": used_pct,
        "remaining_pct": remaining_pct,
        "alert_pct": cfg["alert_pct"],
        "tokens_today": tokens_today,
        "calls_today": calls_today,
        "tokens_30d": tokens_30d,
        "calls_30d": calls_30d,
        "avg_tokens_per_call": avg_tokens_per_call,
        "estimated_calls_left": estimated_calls_left,
        "plan_label": cfg["plan_label"],
    }
    return quota, by_task, daily


def build_llm_overview(db: Session) -> dict[str, Any]:
    keys_total, keys_avail = _keys_stats()
    quota, by_task, daily = compute_quota_summary(db)
    gateway = _fetch_gateway_status()
    online = llm.llm_available()
    if settings.llm_provider == "openai" and gateway["reachable"] and gateway["accounts_total"] > 0:
        online = online and gateway["accounts_online"] > 0

    return {
        "provider": {
            "online": online,
            "provider_key": settings.llm_provider,
            "provider_label": _provider_label(),
            "model": llm.model_name(),
            "active_label": llm.active_ai_label(),
            "base_url": _safe_base_url(settings.openai_base_url) if settings.llm_provider == "openai" else "",
            "fallback_label": "ML CPU (LinearSVC + RandomForest) · Bộ phân tích Đà Nẵng",
            "keys_count": keys_total,
            "keys_available": keys_avail,
        },
        "quota": quota,
        "gateway": gateway,
        "by_task": by_task,
        "daily": daily,
    }


def update_llm_quota(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    row = db.get(AppSetting, "llm_quota") or AppSetting(key="llm_quota", value={})
    merged = dict(DEFAULT_LLM_QUOTA)
    if isinstance(row.value, dict):
        merged.update(row.value)
    merged.update(payload)
    row.value = merged
    db.add(row)
    db.commit()
    quota, _, _ = compute_quota_summary(db)
    return quota


def trigger_gateway_keepalive() -> dict[str, Any]:
    if settings.llm_provider != "openai" or not settings.openai_base_url or not settings.openai_api_key:
        return {"ok": False, "refreshed_accounts": 0, "message": "Hiện không sử dụng cổng gateway mở rộng."}
    first_key = (settings.openai_api_key.split(",")[0] or "").strip()
    url = f"{settings.openai_base_url.rstrip('/')}/pool-keepalive"
    try:
        r = httpx.post(url, headers={"Authorization": f"Bearer {first_key}"}, timeout=25)
        if r.status_code == 200:
            data = r.json()
            return {
                "ok": bool(data.get("ok", True)),
                "refreshed_accounts": int(data.get("refreshed_accounts") or 0),
                "message": str(data.get("message") or "Đã kiểm tra và gia hạn phiên Muse AI thành công."),
            }
        return {"ok": False, "refreshed_accounts": 0, "message": f"Gateway phản hồi HTTP {r.status_code}"}
    except Exception as exc:
        return {"ok": False, "refreshed_accounts": 0, "message": f"Không gọi được gateway: {exc}"}


def run_llm_live_test(prompt: str) -> dict[str, Any]:
    from .contact_utils import is_phone_grounded_in_text, normalize_vn_phone
    from .extract import SCHEMA, _llm_prompt, extract_rule

    clean_prompt = (
        (prompt or "").strip()
        or "Cho thuê phòng trọ Hòa Khánh Bắc, Liên Chiểu 2tr6, 22m2, có gác lửng, máy lạnh. LH Anh Tuấn 0905.123.456 (Zalo)."
    )
    system = _llm_prompt()
    t0 = time.perf_counter()
    res = llm.chat_json(system, clean_prompt, task="admin_test", schema=SCHEMA)
    fallback_used = res is None
    if res is None:
        rule_out = extract_rule(clean_prompt)
        res = {
            "title": rule_out.title,
            "district": rule_out.district,
            "price": rule_out.price,
            "area": rule_out.area,
            "room_type": rule_out.room_type,
            "amenities": rule_out.amenities,
            "contact_phone": rule_out.contact_phone,
            "contact_name": rule_out.contact_name,
            "has_zalo": rule_out.has_zalo,
            "engine": "ml_cpu_rule",
        }
    elif isinstance(res, dict) and res.get("contact_phone"):
        clean_p, _ = normalize_vn_phone(str(res.get("contact_phone")))
        res["contact_phone"] = clean_p if (clean_p and is_phone_grounded_in_text(clean_p, clean_prompt)) else None
    latency_ms = round((time.perf_counter() - t0) * 1000)
    return {
        "ok": not fallback_used,
        "model": llm.model_name(),
        "latency_ms": latency_ms,
        "result": res,
        "fallback_used": fallback_used,
    }
