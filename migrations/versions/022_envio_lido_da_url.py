"""searches perde `exige_envio`: a trava do envio passa a ser lida da URL

O `shipping=true` que o site do Wallapop poe na URL nao filtra nada na API:
medido ao vivo em 22/11/2026, 32 itens e 23 com envio, igual a sem filtro. O
filtro de verdade e `is_shippable=true` (23 de 23). As buscas com `shipping`
recebiam 25 a 45% de anuncio sem envio.

Daqui em diante a regra mora nos parametros da busca: `is_shippable=true` =
exige envio (`Search.exige_envio`, propriedade lida de `api_params`). Esta
revisao converte os parametros gravados e apaga a coluna:

- `shipping` vira `is_shippable` (o mesmo que `app/wallapop/urlmap.py` faz);
- busca que exigia envio sem filtro nenhum nos parametros ganha
  `is_shippable`, para o comportamento de hoje nao mudar;
- busca que dispensava envio perde `is_shippable`, pelo mesmo motivo.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 022
Revises: 021
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "022"
down_revision = "021"
branch_labels = None
depends_on = None


def _params(bruto) -> dict:
    try:
        dados = json.loads(bruto or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def upgrade() -> None:
    con = op.get_bind()
    for search_id, bruto, exige in con.execute(sa.text(
            "SELECT id, api_params, exige_envio FROM searches")).all():
        params = _params(bruto)
        params.pop("shipping", None)
        if exige:
            params["is_shippable"] = "true"
        else:
            params.pop("is_shippable", None)
        con.execute(sa.text("UPDATE searches SET api_params = :p WHERE id = :i"),
                    {"p": json.dumps(params, ensure_ascii=False), "i": search_id})
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("exige_envio")


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("exige_envio", sa.Boolean(),
                                   nullable=False, server_default=sa.true()))
    op.execute("UPDATE searches SET exige_envio = "
               "coalesce(json_extract(api_params, '$.is_shippable'), '') = 'true'")
