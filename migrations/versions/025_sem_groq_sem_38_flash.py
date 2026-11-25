"""Tira o Groq do banco e o 3.8 Flash e o Gemma das cadeias gravadas pelo painel

Decisao de 25/11/2026, medida pela tabela ai_uso (nivel gratuito):
- Groq: 18 de 46 respostas fora do formato; cada uma queimava a tentativa do
  anuncio. O codigo do Groq saiu junto; aqui saem a chave e os ajustes dele
  gravados em `settings`.
- gemini-3.8-flash (juiz): 0 respostas em 20 chamadas (HTTP 503 e timeout),
  com a cota do dia cobrada.
- gemma-4-31b-it (analise): 5 respostas em 47 chamadas.

As cadeias do painel vencem o padrao do codigo, entao sem esta revisao o banco
de producao continuaria chamando o 3.8 Flash. So sai o item do modelo; o resto
da cadeia fica na ordem que o dono gravou. Cadeia que ficar vazia e apagada
(volta a valer o padrao).

Downgrade nao devolve nada: a chave apagada nao tem como voltar.

Revision ID: 025
Revises: 024
"""
import sqlalchemy as sa
from alembic import op

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None

_SAEM = {
    "gemini_confirm_models": ("gemini-3.8-flash",),
    "gemini_analyze_models": ("gemma-4-31b-it",),
}


def _sem_modelos(cadeia: str, nomes: tuple[str, ...]) -> str:
    itens = [item.strip() for item in cadeia.split(",") if item.strip()]
    return ",".join(item for item in itens
                    if item.split(":", 1)[0].strip() not in nomes)


def upgrade() -> None:
    con = op.get_bind()
    con.execute(sa.text("DELETE FROM settings WHERE key LIKE 'groq\\_%' ESCAPE '\\'"))
    for chave, nomes in _SAEM.items():
        valor = con.execute(sa.text("SELECT value FROM settings WHERE key = :k"),
                            {"k": chave}).scalar()
        if valor is None or not valor.strip():
            continue
        novo = _sem_modelos(valor, nomes)
        if novo == valor:
            continue
        if novo:
            con.execute(sa.text("UPDATE settings SET value = :v WHERE key = :k"),
                        {"v": novo, "k": chave})
        else:
            con.execute(sa.text("DELETE FROM settings WHERE key = :k"),
                        {"k": chave})


def downgrade() -> None:
    pass
