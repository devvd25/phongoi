"""Tìm kiếm tin đăng: Elasticsearch (bộ phân tích tiếng Việt có/không dấu, geo_point) nếu đã cấu hình,
ngược lại lọc bằng SQL. Kết quả được xếp hạng lại theo mức phù hợp với nhu cầu sinh viên."""

from collections import defaultdict
import json
import logging
import threading
import time

from sqlalchemy import or_, text
from sqlalchemy.orm import Session, defer

from .config import settings
from .db import SessionLocal
from .geo import haversine_km
from .models import Listing, ListingSource, School
from .pricing import district_stats
from .query_parser import SearchFilters
from .recommend import match
from .serializers import card

log = logging.getLogger(__name__)
_es: dict = {"client": None, "checked": False, "last_attempt": 0.0}
_SNAPSHOT_LOCK = threading.Lock()
_ACTIVE_SNAPSHOT_CACHE: dict = {"t": 0.0, "by_id": None, "rows": None, "sources_by_lid": None}
_SEARCH_RESULT_CACHE: dict[str, tuple[float, dict]] = {}
_SCHOOLS_CACHE: dict = {"t": 0.0, "items": None}
_SNAPSHOT_TTL = 180.0
_SEARCH_CACHE_TTL = 90.0
_LAST_SEARCH_LATENCY_S: float = 0.01


def last_search_latency_seconds() -> float:
    return _LAST_SEARCH_LATENCY_S


def invalidate_schools_cache() -> None:
    _SCHOOLS_CACHE.update(t=0.0, items=None)


def get_schools_cached(db: Session) -> list[School]:
    is_pg = getattr(getattr(db.get_bind(), "dialect", None), "name", "") == "postgresql"
    if is_pg and _SCHOOLS_CACHE["items"] is not None and time.monotonic() - float(_SCHOOLS_CACHE["t"]) < 600.0:
        return _SCHOOLS_CACHE["items"]
    if is_pg:
        with SessionLocal() as sdb:
            items = sdb.query(School).all()
            sdb.expunge_all()
        _SCHOOLS_CACHE.update(t=time.monotonic(), items=items)
        return items
    return db.query(School).all()


def invalidate_search_cache() -> None:
    with _SNAPSHOT_LOCK:
        _ACTIVE_SNAPSHOT_CACHE.update(t=0.0, by_id=None, rows=None, sources_by_lid=None)
        _SEARCH_RESULT_CACHE.clear()
    try:
        from .routes_public import _home_cache

        _home_cache.update(t=0.0, payload=None, kpis=None)
    except Exception:
        pass


def _get_pg_active_snapshot() -> tuple[list[Listing], dict[int, Listing], dict[int, set[str]]]:
    now = time.monotonic()
    if _ACTIVE_SNAPSHOT_CACHE["rows"] is not None and now - float(_ACTIVE_SNAPSHOT_CACHE["t"]) < _SNAPSHOT_TTL:
        return (
            _ACTIVE_SNAPSHOT_CACHE["rows"],
            _ACTIVE_SNAPSHOT_CACHE["by_id"],
            _ACTIVE_SNAPSHOT_CACHE["sources_by_lid"],
        )
    with _SNAPSHOT_LOCK:
        now = time.monotonic()
        if _ACTIVE_SNAPSHOT_CACHE["rows"] is not None and now - float(_ACTIVE_SNAPSHOT_CACHE["t"]) < _SNAPSHOT_TTL:
            return (
                _ACTIVE_SNAPSHOT_CACHE["rows"],
                _ACTIVE_SNAPSHOT_CACHE["by_id"],
                _ACTIVE_SNAPSHOT_CACHE["sources_by_lid"],
            )
        with SessionLocal() as snap_db:
            rows = (
                snap_db.query(Listing)
                .options(defer(Listing.ai_summary), defer(Listing.risk_reasons))
                .filter(Listing.status == "active")
                .all()
            )
            src_map: dict[int, set[str]] = defaultdict(set)
            for lid, sname in (
                snap_db.query(ListingSource.listing_id, ListingSource.source_name)
                .join(Listing, Listing.id == ListingSource.listing_id)
                .filter(Listing.status == "active")
                .all()
            ):
                if sname:
                    src_map[lid].add(sname)
            snap_db.expunge_all()
        by_id = {r.id: r for r in rows}
        _ACTIVE_SNAPSHOT_CACHE.update(t=time.monotonic(), rows=rows, by_id=by_id, sources_by_lid=src_map)
        return rows, by_id, src_map

INDEX_SETTINGS = {
    "analysis": {
        "filter": {"vi_fold": {"type": "asciifolding", "preserve_original": True}},
        "analyzer": {"vi": {"tokenizer": "standard", "filter": ["lowercase", "vi_fold"]}},
    }
}
INDEX_MAPPINGS = {
    "properties": {
        "title": {"type": "text", "analyzer": "vi"},
        "description": {"type": "text", "analyzer": "vi"},
        "address": {"type": "text", "analyzer": "vi"},
        "price": {"type": "integer"},
        "area": {"type": "float"},
        "district": {"type": "keyword"},
        "room_type": {"type": "keyword"},
        "amenities": {"type": "keyword"},
        "max_people": {"type": "integer"},
        "location": {"type": "geo_point"},
        "risk_score": {"type": "integer"},
        "status": {"type": "keyword"},
        "quality_score": {"type": "float"},
        "posted_at": {"type": "date"},
        "has_phone": {"type": "boolean"},
        "has_zalo": {"type": "boolean"},
    }
}


def es():
    if not settings.elasticsearch_url:
        return None
    if _es["client"] is not None:
        return _es["client"]
    now = time.monotonic()
    if _es["checked"] and now - float(_es.get("last_attempt", 0.0)) < 15.0:
        return None
    _es["checked"] = True
    _es["last_attempt"] = now
    try:
        from elasticsearch import Elasticsearch

        client = Elasticsearch(settings.elasticsearch_url, request_timeout=5)
        if client.ping():
            if not client.indices.exists(index=settings.es_index):
                client.indices.create(index=settings.es_index, settings=INDEX_SETTINGS, mappings=INDEX_MAPPINGS)
            else:
                try:
                    client.indices.put_mapping(index=settings.es_index, properties=INDEX_MAPPINGS["properties"])
                except Exception:
                    pass
            _es["client"] = client
    except Exception as exc:
        log.warning("Không kết nối được Elasticsearch (%s), dùng tìm kiếm SQL", exc)
    return _es["client"]


def to_doc(l: Listing) -> dict:
    return {
        "title": l.title,
        "description": l.description,
        "address": l.address,
        "price": l.price,
        "area": l.area,
        "district": l.district,
        "room_type": l.room_type,
        "amenities": l.amenities or [],
        "max_people": l.max_people,
        "location": {"lat": l.lat, "lon": l.lng} if l.lat and l.lng else None,
        "risk_score": l.risk_score,
        "status": l.status,
        "quality_score": l.quality_score,
        "posted_at": l.posted_at.isoformat(),
        "has_phone": bool(l.contact_phone),
        "has_zalo": bool(l.has_zalo),
    }


def index_listing(l: Listing) -> None:
    invalidate_search_cache()
    c = es()
    if c:
        c.index(index=settings.es_index, id=str(l.id), document=to_doc(l))


def delete_listing_from_index(listing_id: int) -> None:
    invalidate_search_cache()
    c = es()
    if c:
        try:
            c.delete(index=settings.es_index, id=str(listing_id), ignore=[404])
        except Exception as exc:
            log.debug("ES delete bỏ qua cho listing %s: %s", listing_id, exc)


def reindex_all(db: Session) -> int:
    invalidate_search_cache()
    c = es()
    if not c:
        return 0
    from elasticsearch import helpers

    try:
        c.indices.delete(index=settings.es_index, ignore=[404])
        c.indices.create(index=settings.es_index, settings=INDEX_SETTINGS, mappings=INDEX_MAPPINGS)
    except Exception:
        pass
    last_id = 0
    total = 0
    while True:
        batch = db.query(Listing).filter(Listing.id > last_id).order_by(Listing.id.asc()).limit(1000).all()
        if not batch:
            break
        last_id = batch[-1].id
        helpers.bulk(c, ({"_index": settings.es_index, "_id": str(l.id), "_source": to_doc(l)} for l in batch))
        total += len(batch)
        db.expunge_all()
    c.indices.refresh(index=settings.es_index)
    return total


def _es_ids(f: SearchFilters, school: School | None) -> list[int] | None:
    c = es()
    if not c:
        return None
    flt: list[dict] = [{"term": {"status": "active"}}]
    rng: dict = {}
    if f.budget_min:
        rng["gte"] = f.budget_min
    if f.budget_max:
        rng["lte"] = f.budget_max
    if rng:
        flt.append({"range": {"price": rng}})
    if f.area_min:
        flt.append({"range": {"area": {"gte": f.area_min}}})
    if f.districts:
        flt.append({"terms": {"district": f.districts}})
    if f.room_types:
        flt.append({"terms": {"room_type": f.room_types}})
    for a in f.amenities:
        flt.append({"term": {"amenities": a}})
    if f.has_phone:
        flt.append({"term": {"has_phone": True}})
    if f.has_zalo:
        flt.append({"term": {"has_zalo": True}})
    if school and f.max_distance_km:
        flt.append({"geo_distance": {"distance": f"{f.max_distance_km}km", "location": {"lat": school.lat, "lon": school.lng}}})
    must = (
        [{"multi_match": {"query": f.keywords, "fields": ["title^2", "description", "address"]}}] if f.keywords else [{"match_all": {}}]
    )
    es_sort = (
        [{"_score": {"order": "desc"}}, {"posted_at": {"order": "desc"}}]
        if f.keywords
        else [{"posted_at": {"order": "desc"}}]
    )
    try:
        try:
            res = c.search(
                index=settings.es_index,
                query={"bool": {"filter": flt, "must": must}},
                sort=es_sort,
                size=10000,
                source=False,
            )
        except TypeError:
            res = c.search(index=settings.es_index, query={"bool": {"filter": flt, "must": must}}, size=10000, source=False)
        return [int(h["_id"]) for h in res["hits"]["hits"]]
    except Exception as exc:
        log.warning("Truy vấn ES lỗi (%s), dùng SQL", exc)
        return None


def _sql_candidates(db: Session, f: SearchFilters) -> list[Listing]:
    from .catalog import find_amenities, norm

    q = db.query(Listing).filter(Listing.status == "active")
    if f.budget_min:
        q = q.filter(Listing.price >= f.budget_min)
    if f.budget_max:
        q = q.filter(Listing.price <= f.budget_max)
    if f.area_min:
        q = q.filter(Listing.area >= f.area_min)
    if f.districts:
        q = q.filter(Listing.district.in_(f.districts))
    if f.room_types:
        q = q.filter(Listing.room_type.in_(f.room_types))
    if f.has_phone:
        q = q.filter(Listing.contact_phone.isnot(None))
    if f.has_zalo:
        q = q.filter(Listing.has_zalo.is_(True))
    rows = q.all()
    if f.keywords:
        nk = norm(f.keywords)
        rows = [
            r
            for r in rows
            if nk in norm(f"{r.title or ''} {r.address or ''} {r.street or ''} {r.description or ''}")
        ]
    if f.amenities:
        req = set(f.amenities)
        rows = [
            r
            for r in rows
            if req <= (set(r.amenities or []) | set(find_amenities(f"{r.title or ''}. {r.description or ''}")))
        ]
    return rows


def _int_csv(ids: list[int]) -> str:
    return ",".join(str(int(x)) for x in ids)


def _load_listings_by_es_ids(db: Session, ids: list[int], f: SearchFilters) -> list[Listing]:
    if not ids:
        return []
    if len(ids) <= 500:
        # Dùng danh sách số nguyên đã ép kiểu thay vì bind params để TiDB PG Preview gom BatchPointGet nhanh
        return db.query(Listing).filter(text(f"listings.id IN ({_int_csv(ids)})")).all()
    # Tránh truy vấn IN quá lớn khi không lọc hẹp
    q = db.query(Listing).filter(Listing.status == "active")
    if f.budget_min:
        q = q.filter(Listing.price >= f.budget_min)
    if f.budget_max:
        q = q.filter(Listing.price <= f.budget_max)
    if f.area_min:
        q = q.filter(Listing.area >= f.area_min)
    if f.districts:
        q = q.filter(Listing.district.in_(f.districts))
    if f.room_types:
        q = q.filter(Listing.room_type.in_(f.room_types))
    if f.has_phone:
        q = q.filter(Listing.contact_phone.isnot(None))
    if f.has_zalo:
        q = q.filter(Listing.has_zalo.is_(True))
    ids_set = set(ids)
    return [r for r in q.all() if r.id in ids_set]


def run_search(
    db: Session,
    f: SearchFilters,
    page: int = 1,
    page_size: int = 12,
    include_meta: bool = True,
) -> dict:
    global _LAST_SEARCH_LATENCY_S
    t0 = time.monotonic()
    is_pg = getattr(getattr(db.get_bind(), "dialect", None), "name", "") == "postgresql"
    cache_key = None
    if is_pg:
        cache_key = json.dumps(
            {"f": f.model_dump(), "p": page, "ps": page_size, "m": include_meta},
            sort_keys=True,
            ensure_ascii=False,
        )
        hit = _SEARCH_RESULT_CACHE.get(cache_key)
        if hit is not None and time.monotonic() - hit[0] < _SEARCH_CACHE_TTL:
            _LAST_SEARCH_LATENCY_S = max(0.001, round(time.monotonic() - t0, 3))
            return dict(hit[1])

    all_schools = get_schools_cached(db)
    school = next((s for s in all_schools if s.id == f.school_id), None) if f.school_id else None
    ids = _es_ids(f, school)
    engine = "elasticsearch" if ids is not None else "sql"

    pg_sources_by_lid: dict[int, set[str]] | None = None
    if is_pg:
        snap_rows, snap_by_id, pg_sources_by_lid = _get_pg_active_snapshot()
        if ids is not None:
            cands = [snap_by_id[i] for i in ids if i in snap_by_id]
        else:
            from .catalog import find_amenities, norm

            cands = list(snap_rows)
            if f.budget_min:
                cands = [r for r in cands if r.price >= f.budget_min]
            if f.budget_max:
                cands = [r for r in cands if r.price <= f.budget_max]
            if f.area_min:
                cands = [r for r in cands if r.area and r.area >= f.area_min]
            if f.districts:
                dset = set(f.districts)
                cands = [r for r in cands if r.district in dset]
            if f.room_types:
                rtset = set(f.room_types)
                cands = [r for r in cands if r.room_type in rtset]
            if f.keywords:
                nk = norm(f.keywords)
                cands = [r for r in cands if nk in norm(f"{r.title or ''} {r.address or ''} {r.street or ''} {r.description or ''}")]
            if f.amenities:
                req = set(f.amenities)
                cands = [r for r in cands if req <= (set(r.amenities or []) | set(find_amenities(f"{r.title or ''}. {r.description or ''}")))]
    else:
        cands = _load_listings_by_es_ids(db, ids, f) if ids is not None else _sql_candidates(db, f)

    if school and f.max_distance_km:
        cands = [l for l in cands if l.lat and haversine_km(l.lat, l.lng, school.lat, school.lng) <= f.max_distance_km]
    if f.max_people:
        cands = [l for l in cands if not l.max_people or l.max_people >= f.max_people]
    if f.has_phone:
        cands = [l for l in cands if bool(l.contact_phone)]
    if f.has_zalo:
        cands = [l for l in cands if bool(l.has_zalo)]

    hidden = [l for l in cands if f.hide_high_risk and l.risk_level == "high"]
    visible = [l for l in cands if not (f.hide_high_risk and l.risk_level == "high")]
    stats = district_stats(db)
    scored = [(l, match(l, f, school, stats)) for l in visible]

    if f.sort == "price_asc":
        scored.sort(key=lambda x: (x[0].price, -(x[0].posted_at.timestamp() if x[0].posted_at else 0.0)))
    elif f.sort == "price_desc":
        scored.sort(key=lambda x: (-x[0].price, -(x[0].posted_at.timestamp() if x[0].posted_at else 0.0)))
    elif f.sort == "newest":
        scored.sort(key=lambda x: (x[0].posted_at, x[1]["score"], -x[0].price), reverse=True)
    elif f.sort == "distance":
        scored.sort(
            key=lambda x: (
                x[1]["distance_km"] if x[1]["distance_km"] is not None else 99,
                -(x[0].posted_at.timestamp() if x[0].posted_at else 0.0),
            )
        )
    else:
        scored.sort(
            key=lambda x: (
                x[1]["score"],
                x[0].posted_at.timestamp() if x[0].posted_at else 0.0,
                -x[0].price,
            ),
            reverse=True,
        )

    ids_all = [l.id for l, _ in scored]
    source_names: set[str] = set()
    if include_meta and ids_all:
        if pg_sources_by_lid is not None:
            for lid in ids_all:
                source_names.update(pg_sources_by_lid.get(lid, ()))
        elif len(ids_all) <= 500:
            source_names = {
                s
                for (s,) in db.execute(
                    text(f"SELECT DISTINCT source_name FROM listing_sources WHERE listing_id IN ({_int_csv(ids_all)})")
                ).all()
            }
        else:
            ids_set = set(ids_all)
            rows = (
                db.query(ListingSource.listing_id, ListingSource.source_name)
                .join(Listing, Listing.id == ListingSource.listing_id)
                .filter(Listing.status == "active")
                .all()
            )
            source_names = {sname for lid, sname in rows if lid in ids_set}
    start = (page - 1) * page_size
    out = {
        "engine": engine,
        "total": len(scored),
        "page": page,
        "pages": max(1, -(-len(scored) // page_size)),
        "hidden_risky": len(hidden),
        "merged_duplicates": sum(max(0, l.source_count - 1) for l, _ in scored),
        "source_count": len(source_names),
        "items": [card(l, m, stats) for l, m in scored[start : start + page_size]],
        "pins": [{"id": l.id, "lat": l.lat, "lng": l.lng, "price": l.price} for l, _ in scored[:200] if l.lat] if include_meta else [],
        "school": {"id": school.id, "name": school.short_name, "lat": school.lat, "lng": school.lng} if school else None,
    }
    if cache_key is not None:
        if len(_SEARCH_RESULT_CACHE) >= 128:
            _SEARCH_RESULT_CACHE.clear()
        _SEARCH_RESULT_CACHE[cache_key] = (time.monotonic(), out)
    _LAST_SEARCH_LATENCY_S = max(0.001, round(time.monotonic() - t0, 3))
    return out


def _matches_memory_tier(l: Listing, tf: SearchFilters, school: School | None) -> bool:
    if tf.budget_min and l.price < tf.budget_min:
        return False
    if tf.budget_max and l.price > tf.budget_max:
        return False
    if tf.area_min and (not l.area or l.area < tf.area_min):
        return False
    if tf.districts and l.district not in tf.districts:
        return False
    if tf.room_types and l.room_type not in tf.room_types:
        return False
    if tf.max_people and l.max_people and l.max_people < tf.max_people:
        return False
    if tf.has_phone and not l.contact_phone:
        return False
    if tf.has_zalo and not l.has_zalo:
        return False
    if school and tf.max_distance_km:
        if not l.lat or not l.lng or haversine_km(l.lat, l.lng, school.lat, school.lng) > tf.max_distance_km:
            return False
    if tf.amenities:
        if not (set(tf.amenities) <= set(l.amenities or [])):
            return False
    return True


def collect_progressive_cards(
    db: Session,
    base_filters: SearchFilters,
    limit: int = 12,
    exclude_ids: set[int] | None = None,
) -> tuple[list[dict], int]:
    """Gom đủ số lượng phòng hiển thị bằng cách nới dần bộ lọc cứng khi hồ sơ quá hẹp,
    vẫn chấm điểm phù hợp trên hồ sơ gốc và ưu tiên sắp xếp theo chế độ đã chọn (mặc định: mới nhất -> cũ)."""
    is_pg = getattr(getattr(db.get_bind(), "dialect", None), "name", "") == "postgresql"
    rows = _get_pg_active_snapshot()[0] if is_pg else db.query(Listing).filter(Listing.status == "active").all()
    excluded = exclude_ids or set()
    safe_rows = [
        r
        for r in rows
        if r.id not in excluded and not (base_filters.hide_high_risk and r.risk_level == "high")
    ]
    if not safe_rows:
        return [], 0

    all_schools = get_schools_cached(db)
    school = next((s for s in all_schools if s.id == base_filters.school_id), None) if base_filters.school_id else None
    stats = district_stats(db)

    tiers: list[SearchFilters] = [
        base_filters,
        SearchFilters(
            school_id=base_filters.school_id,
            max_distance_km=max(5.0, float(base_filters.max_distance_km or 3.0) * 2.5) if base_filters.school_id else None,
            districts=base_filters.districts,
            budget_min=int(base_filters.budget_min * 0.8) if base_filters.budget_min else None,
            budget_max=int(base_filters.budget_max * 1.2) if base_filters.budget_max else None,
            hide_high_risk=base_filters.hide_high_risk,
            sort=base_filters.sort,
        ),
        SearchFilters(
            school_id=base_filters.school_id,
            max_distance_km=8.0 if base_filters.school_id else None,
            hide_high_risk=base_filters.hide_high_risk,
            sort=base_filters.sort,
        ),
        SearchFilters(hide_high_risk=base_filters.hide_high_risk, sort=base_filters.sort),
    ]

    pool: list[Listing] = []
    seen_ids: set[int] = set()
    for tf in tiers:
        for r in safe_rows:
            if r.id not in seen_ids and _matches_memory_tier(r, tf, school):
                seen_ids.add(r.id)
                pool.append(r)
        if len(pool) >= limit:
            break

    scored = [(l, match(l, base_filters, school, stats)) for l in pool]
    if base_filters.sort == "price_asc":
        scored.sort(key=lambda x: (x[0].price, -(x[0].posted_at.timestamp() if x[0].posted_at else 0.0)))
    elif base_filters.sort == "price_desc":
        scored.sort(key=lambda x: (-x[0].price, -(x[0].posted_at.timestamp() if x[0].posted_at else 0.0)))
    elif base_filters.sort == "distance":
        scored.sort(
            key=lambda x: (
                x[1]["distance_km"] if x[1]["distance_km"] is not None else 99,
                -(x[0].posted_at.timestamp() if x[0].posted_at else 0.0),
            )
        )
    elif base_filters.sort == "match":
        scored.sort(
            key=lambda x: (
                x[1]["score"],
                x[0].posted_at.timestamp() if x[0].posted_at else 0.0,
                -x[0].price,
            ),
            reverse=True,
        )
    else:
        scored.sort(key=lambda x: (x[0].posted_at, x[1]["score"], -x[0].price), reverse=True)

    return [card(l, m, stats) for l, m in scored[:limit]], len(pool)
