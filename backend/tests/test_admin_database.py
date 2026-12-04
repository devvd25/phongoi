import os

os.environ["DATABASE_URL"] = "sqlite:///./test_phongoi.db"
os.environ["LLM_PROVIDER"] = "none"

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

from app import seed  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    seed.run()
    return TestClient(app)


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_admin_database_endpoint_requires_admin_and_returns_full_breakdown(client: TestClient):
    # Anonymous & student cannot access admin database overview
    assert client.get("/api/admin/database").status_code == 401
    stu_headers = _login_headers(client, "sinhvien@phongoi.vn", "Sinhvien@2026")
    assert client.get("/api/admin/database", headers=stu_headers).status_code == 403

    adm_headers = _login_headers(client, "admin@phongoi.vn", "Admin@2026")
    resp = client.get("/api/admin/database", headers=adm_headers)
    assert resp.status_code == 200
    data = resp.json()

    assert data["engine"]["kind"] in ("sqlite", "postgresql")
    assert data["engine"]["database_name"]
    assert data["storage"]["db_size_bytes"] > 0
    assert data["storage"]["target_bytes"] == 5 * 1024 * 1024 * 1024
    assert 0 <= data["storage"]["target_pct"] <= 100

    assert data["listings_summary"]["total"] > 0
    assert data["listings_summary"]["active"] > 0
    assert data["crawler_summary"]["sources_total"] == 102
    assert data["crawler_summary"]["website_sources"] == 64
    assert data["crawler_summary"]["fb_group_sources"] == 38

    table_map = {t["name"]: t for t in data["tables"]}
    assert "listings" in table_map
    assert "crawl_sources" in table_map
    assert "listing_media_blobs" in table_map
    assert table_map["crawl_sources"]["row_count"] == 102
    assert table_map["listings"]["row_count"] == data["listings_summary"]["total"]
    assert all(t["share_pct"] >= 0 for t in data["tables"])


def test_admin_database_maintenance_endpoint(client: TestClient):
    stu_headers = _login_headers(client, "sinhvien@phongoi.vn", "Sinhvien@2026")
    assert client.post("/api/admin/database/maintenance", headers=stu_headers).status_code == 403

    adm_headers = _login_headers(client, "admin@phongoi.vn", "Admin@2026")
    resp = client.post("/api/admin/database/maintenance", headers=adm_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert "archived" in body
    assert "reaped" in body


def test_postgres_storage_metrics_falls_back_cleanly_on_tidb_cloud():
    from app import db_stats

    class _FakeScalarResult:
        def __init__(self, val):
            self._val = val

        def scalar(self):
            return self._val

        def mappings(self):
            return self._val if isinstance(self._val, list) else []

    class _FakeTiDbSession:
        def __init__(self):
            self.rolled_back = 0

        def rollback(self):
            self.rolled_back += 1

        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "server_version" in sql:
                return _FakeScalarResult("17.0")
            if "current_database()" in sql and "pg_database_size" not in sql:
                return _FakeScalarResult("phongoi")
            if "pg_database_size" in sql:
                return _FakeScalarResult(None)
            if "pg_indexes_size" in sql:
                raise RuntimeError("function pg_indexes_size(oid) does not exist")
            if "octet_length(data)" in sql:
                return _FakeScalarResult(1234567)
            if "octet_length(raw_html_or_json)" in sql:
                return _FakeScalarResult(89012)
            return _FakeScalarResult(0)

    fake_db = _FakeTiDbSession()
    info, sizes = db_stats._postgres_storage_metrics(
        fake_db,
        ["listings", "listing_media_blobs", "crawl_raw_snapshots"],
        {"listings": 100, "listing_media_blobs": 10, "crawl_raw_snapshots": 2},
    )
    assert fake_db.rolled_back >= 1
    assert info["engine"]["kind"] == "postgresql"
    assert info["engine"]["database_name"] == "phongoi"
    assert info["db_size_bytes"] >= 1234567 + 89012
    assert sizes["listing_media_blobs"]["data_bytes"] >= 1234567
    assert sizes["crawl_raw_snapshots"]["data_bytes"] >= 89012
    assert sizes["listings"]["total_bytes"] > 0


def test_safe_table_stats_chunks_when_tidb_hits_memory_limit():
    from app import db_stats

    class _FakeScalarResult:
        def __init__(self, row):
            self._row = row

        def one(self):
            return self._row

        def scalar(self):
            return self._row[0] if isinstance(self._row, tuple) else self._row

    class _FakeChunkedTiDbSession:
        def __init__(self):
            self.rolled_back = 0

        def rollback(self):
            self.rolled_back += 1

        def execute(self, stmt, params=None):
            import re

            sql = str(stmt)
            m = re.search(r"WHERE id > (\d+) AND id <= (\d+)", sql)
            if m:
                hi = int(m.group(2))
                if hi <= 400:
                    return _FakeScalarResult((400, 400_000))
                if hi <= 800:
                    return _FakeScalarResult((120, 120_000))
                return _FakeScalarResult((0, 0))
            if 'FROM "listing_media_blobs"' in sql:
                raise RuntimeError("transaction memory limit exceeded")
            return _FakeScalarResult((0, 0))

    fake_db = _FakeChunkedTiDbSession()
    cnt, total_bytes = db_stats._safe_table_counts_and_bytes(fake_db, "listing_media_blobs", "size_bytes")
    assert fake_db.rolled_back >= 1
    assert cnt == 520
    assert total_bytes == 520_000



