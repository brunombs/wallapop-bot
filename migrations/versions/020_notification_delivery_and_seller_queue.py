"""Estados de entrega da notificacao e fila de enriquecimento do vendedor.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 020
Revises: 019
"""
import sqlalchemy as sa
from alembic import op

revision = "020"
down_revision = "019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notifications") as batch:
        batch.add_column(sa.Column("seller_deadline_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("seller_next_attempt_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("seller_attempts", sa.Integer(), nullable=False,
                                   server_default="0"))
        batch.add_column(sa.Column("seller_error_kind", sa.String(32), nullable=True))
        batch.add_column(sa.Column("telegram_message_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("notifications") as batch:
        batch.drop_column("telegram_message_id")
        batch.drop_column("seller_error_kind")
        batch.drop_column("seller_attempts")
        batch.drop_column("seller_next_attempt_at")
        batch.drop_column("seller_deadline_at")
