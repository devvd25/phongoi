"""TDD regression tests for TiDB query caching in db_stats, search, and home."""

from app import db_stats
from app.db import SessionLocal


def test_safe_table_counts_and_bytes_populates_cache_on_direct_query():
    db_stats._LARGE_TABLE_CACHE.clear()
    with SessionLocal() as db:
        cnt1, bytes1 = db_stats._safe_table_counts_and_bytes(db, "listings", "price", min_cache_rows=1)
        assert cnt1 > 0
        # Previously returned early on line 90 BEFORE populating _LARGE_TABLE_CACHE!
        assert len(db_stats._LARGE_TABLE_CACHE) >= 1
        cnt2, bytes2 = db_stats._safe_table_counts_and_bytes(db, "listings", "price", min_cache_rows=1)
        assert (cnt2, bytes2) == (cnt1, bytes1)


def test_search_cache_invalidation_clears_cached_snapshots():
    from app import search

    search._SEARCH_RESULT_CACHE["dummy"] = (9999999999.0, {"total": 1})
    search.invalidate_search_cache()
    assert search._SEARCH_RESULT_CACHE == {}
