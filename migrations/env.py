"""Ambiente do Alembic. O engine vem de app/migrate.py via config.attributes."""

from __future__ import annotations

from alembic import context

config = context.config

# Revisao nunca importa app.models (ela e fotografia, nao referencia viva),
# entao nao ha metadata alvo aqui: autogenerate fica a cargo de quem escreve
# a revisao, conferido pelo teste de convergencia em tests/test_migrate.py.
target_metadata = None


def _engine():
    engine = config.attributes.get("engine")
    if engine is None:
        raise RuntimeError(
            "Alembic precisa do engine em config.attributes['engine'] "
            "(use app.migrate.run_migrations)"
        )
    return engine


def run_migrations_offline() -> None:
    """Gera o SQL sem conectar, usando apenas a URL do engine."""
    context.configure(
        url=str(_engine().url),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _pragma_foreign_keys(connection, ligado: bool) -> None:
    """Liga ou desliga a checagem de FK na conexao crua do DBAPI.

    Emitido pelo cursor do DBAPI de proposito: o pragma e no-op dentro de
    transacao (por isso nao adianta um op.execute na revisao) e passar pela
    Connection do SQLAlchemy abriria a transacao implicita antes da hora.
    """
    if connection.dialect.name != "sqlite":
        return
    cur = connection.connection.cursor()
    cur.execute(f"PRAGMA foreign_keys={'ON' if ligado else 'OFF'}")
    cur.close()


def run_migrations_online() -> None:
    """Aplica as revisoes na conexao do engine recebido."""
    with _engine().connect() as connection:
        # A conexao e nossa (aberta aqui a partir do engine), entao desligar a
        # FK nao vaza para o resto do processo: app/db.py religa o pragma em
        # cada conexao nova. Sem isso, o batch_alter_table (que recria a tabela:
        # cria a temporaria, copia, DROP da original, renomeia) falha no DROP de
        # qualquer tabela referenciada por outra, e o rollback ainda deixa a
        # _alembic_tmp_* para tras, travando as tentativas seguintes.
        _pragma_foreign_keys(connection, False)
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,  # SQLite nao tem ALTER completo
        )
        try:
            with context.begin_transaction():
                context.run_migrations()
        finally:
            _pragma_foreign_keys(connection, True)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
