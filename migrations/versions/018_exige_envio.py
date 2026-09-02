"""searches ganha `exige_envio`: a trava do envio passa a ser da BUSCA

`enfileirar_analise` so enfileirava anuncio com `shipping is True`. Para
eletronico isso e certo por dois motivos: o envio e a compra protegida do
Wallapop (o dinheiro so libera na entrega) e a trava poupa o orcamento de
requisicao de DETALHE, que e o recurso escasso de verdade.

Para CARRO a mesma trava e absurda: nenhum carro tem envio no Wallapop. Medido
em 02/09/2026 na producao: a busca sensor de BMW rodou dias, ligou 171 anuncios
e produziu ZERO analises. Sem analise nao ha chave nem nota, e o portao devolve
"sem busca, anuncio ou analise" — a busca coletava para o vazio, em silencio.

O padrao `True` E o comportamento de hoje, de proposito: toda busca existente
continua exigindo envio, e so quem for marcado explicitamente passa a aceitar
anuncio sem ele.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 018
Revises: 017
"""
import sqlalchemy as sa
from alembic import op

revision = "018"
down_revision = "017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("exige_envio", sa.Boolean(),
                                   nullable=False, server_default=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("exige_envio")
