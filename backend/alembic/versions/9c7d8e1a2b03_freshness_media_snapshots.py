"""freshness lifecycle, media blobs, snapshots, price history, ml corpus

Revision ID: 9c7d8e1a2b03
Revises: 8b6c5a2f4d01
Create Date: 2026-11-13 15:15:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "9c7d8e1a2b03"
down_revision: Union[str, None] = "8b6c5a2f4d01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("crawl_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("filtered_count", sa.Integer(), server_default="0", nullable=False))

    op.create_table(
        "listing_media_blobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.Integer(), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("content_type", sa.String(length=80), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_listing_media_blobs_listing_id", "listing_media_blobs", ["listing_id"], unique=False)
    op.create_index("ix_listing_media_blobs_sha256", "listing_media_blobs", ["sha256"], unique=True)

    op.create_table(
        "crawl_raw_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("raw_html_or_json", sa.LargeBinary(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("captured_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["crawl_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["source_id"], ["crawl_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_crawl_raw_snapshots_run_id", "crawl_raw_snapshots", ["run_id"], unique=False)
    op.create_index("ix_crawl_raw_snapshots_source_id", "crawl_raw_snapshots", ["source_id"], unique=False)
    op.create_index("ix_crawl_raw_snapshots_content_hash", "crawl_raw_snapshots", ["content_hash"], unique=False)
    op.create_index("ix_crawl_raw_snapshots_captured_at", "crawl_raw_snapshots", ["captured_at"], unique=False)

    op.create_table(
        "listing_price_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.Integer(), nullable=False),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("area", sa.Float(), nullable=True),
        sa.Column("source_name", sa.String(length=120), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_listing_price_history_listing_id", "listing_price_history", ["listing_id"], unique=False)
    op.create_index("ix_listing_price_history_recorded_at", "listing_price_history", ["recorded_at"], unique=False)

    op.create_table(
        "ml_training_corpus",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("label_intent", sa.String(length=40), nullable=False),
        sa.Column("extracted_json", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("source_type", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ml_training_corpus_listing_id", "ml_training_corpus", ["listing_id"], unique=False)
    op.create_index("ix_ml_training_corpus_label_intent", "ml_training_corpus", ["label_intent"], unique=False)
    op.create_index("ix_ml_training_corpus_created_at", "ml_training_corpus", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_table("ml_training_corpus")
    op.drop_table("listing_price_history")
    op.drop_table("crawl_raw_snapshots")
    op.drop_table("listing_media_blobs")
    with op.batch_alter_table("crawl_runs", schema=None) as batch_op:
        batch_op.drop_column("filtered_count")

