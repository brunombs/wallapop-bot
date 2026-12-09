"""Engine SQLite (WAL), sessoes e helpers de tempo."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

MADRID = ZoneInfo("Europe/Madrid")


def utcnow() -> datetime:
    """Agora em UTC, naive (padrao de persistencia do projeto)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def now_madrid() -> datetime:
    return datetime.now(MADRID)


def today_madrid() -> str:
    return now_madrid().strftime("%Y-%m-%d")


def make_engine(db_path: str):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        # PRIMEIRO de todos, e a ordem nao e estilo. `auto_vacuum` so pode ser
        # trocado enquanto o banco nao tem pagina nenhuma, e `journal_mode=WAL`
        # ja escreve o cabecalho: com a linha do WAL antes desta, o pragma e
        # aceito, devolve sucesso e e SILENCIOSAMENTE ignorado (medido: fica em
        # 0, "none"). Sem ele o arquivo do SQLite nunca encolhe, so cresce, e a
        # purga da retencao viraria espaco reservado que ninguem devolve ao SO.
        # Em banco que ja existe o pragma tambem e no-op: quem conserta esses e
        # a revisao 010, que roda um VACUUM depois de liga-lo.
        cur.execute("PRAGMA auto_vacuum=INCREMENTAL")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        # 15 s (era 5 s, e o `timeout: 30` do connect e sobrescrito aqui):
        # desde a onda 9 o laco do Wallapop e o de IA escrevem ao mesmo tempo,
        # e a transacao mais longa (lote da purga) nao pode virar
        # `database is locked` no outro laco.
        cur.execute("PRAGMA busy_timeout=15000")
        cur.execute("PRAGMA foreign_keys=ON")
        # Sem teto o arquivo -wal fica para sempre do tamanho do maior pico
        # (uma purga, uma leitura longa do painel).
        cur.execute("PRAGMA journal_size_limit=67108864")
        cur.close()

    return engine


# Paginas devolvidas ao sistema por chamada. 2.000 paginas de 4 KB sao ~8 MB,
# custo de milissegundos, e a purga chama isto uma vez por lote.
PAGINAS_POR_DEVOLUCAO = 2000


def devolver_paginas(session, paginas: int = PAGINAS_POR_DEVOLUCAO) -> None:
    """Devolve ao sistema operacional as paginas que a purga liberou.

    O `DELETE` do SQLite manda a pagina para a lista livre do proprio arquivo,
    e o arquivo NAO encolhe sozinho: sem esta chamada, apagar 3 GB de acervo
    deixa 3 GB de espaco reservado que o `du` continua contando e que o teto
    continua vendo cheio. Com `auto_vacuum=INCREMENTAL` ligado (ver `_pragmas`)
    o `PRAGMA incremental_vacuum` corta essas paginas do fim do arquivo, e ao
    contrario do `VACUUM` completo ele nao reescreve o banco inteiro nem exige
    o dobro do tamanho em disco livre.

    CURSOR CRU E `fetchall()`, e as duas coisas sao necessarias, nao enfeite:

    - `session.execute(text(...))` estoura com `ResourceClosedError`, porque o
      pragma nao devolve colunas e o SQLAlchemy ja fechou o resultado.
    - sem o `fetchall()`, o pysqlite avanca o statement UMA vez e para. Medido:
      `incremental_vacuum(2000)` sem consumir o cursor devolveu 1 pagina de
      3.007 livres. O laco nao quebra e nao ha erro, o espaco simplesmente nao
      volta, que e a pior forma de uma faxina falhar.

    No-op em qualquer dialeto que nao seja SQLite.
    """
    if session.get_bind().dialect.name != "sqlite":
        return
    cur = session.connection().connection.cursor()
    try:
        cur.execute(f"PRAGMA incremental_vacuum({int(paginas)})")
        cur.fetchall()
    finally:
        cur.close()
    session.commit()


def make_session_factory(engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine) -> None:
    from app.models import Base

    Base.metadata.create_all(engine)
