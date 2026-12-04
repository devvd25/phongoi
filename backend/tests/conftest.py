"""Shared pytest fixtures to ensure deterministic seeded state on SQLite test DB."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_phongoi.db")
os.environ.setdefault("LLM_PROVIDER", "none")

import pytest  # noqa: E402

from app import seed  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _ensure_seeded_test_db():
    seed.run()

