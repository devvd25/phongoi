from datetime import datetime, timezone

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

_is_sqlite = settings.database_url.startswith("sqlite")
_connect_args = (
    {"check_same_thread": False}
    if _is_sqlite
    else {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3}
)
_pool_kwargs = {} if _is_sqlite else {"pool_size": 10, "max_overflow": 15, "pool_recycle": 240, "pool_pre_ping": False}
engine = create_engine(settings.database_url, connect_args=_connect_args, **_pool_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def ensure_listing_contact_columns(target_engine=engine) -> None:
    """Đảm bảo bảng listings đã tồn tại có đủ 5 cột liên hệ SĐT & Zalo."""
    insp = inspect(target_engine)
    if not insp.has_table("listings"):
        return
    existing = {col["name"] for col in insp.get_columns("listings")}
    bool_default = "0" if target_engine.dialect.name.startswith("sqlite") else "FALSE"
    ddl_specs = [
        ("contact_phone", "VARCHAR(20)"),
        ("contact_name", "VARCHAR(120)"),
        ("has_zalo", f"BOOLEAN NOT NULL DEFAULT {bool_default}"),
        ("zalo_status", "VARCHAR(20) NOT NULL DEFAULT 'none'"),
        ("zalo_url", "VARCHAR(255)"),
    ]
    missing = [(name, col_type) for name, col_type in ddl_specs if name not in existing]
    if not missing:
        return
    for name, col_type in missing:
        with target_engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE listings ADD COLUMN {name} {col_type}"))
    if any(name == "contact_phone" for name, _ in missing):
        with target_engine.begin() as conn:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_listings_contact_phone ON listings (contact_phone)"))


def utcnow() -> datetime:
    # Lưu thời gian UTC dạng naive để SQLite và PostgreSQL xử lý giống nhau.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
