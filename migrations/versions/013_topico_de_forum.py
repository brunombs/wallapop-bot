"""o alerta aprende a falar em topico de forum

Separar alertas por produto so tinha um caminho: um GRUPO do Telegram por
busca. Funciona, mas o custo cresce junto com o numero de buscas — cada
cadastro novo pede criar grupo, adicionar o bot, promove-lo a admin e
descobrir o chat_id na mao.

O Telegram resolve isso desde a Bot API 6.3: um supergrupo em modo FORUM se
divide em topicos, cada um com notificacao, mudo e nao-lidos proprios, dentro
de um unico chat. Do ponto de vista do bot muda um campo: o
`message_thread_id` no sendMessage/sendPhoto.

Duas colunas, pela mesma razao que o `chat_id` mora nos dois lugares:

- `searches.telegram_topic_id` e o CADASTRO ("esta busca fala neste topico").
- `notifications.topic_id` e o SNAPSHOT do destino no instante do
  enfileiramento. Sem ele, mudar o topico no painel reescreveria o destino de
  tudo o que ja esta na fila.

Sem backfill e sem default: NULL significa "fala na raiz do grupo", que e
exatamente o que toda linha existente faz hoje. Uma instalacao que nunca ligar
forum nao percebe que estas colunas existem.

O indice unico `ix_notifications_listing_search` (listing_id, search_id) fica
INTACTO de proposito. "Este anuncio ja foi avisado aqui?" nao e pergunta sobre
o topico: acrescentar o topico a chave faria toda reorganizacao do forum
devolver o acervo inteiro a fila.

Revision ID: 013
Revises: 012
Create Date: 2026-08-15
"""
import sqlalchemy as sa
from alembic import op

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("searches",
                  sa.Column("telegram_topic_id", sa.Integer(), nullable=True))
    op.add_column("notifications",
                  sa.Column("topic_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Derruba as duas colunas: os alertas voltam a sair na raiz do grupo.

    Nada de historico se perde — o que estava enfileirado continua indo para o
    mesmo CHAT, que e o destino que o dedup conhece. So a divisao interna some,
    e ela e reconstruivel pelo painel.
    """
    op.drop_column("notifications", "topic_id")
    op.drop_column("searches", "telegram_topic_id")
