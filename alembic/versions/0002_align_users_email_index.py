"""Align users.email index with SQLAlchemy unique constraint.

Revision ID: 0002_align_users_email_index
Revises: 0001_initial_schema
Create Date: 2026-12-13 01:40:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0002_align_users_email_index"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_users_email", table_name="users")


def downgrade() -> None:
    op.create_index("ix_users_email", "users", ["email"])
