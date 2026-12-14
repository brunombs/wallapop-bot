"""Keep Portuguese on instances that predate the language setting

Revision ID: 038
Revises: 037
"""
from alembic import op

revision = "038"
down_revision = "037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The default language is Spanish. A database that already has data belongs
    # to someone who was reading Portuguese; a new one is left unset.
    op.execute(
        """
        INSERT INTO settings (key, value)
        SELECT 'idioma', 'pt-BR'
        WHERE EXISTS (SELECT 1 FROM searches) OR EXISTS (SELECT 1 FROM notifications)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value WHERE settings.value = ''
        """
    )


def downgrade() -> None:
    # The row is indistinguishable from a choice made in the panel.
    pass
