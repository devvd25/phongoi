"""fb account groups mapping and post dedup index

Revision ID: a1b2c3d4e5f6
Revises: 9c7d8e1a2b03
Create Date: 2026-11-14 15:15:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, None] = "9c7d8e1a2b03"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "fb_account_groups",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("account_c_user", sa.String(length=40), nullable=False),
        sa.Column("group_id", sa.String(length=64), nullable=False),
        sa.Column("group_name", sa.String(length=255), nullable=False),
        sa.Column("group_url", sa.String(length=500), nullable=False),
        sa.Column("group_privacy", sa.String(length=20), nullable=False),
        sa.Column("is_rental_relevant", sa.Boolean(), nullable=False),
        sa.Column("origin_type", sa.String(length=30), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("membership_status", sa.String(length=30), nullable=False),
        sa.Column("posts_crawled_total", sa.Integer(), nullable=False),
        sa.Column("posts_new_total", sa.Integer(), nullable=False),
        sa.Column("posts_dup_id_total", sa.Integer(), nullable=False),
        sa.Column("posts_dup_content_total", sa.Integer(), nullable=False),
        sa.Column("posts_filtered_total", sa.Integer(), nullable=False),
        sa.Column("last_post_id", sa.String(length=80), nullable=True),
        sa.Column("last_new_post_at", sa.DateTime(), nullable=True),
        sa.Column("last_crawled_at", sa.DateTime(), nullable=True),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["crawl_sources.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("account_c_user", "group_id", name="uq_fb_account_group_pair"),
    )
    op.create_index("ix_fb_account_groups_account_c_user", "fb_account_groups", ["account_c_user"], unique=False)
    op.create_index("ix_fb_account_groups_group_id", "fb_account_groups", ["group_id"], unique=False)
    op.create_index("ix_fb_account_groups_source_id", "fb_account_groups", ["source_id"], unique=False)

    op.create_table(
        "fb_crawled_posts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("fb_post_id", sa.String(length=80), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("text_snippet", sa.String(length=240), nullable=False),
        sa.Column("group_id", sa.String(length=64), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("account_c_user", sa.String(length=40), nullable=True),
        sa.Column("listing_id", sa.Integer(), nullable=True),
        sa.Column("dedup_result", sa.String(length=30), nullable=False),
        sa.Column("posted_at", sa.DateTime(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["crawl_sources.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_fb_crawled_posts_fb_post_id", "fb_crawled_posts", ["fb_post_id"], unique=False)
    op.create_index("ix_fb_crawled_posts_content_hash", "fb_crawled_posts", ["content_hash"], unique=False)
    op.create_index("ix_fb_crawled_posts_group_id", "fb_crawled_posts", ["group_id"], unique=False)
    op.create_index("ix_fb_crawled_posts_source_id", "fb_crawled_posts", ["source_id"], unique=False)
    op.create_index("ix_fb_crawled_posts_account_c_user", "fb_crawled_posts", ["account_c_user"], unique=False)
    op.create_index("ix_fb_crawled_posts_listing_id", "fb_crawled_posts", ["listing_id"], unique=False)
    op.create_index("ix_fb_crawled_posts_dedup_result", "fb_crawled_posts", ["dedup_result"], unique=False)
    op.create_index("ix_fb_crawled_posts_posted_at", "fb_crawled_posts", ["posted_at"], unique=False)
    op.create_index("ix_fb_crawled_posts_first_seen_at", "fb_crawled_posts", ["first_seen_at"], unique=False)


def downgrade() -> None:
    op.drop_table("fb_crawled_posts")
    op.drop_table("fb_account_groups")

