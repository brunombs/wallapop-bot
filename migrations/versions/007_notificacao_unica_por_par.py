"""notificacao_unica_por_par: indice unico (listing_id, search_id) em notifications

Porte de reaberturas.py da OLX (T1.16): a queda de preco realerta reutilizando
A MESMA linha de Notification por par (anuncio, busca), nunca duplicando. O
indice unico e a trava estrutural desse anti-spam, no banco, e nao so na
politica: sem ele, app.telegram.enqueue_alert poderia inserir uma segunda
linha para o mesmo par se algum caminho novo esquecesse de checar a
existente primeiro.

`search_id` ja vem preenchido de forma confiavel desde a associacao N:N
(migracao 003) para toda linha nova; so as linhas antigas (anteriores aquela
migracao) e os avisos de ops (sem busca) tem `search_id` nulo, e o SQLite
trata NULL como distinto em toda comparacao de indice unico, entao essas
linhas nunca colidem entre si nem com as demais.

DEDUP DEFENSIVO antes do indice (regra do projeto desde a T0.1: migracao tem
que ser correta contra banco POPULADO, nao so contra banco vazio). O codigo
anterior a T1.16 produzia pares duplicados de verdade: o caminho antigo de
queda de preco reenfileirava uma NOVA `Analysis` a cada ciclo acima do
limiar, e o `enqueue_alert` de entao inseria cego, sem checar se o par
(anuncio, busca) ja tinha uma linha "sent" num preco diferente. Cria-se o
indice unico direto numa base assim e o `CREATE UNIQUE INDEX` falha.

O DELETE abaixo so mexe em linhas com `listing_id` E `search_id` NAO nulos: e
so ai que o indice unico pode colidir. Isso importa porque `GROUP BY` e
`UNIQUE INDEX` tratam NULL de jeitos OPOSTOS no SQLite (e no SQL padrao) -
`UNIQUE INDEX` trata cada NULL como distinto de qualquer outro (nunca colide),
mas `GROUP BY` trata todos os NULL como o MESMO grupo. Um dedup ingenuo por
`GROUP BY listing_id, search_id` sem este filtro juntaria TODAS as linhas
antigas (search_id nulo) e TODOS os avisos de ops (listing_id nulo) num
grupo so e apagaria quase tudo, quando nenhuma delas jamais colidiria no
indice. Dentro dos pares realmente not-null, fica a linha de id mais alto
(a mais nova), que e a que carrega o status/texto mais recente.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 007
Revises: 006
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text(
        "delete from notifications "
        "where listing_id is not null and search_id is not null "
        "and id not in ("
        "  select max(id) from notifications "
        "  where listing_id is not null and search_id is not null "
        "  group by listing_id, search_id"
        ")"))
    op.create_index("ix_notifications_listing_search", "notifications",
                    ["listing_id", "search_id"], unique=True)


def downgrade() -> None:
    # O dedup e destrutivo por natureza (apaga linha de verdade): nao ha como
    # devolver a duplicata perdida na volta. So o indice desfaz.
    op.drop_index("ix_notifications_listing_search", table_name="notifications")
