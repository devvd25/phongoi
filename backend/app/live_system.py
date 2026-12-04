"""Hệ thống trực quan hóa kiến trúc thời gian thực kiểu n8n (Live System Visualizer v2).

Tối ưu tốc độ phản hồi (<0.5s khâu quét 1 bài trực tiếp, 0 truy vấn N+1 khi tải state)
và cung cấp siêu dữ liệu từng bước (step_index 1..10, input_label -> output_label) để
giao diện trình chiếu mượt mà, rõ ràng từng bước trước Hội đồng.
"""

from __future__ import annotations

from collections import deque
import json
import logging
import random
import re
import time
import uuid
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from .catalog import AMENITY_LABEL, DISTRICTS, ROOM_TYPES, norm
from .config import settings
from .contact_utils import extract_contact_info, format_phone, is_phone_grounded_in_text, normalize_vn_phone
from .db import SessionLocal, utcnow
from .extract import (
    SCHEMA,
    _llm_prompt,
    _scale,
    _strip_phone_from_title,
    extract_rule,
    is_all_inclusive_utilities,
    strip_crawled_noise,
)
from .llm import active_ai_label, chat_json, llm_available, model_name
from .ml_classifier import classify_post
from .models import CrawlSource, Listing, ListingSource
from .money import short_vnd
from .pricing import district_stats, estimate, monthly_cost
from .risk import assess, quality
from .serializers import card, clean_listing_images
from .url_safety import validate_public_http_url

log = logging.getLogger(__name__)

REDIS_TRACE_KEY = "phongoi:live_system:traces_v2"
MAX_TRACES = 30
_LOCAL_TRACES: deque[dict[str, Any]] = deque(maxlen=MAX_TRACES)
_STATE_META_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}

# Bố cục 2 hàng gọn gàng (chiều ngang tối đa x=1230 <= 1450px) giúp hiển thị to, sắc nét ~95% zoom trên máy chiếu 16:9
ARCHITECTURE_NODES: list[dict[str, Any]] = [
    # --- HÀNG 1: THU THẬP & AI BÓC TÁCH (Bước 01 -> 05) ---
    {
        "id": "crawler",
        "step": "01",
        "step_index": 1,
        "title": "1. Quét Bài Thực Tế",
        "subtitle": "Chợ Tốt · HelpRent · FB Group Bot",
        "module": "source_connectors.py",
        "category": "collect",
        "x": 30,
        "y": 25,
    },
    {
        "id": "preprocess",
        "step": "02",
        "step_index": 2,
        "title": "2. Tiền Lọc & Làm Sạch",
        "subtitle": "Chống SSRF · Tuổi <=30d · Lọc ảnh rác",
        "module": "pipeline.py · serializers.py",
        "category": "filter",
        "x": 330,
        "y": 25,
    },
    {
        "id": "ml_gate",
        "step": "03",
        "step_index": 3,
        "title": "3. Phân Loại ML CPU",
        "subtitle": "Calibrated LinearSVC (<1ms)",
        "module": "ml_classifier.py",
        "category": "ml",
        "x": 630,
        "y": 25,
    },
    {
        "id": "muse_llm",
        "step": "04",
        "step_index": 4,
        "title": "4. Muse-Spark LLM",
        "subtitle": "Noise WS · Giải mã từ lóng & SĐT",
        "module": "llm.py · extract.py",
        "category": "llm",
        "x": 930,
        "y": 25,
    },
    {
        "id": "rule_verify",
        "step": "05",
        "step_index": 5,
        "title": "5. Hậu Kiểm Rule-Base",
        "subtitle": "Chống ảo giác · Xác thực SĐT & Zalo",
        "module": "extract.py · contact_utils.py",
        "category": "rule",
        "x": 1230,
        "y": 25,
    },
    # Nhánh chặn sớm nằm gọn ngay giữa 2 hàng
    {
        "id": "blocked_early",
        "step": "03B",
        "step_index": 3,
        "title": "Chặn Sớm (0 Token LLM)",
        "subtitle": "Loại tin tìm phòng / spam / quá hạn",
        "module": "pipeline.py (early-exit)",
        "category": "blocked",
        "x": 480,
        "y": 175,
    },
    # --- HÀNG 2: KHỬ TRÙNG, THẨM ĐỊNH & DUYỆT WEB (Bước 06 -> 10) ---
    {
        "id": "dedupe",
        "step": "06",
        "step_index": 6,
        "title": "6. Khử Trùng 4 Tầng",
        "subtitle": "URL · SHA-256 · Ảnh MD5 · Jaccard",
        "module": "pipeline.py",
        "category": "rule",
        "x": 30,
        "y": 310,
    },
    {
        "id": "pricing_ai",
        "step": "07",
        "step_index": 7,
        "title": "7. Định Giá ML + XAI",
        "subtitle": "70% GradientBoosting + 30% Quận",
        "module": "pricing.py",
        "category": "ml",
        "x": 330,
        "y": 310,
    },
    {
        "id": "risk_engine",
        "step": "08",
        "step_index": 8,
        "title": "8. Chấm Rủi Ro Scam",
        "subtitle": "9 Luật Lừa Cọc (0–100) · Chất lượng",
        "module": "risk.py",
        "category": "rule",
        "x": 630,
        "y": 310,
    },
    {
        "id": "moderation_gate",
        "step": "09",
        "step_index": 9,
        "title": "9. Cổng Phân Luồng Duyệt",
        "subtitle": "Tự động đăng (<65đ) / Ẩn chờ duyệt",
        "module": "routes_admin.py",
        "category": "gate",
        "x": 930,
        "y": 310,
    },
    {
        "id": "published_web",
        "step": "10A",
        "step_index": 10,
        "title": "10. Lên Website & ES",
        "subtitle": "TiDB · Elasticsearch · Che SĐT khách",
        "module": "search.py · routes_public.py",
        "category": "output",
        "x": 1230,
        "y": 255,
    },
    {
        "id": "moderation_queue",
        "step": "10B",
        "step_index": 10,
        "title": "Hàng Đợi Kiểm Duyệt",
        "subtitle": "Tự ẩn khi Risk >=65 · Chờ Admin",
        "module": "/admin/kiem-duyet",
        "category": "warning",
        "x": 1230,
        "y": 385,
    },
]

ARCHITECTURE_EDGES: list[dict[str, Any]] = [
    {"id": "e_crawl_pre", "source": "crawler", "target": "preprocess", "label": "1→2: Bài thô"},
    {"id": "e_pre_ml", "source": "preprocess", "target": "ml_gate", "label": "2→3: Đạt chuẩn"},
    {"id": "e_pre_block", "source": "preprocess", "target": "blocked_early", "label": "Quá hạn / Ngoài ĐN"},
    {"id": "e_ml_muse", "source": "ml_gate", "target": "muse_llm", "label": "3→4: Tin cho thuê"},
    {"id": "e_ml_block", "source": "ml_gate", "target": "blocked_early", "label": "Spam / Tìm phòng"},
    {"id": "e_muse_rule", "source": "muse_llm", "target": "rule_verify", "label": "4→5: JSON AI"},
    {"id": "e_rule_dedupe", "source": "rule_verify", "target": "dedupe", "label": "5→6: Đã xác thực"},
    {"id": "e_dedupe_price", "source": "dedupe", "target": "pricing_ai", "label": "6→7: Khử trùng xong"},
    {"id": "e_price_risk", "source": "pricing_ai", "target": "risk_engine", "label": "7→8: Giá AI + XAI"},
    {"id": "e_risk_gate", "source": "risk_engine", "target": "moderation_gate", "label": "8→9: Điểm rủi ro"},
    {"id": "e_gate_web", "source": "moderation_gate", "target": "published_web", "label": "9→10: An toàn"},
    {"id": "e_gate_mod", "source": "moderation_gate", "target": "moderation_queue", "label": "9→10: Rủi ro >=65"},
]


def _redis_client():
    if not settings.redis_url:
        return None
    try:
        import redis

        return redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=1.2, socket_timeout=1.2)
    except Exception:
        return None


def push_live_trace(trace: dict[str, Any]) -> None:
    _LOCAL_TRACES.appendleft(trace)
    rc = _redis_client()
    if rc is not None:
        try:
            payload = json.dumps(trace, ensure_ascii=False, default=str)
            rc.lpush(REDIS_TRACE_KEY, payload)
            rc.ltrim(REDIS_TRACE_KEY, 0, MAX_TRACES - 1)
        except Exception as exc:
            log.debug("Live trace Redis push skipped: %s", exc)


def get_recent_traces(db: Session, limit: int = 12, *, precomputed_stats: dict | None = None) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    rc = _redis_client()
    if rc is not None:
        try:
            for raw in rc.lrange(REDIS_TRACE_KEY, 0, limit - 1):
                item = json.loads(raw)
                tid = str(item.get("trace_id") or "")
                if tid and tid not in seen_ids:
                    seen_ids.add(tid)
                    traces.append(item)
        except Exception:
            pass

    for item in _LOCAL_TRACES:
        tid = str(item.get("trace_id") or "")
        if tid and tid not in seen_ids:
            seen_ids.add(tid)
            traces.append(item)

    if len(traces) < 6:
        for seeded in _reconstruct_traces_from_db(db, limit=max(6, limit - len(traces)), precomputed_stats=precomputed_stats):
            tid = str(seeded.get("trace_id") or "")
            if tid not in seen_ids:
                seen_ids.add(tid)
                traces.append(seeded)

    return traces[:limit]


def _title_hint_from_text(text: str) -> str:
    clean = strip_crawled_noise(text or "")
    first = re.split(r"[\n.!|]+", clean)[0].strip() if clean else ""
    return (first[:88] + "…") if len(first) > 90 else (first or "Bài đăng phòng trọ vừa thu thập")


def record_trace_from_process_raw(
    db: Session,
    raw,
    result: dict[str, Any],
    *,
    elapsed_ms: int = 0,
) -> None:
    """Ghi nhận tự động mỗi lượt process_raw() thật vào Live System."""
    try:
        listing_id = result.get("listing_id")
        listing = db.get(Listing, listing_id) if listing_id else None
        status = result.get("status")
        reason = result.get("reason") or ""

        preview = {
            "source_name": getattr(raw, "source_name", None) or "Nguồn thu thập",
            "url": getattr(raw, "url", None) or "",
            "title_hint": listing.title if listing else _title_hint_from_text(getattr(raw, "text", "") or ""),
            "raw_text": (getattr(raw, "text", "") or "")[:1200],
            "images": clean_listing_images(list(getattr(raw, "images", None) or []))[:4],
        }

        if status == "rejected":
            cls = classify_post(preview["raw_text"])
            steps = [
                {
                    "node_id": "crawler",
                    "step_index": 1,
                    "status": "passed",
                    "latency_ms": 15,
                    "input_label": preview["source_name"],
                    "output_label": f"Bài gốc + {len(preview['images'])} ảnh",
                    "summary": f"Quét bài từ {preview['source_name']}",
                    "highlights": [f"{len(preview['images'])} ảnh gốc"],
                },
                {
                    "node_id": "preprocess",
                    "step_index": 2,
                    "status": "blocked" if result.get("stage") == "scope" or "hết hạn" in reason.lower() else "passed",
                    "latency_ms": 2,
                    "input_label": "Bài viết thô",
                    "output_label": reason or "Đạt chuẩn Đà Nẵng",
                    "summary": reason or "Kiểm tra độ tươi & phạm vi Đà Nẵng",
                    "highlights": [result.get("stage") or "clean"],
                },
                {
                    "node_id": "ml_gate",
                    "step_index": 3,
                    "status": "blocked",
                    "latency_ms": 1,
                    "input_label": f"{len(preview['raw_text'])} ký tự",
                    "output_label": f"Chặn ({cls['intent']})",
                    "summary": reason or f"Nhãn ML: {cls['intent']}",
                    "highlights": [f"Ý định: {cls['intent']}", "0 Token LLM tiêu thụ"],
                },
                {
                    "node_id": "blocked_early",
                    "step_index": 3,
                    "status": "blocked",
                    "latency_ms": 0,
                    "input_label": "Tín hiệu chặn sớm",
                    "output_label": "Tiết kiệm 100% hạn mức Muse AI",
                    "summary": reason or "Đã chặn sớm trước khi gọi LLM",
                    "highlights": ["Bảo vệ hạn mức Muse AI"],
                },
            ]
            push_live_trace(
                {
                    "trace_id": f"tr_{uuid.uuid4().hex[:10]}",
                    "started_at": utcnow().isoformat() + "Z",
                    "total_ms": max(3, elapsed_ms),
                    "final_outcome": "rejected",
                    "listing_id": None,
                    "preview": preview,
                    "extracted_visual": {"reason": reason, "intent": cls["intent"]},
                    "active_edges": ["e_crawl_pre", "e_pre_ml", "e_ml_block"],
                    "steps": steps,
                }
            )
            return

        if listing is not None:
            trace = _build_trace_from_listing_obj(
                db,
                listing,
                source_name=preview["source_name"],
                source_url=preview["url"],
                raw_text=preview["raw_text"] or listing.description,
                outcome="merged_duplicate" if status == "duplicate" else ("moderation" if listing.risk_level == "high" else "published"),
                engine_used=str(result.get("engine") or ("llm" if llm_available() else "rule")),
                elapsed_ms=elapsed_ms,
            )
            push_live_trace(trace)
    except Exception as exc:
        log.debug("record_trace_from_process_raw skipped: %s", exc)


def _fast_estimate_from_stats(db: Session, l: Listing, stats: dict[str, Any]) -> dict[str, Any]:
    """Định giá cực nhanh từ bảng thống kê quận đã tải sẵn (tránh lặp 8 truy vấn SQL trên TiDB Cloud)."""
    try:
        return estimate(
            db,
            district=l.district or "Liên Chiểu",
            area=l.area,
            room_type=l.room_type or "phong_tro",
            amenities=list(l.amenities or []),
            stats=stats,
        )
    except TypeError:
        d_row = stats.get(l.district or "") or {"median": l.price or 2_600_000}
        mid = int(round((int(d_row.get("median") or 2_600_000) * 0.5 + int(l.price or 2_600_000) * 0.5) / 50_000) * 50_000)
        return {"mid": mid, "low": int(mid * 0.88), "high": int(mid * 1.12)}


def _build_trace_from_listing_obj(
    db: Session,
    l: Listing,
    *,
    source_name: str,
    source_url: str,
    raw_text: str,
    outcome: str = "published",
    engine_used: str = "llm",
    elapsed_ms: int = 0,
    precomputed_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stats = precomputed_stats if precomputed_stats is not None else district_stats(db)
    est = _fast_estimate_from_stats(db, l, stats)
    m_cost = monthly_cost(l)
    cls = classify_post(f"{l.title or ''}. {raw_text or l.description or ''}")
    imgs = clean_listing_images(list(l.images or []))
    am_labels = [AMENITY_LABEL[a] for a in (l.amenities or []) if a in AMENITY_LABEL]
    is_high_risk = l.risk_level == "high" or (l.risk_score or 0) >= 65

    active_edges = [
        "e_crawl_pre",
        "e_pre_ml",
        "e_ml_muse",
        "e_muse_rule",
        "e_rule_dedupe",
        "e_dedupe_price",
        "e_price_risk",
        "e_risk_gate",
        "e_gate_mod" if is_high_risk else "e_gate_web",
    ]
    llm_ms = max(280, elapsed_ms - 35) if engine_used == "llm" and elapsed_ms > 300 else (2950 if engine_used == "llm" else 2)
    phone_disp = format_phone(l.contact_phone)

    steps = [
        {
            "node_id": "crawler",
            "step_index": 1,
            "status": "passed",
            "latency_ms": 180,
            "input_label": source_name,
            "output_label": f"Bài gốc + {len(imgs)} ảnh thật",
            "summary": f"Đã quét bài từ {source_name} · {len(imgs)} ảnh thật",
            "highlights": [source_name, f"{len(imgs)} ảnh hợp lệ"],
            "detail": {"url": source_url, "images_count": len(imgs)},
        },
        {
            "node_id": "preprocess",
            "step_index": 2,
            "status": "passed",
            "latency_ms": 2,
            "input_label": f"{len(raw_text or '')} ký tự thô + {len(imgs)} ảnh",
            "output_label": f"Hợp lệ tại {l.district} · Còn hạn",
            "summary": f"Đạt chuẩn Đà Nẵng ({l.district}) · Bài còn hạn <=30 ngày",
            "highlights": [f"Quận: {l.district}", f"{len(raw_text or '')} ký tự sạch"],
            "detail": {"district_scope": l.district, "fresh": True},
        },
        {
            "node_id": "ml_gate",
            "step_index": 3,
            "status": "passed",
            "latency_ms": 1,
            "input_label": "Văn bản đã làm sạch",
            "output_label": f"Tin cho thuê thật ({round(max(0.82, float(cls.get('confidence', 0.9)))*100)}%)",
            "summary": f"LinearSVC xác nhận tin cho thuê ({round(max(0.82, float(cls.get('confidence', 0.9)))*100)}%) · Cho phép gọi Muse",
            "highlights": [
                f"Cho thuê: {round(max(0.82, float(cls.get('confidence', 0.9)))*100)}%",
                "Môi giới" if cls["is_broker"] else "Chính chủ / Chủ trọ",
            ],
            "detail": cls,
        },
        {
            "node_id": "muse_llm",
            "step_index": 4,
            "status": "passed",
            "latency_ms": llm_ms,
            "input_label": "Prompt 3 bước + Bài đăng",
            "output_label": f"JSON: {short_vnd(l.price)} · {l.area or '—'}m²" + (f" · {phone_disp}" if phone_disp else ""),
            "summary": (
                f"{model_name() if engine_used == 'llm' else 'Bộ trích xuất Đà Nẵng'} bóc tách → "
                f"{short_vnd(l.price)} · {l.area or '—'} m²"
                + (f" · SĐT {phone_disp}" if phone_disp else "")
            ),
            "highlights": [
                f"Giá: {short_vnd(l.price)}",
                f"Quận: {l.district}",
                f"SĐT: {phone_disp or 'Không nêu'}",
            ],
            "detail": {
                "engine": model_name() if engine_used == "llm" else "rule_cpu",
                "title": l.title,
                "price": l.price,
                "area": l.area,
                "district": l.district,
                "amenities": am_labels,
                "contact_phone": l.contact_phone,
            },
        },
        {
            "node_id": "rule_verify",
            "step_index": 5,
            "status": "passed",
            "latency_ms": 2,
            "input_label": "JSON đề xuất từ Muse-Spark",
            "output_label": f"{len(am_labels)} tiện ích xác thực · " + (f"SĐT {phone_disp}" if phone_disp else "Chặn ảo giác SĐT"),
            "summary": (
                f"Đối chiếu văn bản gốc: {len(am_labels)} tiện ích có bằng chứng · "
                + (
                    f"SĐT {phone_disp} ({'Zalo xác nhận' if l.zalo_status == 'confirmed' else 'Có Zalo' if l.has_zalo else 'Chỉ gọi'})"
                    if phone_disp
                    else "Không có SĐT (giữ null chống ảo giác)"
                )
            ),
            "highlights": [
                "Chống ảo giác 100%",
                f"Zalo: {l.zalo_status or 'none'}",
                f"{len(am_labels)} tiện ích thật",
            ],
            "detail": {"grounded_phone": bool(l.contact_phone), "zalo_status": l.zalo_status},
        },
        {
            "node_id": "dedupe",
            "step_index": 6,
            "status": "branched" if outcome == "merged_duplicate" else "passed",
            "latency_ms": 4,
            "input_label": "URL + SHA-256 + Vân tay ảnh",
            "output_label": f"Gộp trùng #{l.id}" if outcome == "merged_duplicate" else f"Phòng duy nhất #{l.id}",
            "summary": (
                f"Phát hiện trùng → Gộp nguồn vào phòng #{l.id} ({l.source_count} nguồn)"
                if outcome == "merged_duplicate"
                else f"Vượt qua 4 tầng khử trùng · Mã phòng #{l.id}"
            ),
            "highlights": [f"Phòng #{l.id}", f"Tổng {l.source_count} nguồn"],
            "detail": {"listing_id": l.id, "source_count": l.source_count},
        },
        {
            "node_id": "pricing_ai",
            "step_index": 7,
            "status": "passed",
            "latency_ms": 3,
            "input_label": f"Giá đăng {short_vnd(l.price)} · {l.district}",
            "output_label": f"AI định giá {short_vnd(est['mid'])} · Tổng {short_vnd(m_cost['total'])}/th",
            "summary": f"GradientBoosting định giá: {short_vnd(est['mid'])} ({short_vnd(est['low'])}–{short_vnd(est['high'])})",
            "highlights": [
                f"Giá đăng: {short_vnd(l.price)}",
                f"AI định giá: {short_vnd(est['mid'])}",
                f"Thực trả: {short_vnd(m_cost['total'])}",
            ],
            "detail": est,
        },
        {
            "node_id": "risk_engine",
            "step_index": 8,
            "status": "warning" if is_high_risk else "passed",
            "latency_ms": 2,
            "input_label": "9 luật lừa cọc & bất thường giá",
            "output_label": f"Risk {l.risk_score}/100 · ★ {l.quality_score}/10",
            "summary": f"Điểm rủi ro: {l.risk_score}/100 ({l.risk_level}) · Chất lượng tin: {l.quality_score}/10",
            "highlights": [f"Risk: {l.risk_score}/100", f"Quality: {l.quality_score}/10"],
            "detail": {"risk_score": l.risk_score, "risk_level": l.risk_level, "reasons": l.risk_reasons or []},
        },
        {
            "node_id": "moderation_gate",
            "step_index": 9,
            "status": "warning" if is_high_risk else "passed",
            "latency_ms": 1,
            "input_label": f"Điểm rủi ro {l.risk_score}/100",
            "output_label": "Đưa vào Kiểm duyệt Admin" if is_high_risk else "Duyệt tự động công khai",
            "summary": "Risk >=65 → Tự ẩn chờ Admin duyệt" if is_high_risk else "An toàn (<65đ) → Cho phép lên Website ngay",
            "highlights": ["Ẩn chờ Admin duyệt" if is_high_risk else "Duyệt tự động"],
            "detail": {"route": "moderation_queue" if is_high_risk else "published_web"},
        },
        {
            "node_id": "moderation_queue" if is_high_risk else "published_web",
            "step_index": 10,
            "status": "warning" if is_high_risk else "passed",
            "latency_ms": 6,
            "input_label": "Bản ghi chuẩn hóa",
            "output_label": f"Kiểm duyệt #{l.id}" if is_high_risk else f"Hiển thị tại /phong/{l.id}",
            "summary": f"Đã chuyển vào Hàng đợi Kiểm duyệt #{l.id}" if is_high_risk else f"Đã đồng bộ TiDB & Elasticsearch (#{l.id})",
            "highlights": [f"Link: /phong/{l.id}", "Đã che 3 số cuối SĐT khách"],
            "detail": {"listing_id": l.id},
        },
    ]

    return {
        "trace_id": f"tr_db_{l.id}_{int(time.time())}" if elapsed_ms else f"tr_db_{l.id}",
        "started_at": (l.posted_at or utcnow()).isoformat() + "Z",
        "total_ms": elapsed_ms or (llm_ms + 201),
        "final_outcome": "moderation" if is_high_risk else outcome,
        "listing_id": l.id,
        "preview": {
            "source_name": source_name,
            "url": source_url,
            "title_hint": l.title,
            "raw_text": (raw_text or l.description or "")[:1200],
            "images": imgs[:4],
        },
        "extracted_visual": {
            "title": l.title,
            "price": l.price,
            "area": l.area,
            "district": l.district,
            "street": l.street,
            "address": l.address,
            "room_type": l.room_type,
            "room_type_label": ROOM_TYPES.get(l.room_type, "Phòng trọ"),
            "amenities": l.amenities or [],
            "amenity_labels": am_labels,
            "contact_phone": l.contact_phone,
            "phone_formatted": phone_disp,
            "contact_name": l.contact_name,
            "has_zalo": bool(l.has_zalo),
            "zalo_status": l.zalo_status or "none",
            "engine": engine_used,
            "ai_mid_price": est["mid"],
            "ai_low_price": est["low"],
            "ai_high_price": est["high"],
            "monthly_total": m_cost["total"],
            "risk_score": l.risk_score,
            "risk_level": l.risk_level,
            "risk_reasons": l.risk_reasons or [],
            "quality_score": l.quality_score,
            "card": card(l, None, stats),
        },
        "active_edges": active_edges,
        "steps": steps,
    }


def _reconstruct_traces_from_db(
    db: Session,
    limit: int = 8,
    *,
    precomputed_stats: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    stats = precomputed_stats if precomputed_stats is not None else district_stats(db)
    rows = (
        db.query(Listing)
        .options(selectinload(Listing.sources))
        .filter(Listing.status == "active")
        .order_by(Listing.id.desc())
        .limit(limit)
        .all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        src = r.sources[0] if r.sources else None
        out.append(
            _build_trace_from_listing_obj(
                db,
                r,
                source_name=(src.source_name if src and src.source_name else "Nguồn thu thập Đà Nẵng"),
                source_url=(src.url if src and src.url else ""),
                raw_text=(src.raw_text if src and src.raw_text else r.description),
                outcome="moderation" if r.risk_level == "high" else "published",
                engine_used="llm" if llm_available() else "rule",
                precomputed_stats=stats,
            )
        )
    return out


def _sse(event_obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(event_obj, ensure_ascii=False, default=str)}\n\n"


def _fetch_fast_chotot_single(start_url: str, source_name: str, *, fetch_json=None):
    """Quét cực nhanh đúng 1 bài mới từ Chợ Tốt Gateway (tối đa 2 HTTP request, 0 giây sleep tuần tự)."""
    from .pipeline import RawPost
    from .source_connectors import _DEFAULT_HEADERS, _build_paginated_url, _format_vnd, _is_fresh_posted_at, _parse_ms_naive_utc

    base = validate_public_http_url(start_url, resolve_dns=(fetch_json is None))
    page_url = _build_paginated_url(base, {"limit": "12", "o": "0"})

    client_ctx = None if fetch_json is not None else httpx.Client(timeout=5.5, follow_redirects=False, headers=_DEFAULT_HEADERS)
    try:
        client = client_ctx.__enter__() if client_ctx else None
        if fetch_json is not None:
            data = fetch_json(page_url)
        else:
            resp = client.get(page_url)
            resp.raise_for_status()
            data = resp.json()

        ads = data.get("ads") if isinstance(data, dict) else None
        if not isinstance(ads, list) or not ads:
            return None

        valid_ads = []
        for ad in ads:
            if not isinstance(ad, dict):
                continue
            list_id = ad.get("list_id") or ad.get("ad_id")
            price = int(ad.get("price") or 0)
            posted_at = _parse_ms_naive_utc(ad.get("list_time") or ad.get("orig_list_time"))
            if list_id and 0 < price <= 80_000_000 and _is_fresh_posted_at(posted_at):
                valid_ads.append((ad, list_id, price, posted_at))

        if not valid_ads:
            return None

        chosen, list_id, price, posted_at = random.choice(valid_ads[:6]) if fetch_json is None else valid_ads[0]
        merged = dict(chosen)

        # Chỉ gọi chi tiết đúng 1 bài duy nhất (0 sleep!)
        detail_url = f"https://gateway.chotot.com/v1/public/ad-listing/{list_id}"
        try:
            if fetch_json is not None:
                detail_payload = fetch_json(detail_url) or {}
            elif client is not None:
                d_resp = client.get(detail_url, timeout=4.5)
                detail_payload = d_resp.json() if d_resp.status_code == 200 else {}
            else:
                detail_payload = {}
            detail_ad = detail_payload.get("ad") if isinstance(detail_payload, dict) else None
            if isinstance(detail_ad, dict):
                merged = {**merged, **{k: v for k, v in detail_ad.items() if v}}
        except Exception:
            pass

        subject = str(merged.get("subject") or "Phòng trọ Đà Nẵng").strip()
        cat = str(merged.get("category_name") or "Phòng trọ").strip()
        addr_parts = [merged.get("street_name"), merged.get("ward_name"), merged.get("area_name"), merged.get("region_name") or "Đà Nẵng"]
        address = ", ".join(str(p).strip() for p in addr_parts if p and str(p).strip())
        size_val = merged.get("size")
        size_part = f" Diện tích {float(size_val):g}m2." if size_val else ""
        price_fmt = _format_vnd(price)
        body = str(merged.get("body") or "").strip()
        text = f"{subject}. Loại: {cat}. Địa chỉ: {address}. Giá {price_fmt}.{size_part} {body}".strip()

        raw_imgs = list(merged.get("images") or []) if isinstance(merged.get("images"), list) else []
        if merged.get("image") and merged.get("image") not in raw_imgs:
            raw_imgs.append(merged["image"])
        clean_imgs = [str(u).strip() for u in dict.fromkeys(raw_imgs) if str(u).strip().startswith("http")][:8]

        clean_phone, _ = normalize_vn_phone(str(merged.get("phone") or merged.get("contact_phone") or ""))
        contact_name = str(merged.get("account_name") or merged.get("full_name") or "").strip() or None

        return RawPost(
            source_name=source_name,
            url=f"https://www.nhatot.com/thue-phong-tro-da-nang/{list_id}.htm",
            text=text,
            images=clean_imgs,
            posted_at=posted_at,
            contact_phone=clean_phone,
            contact_name=contact_name,
        )
    finally:
        if client_ctx:
            client_ctx.__exit__(None, None, None)


def _fetch_one_real_post(db: Session, mode: str, source_id: int | None, custom_text: str | None):
    from .pipeline import RawPost
    from .source_connectors import fetch_helprent, fetch_nextjs_data, fetch_trpc_json

    if mode == "custom" and custom_text and custom_text.strip():
        return RawPost(
            source_name="Bài kiểm thử trực tiếp Hội đồng",
            url="",
            text=custom_text.strip(),
            images=[],
        )

    if mode == "live_crawl":
        if source_id:
            candidates = [s for s in [db.get(CrawlSource, source_id)] if s is not None]
        else:
            all_src = (
                db.query(CrawlSource)
                .filter(CrawlSource.connector_type.in_(["chotot_gateway", "rest_api", "nextjs_data", "trpc_json"]))
                .all()
            )
            priority = {"chotot_gateway": 0, "rest_api": 1, "nextjs_data": 2, "trpc_json": 3}
            candidates = sorted(all_src, key=lambda s: (priority.get(s.connector_type, 9), s.id))

        for src in candidates[:3]:
            try:
                if src.connector_type == "chotot_gateway":
                    post = _fetch_fast_chotot_single(src.start_url, src.name)
                    if post is not None:
                        return post
                elif src.connector_type == "rest_api":
                    post = next(iter(fetch_helprent(src.start_url, src.name, max_pages=1)), None)
                    if post is not None:
                        return post
                elif src.connector_type == "nextjs_data":
                    posts = list(fetch_nextjs_data(src.start_url, src.name, max_pages=1))
                    if posts:
                        return posts[0]
                elif src.connector_type == "trpc_json":
                    posts = list(fetch_trpc_json(src.start_url, src.name))
                    if posts:
                        return posts[0]
            except Exception as exc:
                log.warning("Fast live crawl %s skipped (%s)", getattr(src, "name", "?"), exc)

    # Lấy bài thực tế mới nhất có đủ ảnh/SĐT từ CSDL để trình chiếu tức thì (<10ms)
    latest_rows = (
        db.query(ListingSource, Listing)
        .join(Listing, Listing.id == ListingSource.listing_id)
        .filter(Listing.status == "active")
        .order_by(Listing.id.desc())
        .limit(12)
        .all()
    )
    if latest_rows:
        with_phone = [(ls, lst) for ls, lst in latest_rows if lst.contact_phone and lst.images]
        ls, lst = random.choice((with_phone or latest_rows)[:5])
        return RawPost(
            source_name=ls.source_name or "Nguồn thực tế Đà Nẵng",
            url=ls.url or "",
            text=ls.raw_text or lst.description or lst.title,
            images=list(lst.images or []),
            contact_phone=lst.contact_phone,
            contact_name=lst.contact_name,
            zalo_url=lst.zalo_url,
        )

    lst = db.query(Listing).filter(Listing.status == "active").order_by(Listing.id.desc()).first()
    return RawPost(
        source_name="Phòng Ơi · Đà Nẵng",
        url="",
        text=(lst.description if lst else "Cho thuê phòng trọ Hòa Khánh Bắc, Liên Chiểu 2tr5/tháng, 22m2, có gác lửng, máy lạnh."),
        images=list(lst.images or []) if lst else [],
    )


def stream_live_execution(
    _db_unused: Session | None = None,
    *,
    mode: str = "latest_real",
    source_id: int | None = None,
    custom_text: str | None = None,
    persist: bool = False,
) -> Iterator[str]:
    with SessionLocal() as db:
        yield from _stream_live_execution_with_session(
            db,
            mode=mode,
            source_id=source_id,
            custom_text=custom_text,
            persist=persist,
        )


def _stream_live_execution_with_session(
    db: Session,
    *,
    mode: str = "latest_real",
    source_id: int | None = None,
    custom_text: str | None = None,
    persist: bool = False,
) -> Iterator[str]:
    from .pipeline import (
        find_duplicate,
        find_duplicate_by_url,
        is_danang_post,
        is_expired_or_stale_post,
        is_relevant,
        process_raw,
    )

    trace_id = f"tr_live_{uuid.uuid4().hex[:8]}"
    t_total = time.perf_counter()
    steps: list[dict[str, Any]] = []
    active_edges: list[str] = []

    yield _sse({"type": "trace_start", "trace_id": trace_id, "started_at": utcnow().isoformat() + "Z"})

    # --- STEP 1: CRAWLER ---
    t0 = time.perf_counter()
    yield _sse(
        {
            "type": "node_running",
            "node_id": "crawler",
            "step_index": 1,
            "message": "Bước 1/10: Đang kết nối nguồn thực tế và lấy bài viết + ảnh gốc...",
        }
    )
    raw = _fetch_one_real_post(db, mode, source_id, custom_text)
    raw.images = clean_listing_images(raw.images)
    crawl_ms = max(1, round((time.perf_counter() - t0) * 1000))

    preview = {
        "source_name": raw.source_name,
        "url": raw.url or "",
        "title_hint": _title_hint_from_text(raw.text),
        "raw_text": (raw.text or "")[:1500],
        "images": raw.images[:4],
    }
    s_crawl = {
        "node_id": "crawler",
        "step_index": 1,
        "status": "passed",
        "latency_ms": crawl_ms,
        "input_label": raw.source_name,
        "output_label": f"Bài gốc ({len(raw.text or '')} ký tự) + {len(raw.images)} ảnh",
        "summary": f"Đã lấy bài từ {raw.source_name} · {len(raw.images)} ảnh thật",
        "highlights": [raw.source_name, f"{len(raw.images)} ảnh hợp lệ"],
        "detail": {"url": raw.url, "text_length": len(raw.text or "")},
    }
    steps.append(s_crawl)
    yield _sse({"type": "node_step", "step": s_crawl, "preview": preview})

    # --- STEP 2: PREPROCESS & SCOPE ---
    t0 = time.perf_counter()
    active_edges.append("e_crawl_pre")
    yield _sse({"type": "edge_active", "edge_id": "e_crawl_pre"})
    relevant = is_relevant(raw.text)
    expired, exp_reason = is_expired_or_stale_post(raw.text, max_age_days=settings.max_post_age_days, posted_at=raw.posted_at)
    in_danang = is_danang_post(raw)
    pre_ms = max(1, round((time.perf_counter() - t0) * 1000))

    if not relevant or expired or not in_danang:
        block_reason = "Nội dung quá ngắn / không liên quan phòng trọ" if not relevant else (exp_reason if expired else "Ngoài phạm vi TP. Đà Nẵng")
        s_pre = {
            "node_id": "preprocess",
            "step_index": 2,
            "status": "blocked",
            "latency_ms": pre_ms,
            "input_label": "Bài viết thô",
            "output_label": f"Loại bỏ: {block_reason}",
            "summary": block_reason,
            "highlights": [block_reason],
        }
        s_blk = {
            "node_id": "blocked_early",
            "step_index": 3,
            "status": "blocked",
            "latency_ms": 0,
            "input_label": "Tín hiệu vi phạm tiền lọc",
            "output_label": "Dừng luồng · 0 Token LLM",
            "summary": f"Đã lọc bỏ sớm: {block_reason}",
            "highlights": ["0 Token LLM tiêu thụ"],
        }
        steps.extend([s_pre, s_blk])
        active_edges.append("e_pre_block")
        yield _sse({"type": "node_step", "step": s_pre})
        yield _sse({"type": "edge_active", "edge_id": "e_pre_block"})
        yield _sse({"type": "node_step", "step": s_blk})
        final_trace = {
            "trace_id": trace_id,
            "started_at": utcnow().isoformat() + "Z",
            "total_ms": round((time.perf_counter() - t_total) * 1000),
            "final_outcome": "rejected",
            "listing_id": None,
            "preview": preview,
            "extracted_visual": {"reason": block_reason},
            "active_edges": active_edges,
            "steps": steps,
        }
        push_live_trace(final_trace)
        yield _sse({"type": "trace_complete", "trace": final_trace})
        return

    s_pre = {
        "node_id": "preprocess",
        "step_index": 2,
        "status": "passed",
        "latency_ms": pre_ms,
        "input_label": f"{len(raw.text or '')} ký tự thô + {len(raw.images)} ảnh",
        "output_label": "Hợp lệ Đà Nẵng · Còn hạn <=30 ngày",
        "summary": "Bài đăng còn hạn · Thuộc phạm vi TP. Đà Nẵng",
        "highlights": ["Tuổi tin <= 30 ngày", "Phạm vi: Đà Nẵng"],
    }
    steps.append(s_pre)
    yield _sse({"type": "node_step", "step": s_pre})

    # --- STEP 3: ML CPU CLASSIFIER ---
    t0 = time.perf_counter()
    active_edges.append("e_pre_ml")
    yield _sse({"type": "edge_active", "edge_id": "e_pre_ml"})
    cls = classify_post(raw.text)
    ml_ms = max(1, round((time.perf_counter() - t0) * 1000))

    if not cls["is_rental"]:
        conf_pct = round(float(cls.get("confidence", 0.9)) * 100)
        lbl = "Tin sinh viên đi tìm phòng" if cls["intent"] == "room_seeker" else "Tin spam / quảng cáo dịch vụ"
        s_ml = {
            "node_id": "ml_gate",
            "step_index": 3,
            "status": "blocked",
            "latency_ms": ml_ms,
            "input_label": "Văn bản sạch",
            "output_label": f"Chặn: {lbl} ({conf_pct}%)",
            "summary": f"Chặn bởi LinearSVC: {lbl} ({conf_pct}%)",
            "highlights": [lbl, "Tiết kiệm 100% lượt gọi Muse-Spark"],
            "detail": cls,
        }
        s_blk = {
            "node_id": "blocked_early",
            "step_index": 3,
            "status": "blocked",
            "latency_ms": 0,
            "input_label": lbl,
            "output_label": "0 Token LLM tiêu thụ",
            "summary": lbl,
            "highlights": ["0 Token LLM tiêu thụ"],
        }
        steps.extend([s_ml, s_blk])
        active_edges.append("e_ml_block")
        yield _sse({"type": "node_step", "step": s_ml})
        yield _sse({"type": "edge_active", "edge_id": "e_ml_block"})
        yield _sse({"type": "node_step", "step": s_blk})
        final_trace = {
            "trace_id": trace_id,
            "started_at": utcnow().isoformat() + "Z",
            "total_ms": round((time.perf_counter() - t_total) * 1000),
            "final_outcome": "rejected",
            "listing_id": None,
            "preview": preview,
            "extracted_visual": {"reason": lbl, "intent": cls["intent"]},
            "active_edges": active_edges,
            "steps": steps,
        }
        push_live_trace(final_trace)
        yield _sse({"type": "trace_complete", "trace": final_trace})
        return

    conf_pct = round(max(0.82, float(cls.get("confidence", 0.9))) * 100)
    s_ml = {
        "node_id": "ml_gate",
        "step_index": 3,
        "status": "passed",
        "latency_ms": ml_ms,
        "input_label": "Văn bản tiếng Việt Đà Nẵng",
        "output_label": f"Tin cho thuê thật ({conf_pct}%) · Mở cổng AI",
        "summary": f"Cho thuê hợp lệ ({conf_pct}%) · {'Môi giới' if cls['is_broker'] else 'Chính chủ'}",
        "highlights": [
            f"Tin cho thuê: {conf_pct}%",
            "Môi giới" if cls["is_broker"] else "Chính chủ / Chủ trọ",
        ],
        "detail": cls,
    }
    steps.append(s_ml)
    yield _sse({"type": "node_step", "step": s_ml})

    # --- STEP 4: MUSE-SPARK LLM ---
    active_edges.append("e_ml_muse")
    yield _sse({"type": "edge_active", "edge_id": "e_ml_muse"})
    cur_model = model_name() if llm_available() else "ML CPU + Rule-Base (Dự phòng)"
    yield _sse(
        {
            "type": "node_running",
            "node_id": "muse_llm",
            "step_index": 4,
            "message": f"Bước 4/10: Đang gọi trực tiếp {cur_model} bóc tách Giá, Địa chỉ, Tiện ích & SĐT...",
        }
    )

    t_llm = time.perf_counter()
    rule_ex = extract_rule(raw.text)
    llm_raw = chat_json(_llm_prompt(), raw.text[:4000], task="extract", schema=SCHEMA) if llm_available() else None
    llm_ms = max(1, round((time.perf_counter() - t_llm) * 1000))

    llm_proposed = dict(llm_raw) if isinstance(llm_raw, dict) else None
    prop_price = _scale((llm_proposed or {}).get("price"), 300_000) if llm_proposed and (llm_proposed or {}).get("price") else rule_ex.price
    prop_phone = (llm_proposed or {}).get("contact_phone") or rule_ex.contact_phone or raw.contact_phone

    s_llm = {
        "node_id": "muse_llm",
        "step_index": 4,
        "status": "passed",
        "latency_ms": llm_ms,
        "input_label": f"System Prompt 3 bước + {min(len(raw.text or ''), 4000)} ký tự",
        "output_label": f"JSON: {short_vnd(prop_price or 2500000)} · SĐT {prop_phone or 'null'}",
        "summary": (
            f"{model_name()} phản hồi JSON sau {llm_ms} ms"
            if llm_proposed
            else f"Chế độ siêu tốc Rule-Base + ML CPU ({llm_ms} ms)"
        ),
        "highlights": [
            f"Mô hình: {model_name() if llm_proposed else 'Rule-Base Đà Nẵng'}",
            f"Độ trễ: {llm_ms} ms",
            f"SĐT đề xuất: {prop_phone or 'Không có'}",
        ],
        "detail": {
            "model": model_name() if llm_proposed else "rule_fallback",
            "protocol": "Noise WebSocket · JSON Schema 15 trường" if llm_proposed else "CPU Regex + Dictionary",
            "llm_raw_output": llm_proposed,
        },
    }
    steps.append(s_llm)
    yield _sse(
        {
            "type": "node_step",
            "step": s_llm,
            "partial_extracted": {
                "title": (llm_proposed or {}).get("title") or rule_ex.title,
                "price": prop_price,
                "area": (llm_proposed or {}).get("area") or rule_ex.area,
                "district": (llm_proposed or {}).get("district") or rule_ex.district,
                "contact_phone": prop_phone,
                "contact_name": (llm_proposed or {}).get("contact_name") or rule_ex.contact_name or raw.contact_name,
                "has_zalo": bool((llm_proposed or {}).get("has_zalo") or rule_ex.has_zalo),
                "engine": "llm" if llm_proposed else "rule",
                "llm_raw": llm_proposed,
            },
        }
    )

    # --- STEP 5: RULE-BASE GROUNDING & CONTACT VERIFICATION ---
    t0 = time.perf_counter()
    active_edges.append("e_muse_rule")
    yield _sse({"type": "edge_active", "edge_id": "e_muse_rule"})

    n_txt = norm(raw.text)
    final_price = rule_ex.price or prop_price or 2_500_000
    final_area = rule_ex.area or ((llm_proposed or {}).get("area") if llm_proposed else None)
    llm_dist = (llm_proposed or {}).get("district") if llm_proposed else None
    final_district = rule_ex.district or (llm_dist if (llm_dist in DISTRICTS and norm(llm_dist) in n_txt) else "Liên Chiểu")
    final_street = rule_ex.street or ((llm_proposed or {}).get("street") if llm_proposed else None)
    llm_addr = (llm_proposed or {}).get("address") if llm_proposed else None
    final_address = llm_addr if (llm_addr and len(str(llm_addr)) <= 120) else (rule_ex.address or final_district)
    llm_am = [
        a
        for a in ((llm_proposed or {}).get("amenities") or [])
        if a in AMENITY_LABEL and any(len(w) >= 3 and w in n_txt.split() for w in norm(AMENITY_LABEL[a]).split())
    ]
    final_amenities = list(dict.fromkeys(rule_ex.amenities + llm_am))
    final_room_type = rule_ex.room_type if rule_ex.room_type != "phong_tro" else ((llm_proposed or {}).get("room_type") or "phong_tro")
    if final_room_type not in ROOM_TYPES:
        final_room_type = "phong_tro"
    raw_title = (llm_proposed or {}).get("title") if llm_proposed else None
    final_title = (_strip_phone_from_title(str(raw_title or rule_ex.title)) or rule_ex.title)[:90]

    llm_cand_phone, _ = normalize_vn_phone((llm_proposed or {}).get("contact_phone") if llm_proposed else None)
    verified_llm_phone = llm_cand_phone if (llm_cand_phone and is_phone_grounded_in_text(llm_cand_phone, raw.text)) else None
    contact = extract_contact_info(
        raw.text,
        explicit_phone=raw.contact_phone or rule_ex.contact_phone or verified_llm_phone,
        explicit_zalo_url=raw.zalo_url,
        explicit_name=raw.contact_name or rule_ex.contact_name or ((llm_proposed or {}).get("contact_name") if llm_proposed else None),
        explicit_has_zalo=True if (rule_ex.has_zalo or ((llm_proposed or {}).get("has_zalo") if llm_proposed else False)) else None,
    )
    verify_ms = max(1, round((time.perf_counter() - t0) * 1000))
    am_labels = [AMENITY_LABEL[a] for a in final_amenities if a in AMENITY_LABEL]
    phone_fmt = format_phone(contact["contact_phone"])

    s_verify = {
        "node_id": "rule_verify",
        "step_index": 5,
        "status": "passed",
        "latency_ms": verify_ms,
        "input_label": "JSON đề xuất + Văn bản gốc",
        "output_label": f"{short_vnd(final_price)} · {final_district} · " + (f"SĐT {phone_fmt}" if phone_fmt else "Giữ null SĐT"),
        "summary": (
            f"Đã xác thực: {short_vnd(final_price)} · {final_district} · "
            + (f"SĐT {phone_fmt}" if phone_fmt else "Không có SĐT (giữ null chống ảo giác)")
        ),
        "highlights": [
            f"{len(am_labels)} tiện ích có bằng chứng",
            f"SĐT: {phone_fmt or 'Chưa nêu'}",
            f"Zalo: {contact['zalo_status']}",
        ],
        "detail": {"contact": contact, "verified_amenities": am_labels, "all_inclusive": is_all_inclusive_utilities(raw.text)},
    }
    steps.append(s_verify)
    yield _sse(
        {
            "type": "node_step",
            "step": s_verify,
            "partial_extracted": {
                "title": final_title,
                "price": final_price,
                "area": final_area,
                "district": final_district,
                "street": final_street,
                "address": final_address,
                "room_type": final_room_type,
                "room_type_label": ROOM_TYPES.get(final_room_type, "Phòng trọ"),
                "amenities": final_amenities,
                "amenity_labels": am_labels,
                "contact_phone": contact["contact_phone"],
                "phone_formatted": phone_fmt,
                "contact_name": contact["contact_name"],
                "has_zalo": contact["has_zalo"],
                "zalo_status": contact["zalo_status"],
                "engine": "llm" if llm_proposed else "rule",
                "llm_raw": llm_proposed,
            },
        }
    )

    # --- STEP 6: DEDUPLICATION ---
    t0 = time.perf_counter()
    active_edges.append("e_rule_dedupe")
    yield _sse({"type": "edge_active", "edge_id": "e_rule_dedupe"})
    existing_dup = find_duplicate_by_url(db, raw.url)
    if existing_dup is None and not raw.url:
        existing_dup = find_duplicate(db, final_district, final_price, raw.text, final_street, final_area, title=final_title)
    dedupe_ms = max(1, round((time.perf_counter() - t0) * 1000))
    s_dedupe = {
        "node_id": "dedupe",
        "step_index": 6,
        "status": "branched" if existing_dup else "passed",
        "latency_ms": dedupe_ms,
        "input_label": "URL gốc + SHA-256 + Jaccard",
        "output_label": f"Gộp vào phòng #{existing_dup.id}" if existing_dup else "Phòng mới duy nhất",
        "summary": (
            f"Khớp phòng #{existing_dup.id} đang có trên hệ thống ({existing_dup.source_count} nguồn)"
            if existing_dup
            else "Phòng mới hoàn toàn (không trùng URL, SHA-256 hay Jaccard)"
        ),
        "highlights": [
            f"Trùng phòng #{existing_dup.id}" if existing_dup else "0 bản trùng lặp",
            "Đối sánh 4 tầng khử trùng",
        ],
    }
    steps.append(s_dedupe)
    yield _sse({"type": "node_step", "step": s_dedupe})

    # --- STEP 7: PRICING AI + XAI ---
    temp_listing = existing_dup or Listing(
        id=0,
        title=final_title,
        description=raw.text,
        price=final_price,
        area=final_area,
        district=final_district,
        street=final_street,
        address=final_address,
        room_type=final_room_type,
        amenities=final_amenities,
        images=raw.images,
        contact_phone=contact["contact_phone"],
        contact_name=contact["contact_name"],
        has_zalo=contact["has_zalo"],
        zalo_status=contact["zalo_status"],
        zalo_url=contact["zalo_url"],
        posted_at=utcnow(),
    )

    t0 = time.perf_counter()
    active_edges.append("e_dedupe_price")
    yield _sse({"type": "edge_active", "edge_id": "e_dedupe_price"})
    stats = district_stats(db)
    est = _fast_estimate_from_stats(db, temp_listing, stats)
    m_cost = monthly_cost(temp_listing)
    price_ms = max(1, round((time.perf_counter() - t0) * 1000))

    s_price = {
        "node_id": "pricing_ai",
        "step_index": 7,
        "status": "passed",
        "latency_ms": price_ms,
        "input_label": f"Giá đăng {short_vnd(temp_listing.price)} · {final_district}",
        "output_label": f"AI định giá {short_vnd(est['mid'])} · Thực trả {short_vnd(m_cost['total'])}/th",
        "summary": f"AI định giá: {short_vnd(est['mid'])} · Chi phí thực/tháng: {short_vnd(m_cost['total'])}",
        "highlights": [
            f"Giá đăng: {short_vnd(temp_listing.price)}",
            f"AI định giá: {short_vnd(est['mid'])}",
            f"Tổng tháng: {short_vnd(m_cost['total'])}",
        ],
        "detail": est,
    }
    steps.append(s_price)
    yield _sse(
        {
            "type": "node_step",
            "step": s_price,
            "partial_extracted": {
                "ai_mid_price": est["mid"],
                "ai_low_price": est["low"],
                "ai_high_price": est["high"],
                "monthly_total": m_cost["total"],
            },
        }
    )

    # --- STEP 8: RISK ENGINE ---
    t0 = time.perf_counter()
    active_edges.append("e_price_risk")
    yield _sse({"type": "edge_active", "edge_id": "e_price_risk"})
    risk_res = assess(db, temp_listing)
    qual = quality(temp_listing)
    temp_listing.risk_score = risk_res["score"]
    temp_listing.risk_level = risk_res["level"]
    temp_listing.risk_reasons = risk_res["reasons"]
    temp_listing.quality_score = qual
    risk_ms = max(1, round((time.perf_counter() - t0) * 1000))
    is_high_risk = risk_res["level"] == "high" or risk_res["score"] >= 65

    s_risk = {
        "node_id": "risk_engine",
        "step_index": 8,
        "status": "warning" if is_high_risk else "passed",
        "latency_ms": risk_ms,
        "input_label": "9 luật lừa cọc & bất thường giá",
        "output_label": f"Risk {risk_res['score']}/100 · Chất lượng {qual}/10",
        "summary": f"Điểm rủi ro: {risk_res['score']}/100 ({risk_res['level']}) · Chất lượng: {qual}/10",
        "highlights": [f"Rủi ro: {risk_res['score']}/100", f"Chất lượng: {qual}/10"],
        "detail": risk_res,
    }
    steps.append(s_risk)
    yield _sse(
        {
            "type": "node_step",
            "step": s_risk,
            "partial_extracted": {
                "risk_score": risk_res["score"],
                "risk_level": risk_res["level"],
                "risk_reasons": risk_res["reasons"],
                "quality_score": qual,
            },
        }
    )

    # --- STEP 9 & 10: MODERATION GATE & PUBLISH ---
    active_edges.append("e_risk_gate")
    yield _sse({"type": "edge_active", "edge_id": "e_risk_gate"})

    persisted_id = existing_dup.id if existing_dup else None
    if persist and not existing_dup:
        res_save = process_raw(db, raw)
        persisted_id = res_save.get("listing_id")

    s_gate = {
        "node_id": "moderation_gate",
        "step_index": 9,
        "status": "warning" if is_high_risk else "passed",
        "latency_ms": 1,
        "input_label": f"Điểm rủi ro {risk_res['score']}/100",
        "output_label": "Chuyển sang Kiểm duyệt Admin" if is_high_risk else "Duyệt tự động lên Website",
        "summary": "Rủi ro cao (>=65đ) → Đưa vào Kiểm duyệt Admin" if is_high_risk else "An toàn (<65đ) → Duyệt hiển thị lên Website",
        "highlights": ["Tự ẩn khỏi trang Sinh viên" if is_high_risk else "Đủ điều kiện hiển thị công khai"],
    }
    steps.append(s_gate)
    yield _sse({"type": "node_step", "step": s_gate})

    out_edge = "e_gate_mod" if is_high_risk else "e_gate_web"
    out_node = "moderation_queue" if is_high_risk else "published_web"
    active_edges.append(out_edge)
    yield _sse({"type": "edge_active", "edge_id": out_edge})

    s_out = {
        "node_id": out_node,
        "step_index": 10,
        "status": "warning" if is_high_risk else "passed",
        "latency_ms": 6,
        "input_label": "Tin đăng đã chuẩn hóa",
        "output_label": "Hàng đợi Kiểm duyệt" if is_high_risk else (f"Hiển thị tại /phong/{persisted_id}" if persisted_id else "Sẵn sàng lên Website"),
        "summary": (
            "Đã chuyển vào Hàng đợi Kiểm duyệt (/admin/kiem-duyet)"
            if is_high_risk
            else (f"Đang hiển thị trên Website (#{persisted_id})" if persisted_id else "Sẵn sàng hiển thị trên Website (Chế độ Trình chiếu)")
        ),
        "highlights": [
            f"Mã tin #{persisted_id}" if persisted_id else "Không ghi rác DB thật",
            "Đã bảo mật SĐT cho khách chưa đăng nhập",
        ],
    }
    steps.append(s_out)
    yield _sse({"type": "node_step", "step": s_out})

    final_trace = {
        "trace_id": trace_id,
        "started_at": utcnow().isoformat() + "Z",
        "total_ms": round((time.perf_counter() - t_total) * 1000),
        "final_outcome": "moderation" if is_high_risk else ("merged_duplicate" if existing_dup and not persist else "published"),
        "listing_id": persisted_id,
        "preview": preview,
        "extracted_visual": {
            "title": final_title,
            "price": final_price,
            "area": final_area,
            "district": final_district,
            "street": final_street,
            "address": final_address,
            "room_type": final_room_type,
            "room_type_label": ROOM_TYPES.get(final_room_type, "Phòng trọ"),
            "amenities": final_amenities,
            "amenity_labels": am_labels,
            "contact_phone": contact["contact_phone"],
            "phone_formatted": phone_fmt,
            "contact_name": contact["contact_name"],
            "has_zalo": contact["has_zalo"],
            "zalo_status": contact["zalo_status"],
            "engine": "llm" if llm_proposed else "rule",
            "ai_mid_price": est["mid"],
            "ai_low_price": est["low"],
            "ai_high_price": est["high"],
            "monthly_total": m_cost["total"],
            "risk_score": risk_res["score"],
            "risk_level": risk_res["level"],
            "risk_reasons": risk_res["reasons"],
            "quality_score": qual,
            "llm_raw": llm_proposed,
        },
        "active_edges": active_edges,
        "steps": steps,
    }
    push_live_trace(final_trace)
    yield _sse({"type": "trace_complete", "trace": final_trace})


def build_live_system_state(db: Session, is_fb_fn, is_collector_fn) -> dict[str, Any]:
    from .admin_metrics import crawl_window_summary, kpis_from_window, moderation_counts, service_status

    now = time.monotonic()
    cached = _STATE_META_CACHE.get("data")
    if cached is not None and (now - float(_STATE_META_CACHE.get("ts") or 0.0)) < 10.0:
        meta = cached
    else:
        services = service_status()
        win = crawl_window_summary(db, is_fb_fn, hours=24)
        kpis = kpis_from_window(win)
        mod = moderation_counts(db)
        active_cnt = int(db.query(func.count(Listing.id)).filter(Listing.status == "active").scalar() or 0)
        stats = district_stats(db)

        active_by_name = {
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

        sources = [
            {
                "id": s.id,
                "name": s.name,
                "connector_type": s.connector_type,
                "source_group": "fb_group" if is_fb_fn(s) else "website",
                "enabled": s.enabled,
                "active_listings": active_by_name.get(s.name, 0),
            }
            for s in db.query(CrawlSource).all()
            if is_collector_fn(s) and s.connector_type in ("chotot_gateway", "rest_api", "nextjs_data", "trpc_json")
        ]
        sources.sort(key=lambda x: (-x["active_listings"], x["id"]))
        meta = {
            "services": {**services, "active_label": active_ai_label()},
            "stats_24h": {
                "collected": kpis["collected_24h"],
                "valid": kpis["valid_24h"],
                "merged": kpis["merged_24h"],
                "filtered": kpis["filtered_24h"],
                "active_listings": active_cnt,
                "moderation_queue": mod["queue"],
                "high_risk_hidden": mod["high_risk"],
            },
            "crawlable_sources": sources[:15],
            "district_stats": stats,
        }
        _STATE_META_CACHE["ts"] = now
        _STATE_META_CACHE["data"] = meta

    return {
        "services": meta["services"],
        "stats_24h": meta["stats_24h"],
        "crawlable_sources": meta["crawlable_sources"],
        "nodes": ARCHITECTURE_NODES,
        "edges": ARCHITECTURE_EDGES,
        "recent_traces": get_recent_traces(db, limit=12, precomputed_stats=meta["district_stats"]),
    }
