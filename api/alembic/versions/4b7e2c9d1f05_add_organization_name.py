"""add organizations.name

Revision ID: 4b7e2c9d1f05
Revises: 9c1f4d2e8a30
Create Date: 2026-11-01 00:30:00.000000

The organisation switcher needs a human label. ``organizations`` has never had
one — the row carried only a provider id — so the switcher would otherwise show
opaque identifiers. Nullable: existing rows keep working and are labelled by
their provider id until someone renames them.
"""

from alembic import op
import sqlalchemy as sa

revision = "4b7e2c9d1f05"
down_revision = "9c1f4d2e8a30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("organizations", sa.Column("name", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("organizations", "name")
