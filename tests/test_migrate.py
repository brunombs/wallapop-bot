"""Alembic e create_all precisam produzir o mesmo schema, sempre."""
import sqlite3

from app.db import init_db, make_engine, make_session_factory
from app.migrate import run_migrations
from app.models import PricePoint
from tests.factories import make_listing, make_search


def _schema(db_path: str) -> dict[str, set[tuple[str, int]]]:
    # Compara nome e nulidade (c[1] e c[3] do pragma). So o nome deixava passar
    # divergencia de NOT NULL entre a migracao e o create_all, que e justamente
    # o tipo de mudanca que uma revisao de alteracao de coluna faz.
    con = sqlite3.connect(db_path)
    tabelas = {
        r[0] for r in con.execute(
            "select name from sqlite_master where type='table' "
            "and name not like 'sqlite_%' and name != 'alembic_version'")
    }
    out = {t: {(c[1], c[3]) for c in con.execute(f"pragma table_info({t})")}
           for t in tabelas}
    con.close()
    return out


def test_upgrade_cria_o_mesmo_schema_que_create_all(tmp_path):
    via_alembic = str(tmp_path / "a.db")
    via_create_all = str(tmp_path / "b.db")
    run_migrations(make_engine(via_alembic))
    init_db(make_engine(via_create_all))
    assert _schema(via_alembic) == _schema(via_create_all)


def test_banco_pre_alembic_e_carimbado_sem_recriar(tmp_path):
    db = str(tmp_path / "c.db")
    engine = make_engine(db)
    init_db(engine)                      # banco "de producao" sem alembic_version
    run_migrations(engine)               # nao pode falhar tentando recriar tabela
    con = sqlite3.connect(db)
    (versao,) = con.execute("select version_num from alembic_version").fetchone()
    con.close()
    assert versao  # carimbado e atualizado ate head


def test_banco_pre_alembic_populado_migra_sem_quebrar_chave_estrangeira(tmp_path):
    """O banco da VPS tem linhas, e todo listing tem PricePoint apontando pra ele.

    A recriacao de tabela do batch_alter_table faz DROP TABLE listings, que com
    PRAGMA foreign_keys=ON (ligado em toda conexao por app/db.py) viola a FK de
    price_history. O rollback nao removia a _alembic_tmp_listings, entao a
    segunda tentativa tambem quebrava e o bot nao subia mais.
    """
    db = str(tmp_path / "d.db")
    engine = make_engine(db)
    init_db(engine)  # banco "de producao" sem alembic_version
    with make_session_factory(engine)() as s:
        search = make_search(s)
        listing = make_listing(s, search, shipping=True)
        s.add(PricePoint(listing_id=listing.id, price=250.0))
        s.commit()

    run_migrations(engine)
    run_migrations(engine)  # reexecutar (restart do container) segue limpo

    con = sqlite3.connect(db)
    assert con.execute("select count(*) from listings").fetchone() == (1,)
    assert con.execute("select shipping from listings").fetchone() == (1,)
    assert con.execute("select count(*) from price_history").fetchone() == (1,)
    assert con.execute("pragma foreign_key_check").fetchall() == []
    lixo = con.execute("select name from sqlite_master "
                       "where name like '_alembic_tmp%'").fetchall()
    con.close()
    assert lixo == []
