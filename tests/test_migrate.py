"""Alembic e create_all precisam produzir o mesmo schema, sempre."""
import sqlite3

from app.db import make_engine, init_db
from app.migrate import run_migrations


def _schema(db_path: str) -> dict[str, set[str]]:
    con = sqlite3.connect(db_path)
    tabelas = {
        r[0] for r in con.execute(
            "select name from sqlite_master where type='table' "
            "and name not like 'sqlite_%' and name != 'alembic_version'")
    }
    out = {t: {c[1] for c in con.execute(f"pragma table_info({t})")} for t in tabelas}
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
