"""auto_vacuum incremental: o arquivo do banco passa a poder encolher

T1.18 (retencao, ADR 0034 adaptado a SQLite). Nao mexe em nenhuma tabela: a
revisao existe para trocar uma propriedade do ARQUIVO.

O PROBLEMA. No SQLite o `DELETE` manda a pagina para a lista livre do proprio
arquivo, e o arquivo nao encolhe. Sem `auto_vacuum` ligado, a purga da
retencao apagaria gigabytes de acervo e o `du` continuaria mostrando o mesmo
numero, o teto continuaria vendo o banco cheio, e a unica saida seria um
`VACUUM` completo (que reescreve o banco inteiro e exige o dobro do tamanho
livre em disco). Com `INCREMENTAL`, cada purga chama
`PRAGMA incremental_vacuum` e devolve as paginas ao sistema na hora
(app/db.devolver_paginas).

POR QUE PRECISA DE UMA REVISAO, e nao so do pragma em app/db.py: o valor de
`auto_vacuum` faz parte do CABECALHO do banco e so pode ser trocado enquanto
ele nao tem pagina nenhuma. Em banco novo, o pragma de `make_engine` resolve;
em banco que ja existe (o da VPS), a troca so vale depois de um `VACUUM`, e e
ele que esta aqui.

O CUSTO DO VACUUM. Hoje ele e barato porque o banco de producao ainda e
pequeno e esta revisao roda uma vez so. Num banco grande, `VACUUM` reescreve o
arquivo inteiro e precisa de espaco livre equivalente ao tamanho do banco;
quem rodar esta revisao tarde, num banco de gigabytes, deve contar com alguns
minutos de indisponibilidade e conferir o disco antes.

O `VACUUM` nao roda dentro de transacao, entao a conexao e commitada antes.
Commitar aqui e seguro: as revisoes anteriores ja terminaram, e o Alembic
carimba a versao depois.

Revision ID: 010
Revises: 009
"""
from __future__ import annotations

from alembic import op

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "sqlite":
        return
    bruta = conn.connection
    # Fecha a transacao aberta pelas revisoes anteriores: o VACUUM recusa
    # rodar dentro de uma, e o commit aqui so consolida o que ja passou.
    bruta.commit()
    cur = bruta.cursor()
    try:
        cur.execute("PRAGMA auto_vacuum=INCREMENTAL")
        cur.execute("VACUUM")
    finally:
        cur.close()


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "sqlite":
        return
    bruta = conn.connection
    bruta.commit()
    cur = bruta.cursor()
    try:
        cur.execute("PRAGMA auto_vacuum=NONE")
        cur.execute("VACUUM")
    finally:
        cur.close()
