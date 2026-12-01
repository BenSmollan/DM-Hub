"""SRD reference entries with full-text search

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE srd_entries (
            id INTEGER PRIMARY KEY,
            version VARCHAR(4) NOT NULL,
            kind VARCHAR(20) NOT NULL,
            key VARCHAR(120) NOT NULL,
            name VARCHAR(200) NOT NULL,
            body TEXT NOT NULL,
            data JSON NOT NULL
        )""")
    op.execute("CREATE INDEX ix_srd_kind_key ON srd_entries(kind, key)")
    op.execute("CREATE INDEX ix_srd_name ON srd_entries(lower(name))")
    op.execute("CREATE VIRTUAL TABLE srd_fts USING fts5(name, body, content='srd_entries', content_rowid='id', "
               "tokenize='porter unicode61')")


def downgrade() -> None:
    op.execute("DROP TABLE srd_fts")
    op.execute("DROP TABLE srd_entries")
