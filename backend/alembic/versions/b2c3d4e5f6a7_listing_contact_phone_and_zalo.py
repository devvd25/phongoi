"""listing contact phone and zalo fields

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-04 18:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("listings", sa.Column("contact_phone", sa.String(length=20), nullable=True))
    op.add_column("listings", sa.Column("contact_name", sa.String(length=120), nullable=True))
    op.add_column("listings", sa.Column("has_zalo", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("listings", sa.Column("zalo_status", sa.String(length=20), nullable=False, server_default="none"))
    op.add_column("listings", sa.Column("zalo_url", sa.String(length=255), nullable=True))
    op.create_index("ix_listings_contact_phone", "listings", ["contact_phone"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_listings_contact_phone", table_name="listings")
    op.drop_column("listings", "zalo_url")
    op.drop_column("listings", "zalo_status")
    op.drop_column("listings", "has_zalo")
    op.drop_column("listings", "contact_name")
    op.drop_column("listings", "contact_phone")
