"""Keep each transcript line's voice print, so correcting any line (even after a restart) teaches the voice

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("transcript_lines") as b:
        b.add_column(sa.Column("embedding", sa.LargeBinary, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("transcript_lines") as b:
        b.drop_column("embedding")
