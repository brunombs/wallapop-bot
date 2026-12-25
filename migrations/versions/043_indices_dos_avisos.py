"""Indexes for reading the sent alerts by date

The sent tab and the menu counter read every sent alert. `(status, sent_at, id)`
gives them the date range and the order, and replaces the index on `status`.
The planner would also pick it for retention's per-listing check, walking all
recent alerts once per listing, so that check gets an index led by `listing_id`.

Revision ID: 043
Revises: 042
"""

from alembic import op

revision = "043"
down_revision = "042"
branch_labels = None
depends_on = None


# SQLite commits each statement here, so an interrupted upgrade runs again from
# the start and has to skip what it already did.
def upgrade() -> None:
    op.create_index(
        "ix_notifications_listing_status",
        "notifications",
        ["listing_id", "status", "sent_at"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_notifications_status_sent",
        "notifications",
        ["status", "sent_at", "id"],
        if_not_exists=True,
    )
    op.drop_index("ix_notifications_status", "notifications", if_exists=True)


def downgrade() -> None:
    op.create_index("ix_notifications_status", "notifications", ["status"], if_not_exists=True)
    op.drop_index("ix_notifications_status_sent", "notifications", if_exists=True)
    op.drop_index("ix_notifications_listing_status", "notifications", if_exists=True)
