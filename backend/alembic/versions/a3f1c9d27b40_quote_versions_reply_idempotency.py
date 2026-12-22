"""quote versions, per-mailbox message ids, capture retries, run leases

Revision ID: a3f1c9d27b40
Revises: 7fb7dff8ea18
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a3f1c9d27b40"
down_revision: Union[str, None] = "7fb7dff8ea18"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- inbound messages: idempotency key per mailbox, headers for matching ---
    op.add_column("inbound_messages", sa.Column("mailbox", sa.String(length=320), nullable=True))
    op.add_column("inbound_messages", sa.Column("rfc822_message_id", sa.Text(), nullable=True))
    op.add_column("inbound_messages", sa.Column("match_method", sa.String(length=24), nullable=True))
    op.add_column("inbound_messages", sa.Column("kind", sa.String(length=16), server_default="reply", nullable=False))
    op.execute("UPDATE inbound_messages m SET mailbox = r.user_id FROM rfqs r WHERE r.id = m.rfq_id")
    op.alter_column("inbound_messages", "mailbox", nullable=False)
    op.drop_constraint("inbound_messages_gmail_message_id_key", "inbound_messages", type_="unique")
    op.create_unique_constraint("uq_inbound_mailbox_message", "inbound_messages", ["mailbox", "gmail_message_id"])

    op.add_column("follow_ups", sa.Column("rfc822_message_id", sa.Text(), nullable=True))

    # --- quotes: number each vendor's existing quotes oldest to newest; the newest becomes the latest ---
    op.add_column("quotes", sa.Column("vendor_key", sa.String(length=320), nullable=True))
    op.add_column("quotes", sa.Column("version", sa.Integer(), nullable=True))
    op.add_column("quotes", sa.Column("is_latest", sa.Boolean(), nullable=True))
    op.execute("UPDATE quotes SET vendor_key = COALESCE(vendor_id, 'unmatched:' || id)")
    op.execute(
        """
        UPDATE quotes q SET version = n.version, is_latest = (n.from_end = 1)
        FROM (
            SELECT id,
                   row_number() OVER (PARTITION BY rfq_id, vendor_key ORDER BY created_at, id) AS version,
                   row_number() OVER (PARTITION BY rfq_id, vendor_key ORDER BY created_at DESC, id DESC) AS from_end
            FROM quotes
        ) n
        WHERE n.id = q.id
        """
    )
    for column in ("vendor_key", "version", "is_latest"):
        op.alter_column("quotes", column, nullable=False)
    op.create_unique_constraint("uq_quote_version", "quotes", ["rfq_id", "vendor_key", "version"])
    op.create_index("uq_quote_latest", "quotes", ["rfq_id", "vendor_key"], unique=True,
                    postgresql_where=sa.text("is_latest"))

    op.create_table(
        "capture_failures",
        sa.Column("mailbox", sa.String(length=320), nullable=False),
        sa.Column("gmail_message_id", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("mailbox", "gmail_message_id"),
    )
    op.create_table(
        "rfq_run_leases",
        sa.Column("rfq_id", sa.String(length=32), nullable=False),
        sa.Column("token", sa.String(length=36), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["rfq_id"], ["rfqs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("rfq_id"),
    )


def downgrade() -> None:
    op.drop_table("rfq_run_leases")
    op.drop_table("capture_failures")
    op.drop_index("uq_quote_latest", table_name="quotes", postgresql_where=sa.text("is_latest"))
    op.drop_constraint("uq_quote_version", "quotes", type_="unique")
    for column in ("is_latest", "version", "vendor_key"):
        op.drop_column("quotes", column)
    op.drop_column("follow_ups", "rfc822_message_id")
    op.drop_constraint("uq_inbound_mailbox_message", "inbound_messages", type_="unique")
    op.create_unique_constraint("inbound_messages_gmail_message_id_key", "inbound_messages", ["gmail_message_id"])
    for column in ("kind", "match_method", "rfc822_message_id", "mailbox"):
        op.drop_column("inbound_messages", column)
