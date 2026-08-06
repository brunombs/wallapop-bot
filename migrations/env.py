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
            "(use app.migrate.run_migrations)")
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


def run_migrations_online() -> None:
    """Aplica as revisoes na conexao do engine recebido."""
    with _engine().connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,  # SQLite nao tem ALTER completo
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
