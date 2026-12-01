"""Adventures (uploaded PDFs) and their parsed outline

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "adventures",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("campaign_id", sa.Integer, sa.ForeignKey("campaigns.id", ondelete="CASCADE"), index=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("filename", sa.String(300), nullable=False),
        sa.Column("pages", sa.Integer, default=0),
        sa.Column("status", sa.String(20), default="queued"),
        sa.Column("progress", sa.Float, default=0.0),
        sa.Column("message", sa.String(300), default=""),
        sa.Column("used_llm", sa.Boolean, default=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "adventure_nodes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("adventure_id", sa.Integer, sa.ForeignKey("adventures.id", ondelete="CASCADE"), index=True),
        sa.Column("parent_id", sa.Integer, nullable=True),
        sa.Column("ord", sa.Integer, default=0),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("body", sa.Text, default=""),
        sa.Column("page_start", sa.Integer, default=1),
        sa.Column("page_end", sa.Integer, default=1),
        sa.Column("data", sa.JSON, default=dict),
        sa.Column("source", sa.String(20), default="layout"),
    )


def downgrade() -> None:
    op.drop_table("adventure_nodes")
    op.drop_table("adventures")
