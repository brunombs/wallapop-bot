"""Alembic e create_all precisam produzir o mesmo schema, sempre."""
import sqlite3

from alembic import command

from app.db import init_db, make_engine, make_session_factory
from app.migrate import _cfg, run_migrations  # _cfg: montar o Alembic do projeto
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


def _indices(db_path: str) -> set[str]:
    con = sqlite3.connect(db_path)
    nomes = {r[0] for r in con.execute(
        "select name from sqlite_master where type='index' "
        "and name not like 'sqlite_%'")}
    con.close()
    return nomes


def test_upgrade_cria_o_mesmo_schema_que_create_all(tmp_path):
    via_alembic = str(tmp_path / "a.db")
    via_create_all = str(tmp_path / "b.db")
    run_migrations(make_engine(via_alembic))
    init_db(make_engine(via_create_all))
    assert _schema(via_alembic) == _schema(via_create_all)
    # a troca de indice da 003 tambem tem que bater: o batch recria os indices
    # da tabela copiada, e um esquecido so aparece na consulta lenta em producao
    assert _indices(via_alembic) == _indices(via_create_all)


def test_banco_pre_alembic_e_carimbado_sem_recriar(tmp_path):
    db = str(tmp_path / "c.db")
    engine = make_engine(db)
    init_db(engine)                      # banco "de producao" sem alembic_version
    run_migrations(engine)               # nao pode falhar tentando recriar tabela
    con = sqlite3.connect(db)
    (versao,) = con.execute("select version_num from alembic_version").fetchone()
    con.close()
    assert versao  # carimbado e atualizado ate head


def test_banco_create_all_de_hoje_nao_replica_revisao_ja_aplicada(tmp_path):
    """create_all produz o schema do topo: carimbar a baseline nele quebraria.

    A 003 cria listing_searches e derruba listings.search_id; num banco que ja
    nasceu com o schema novo (create_all da versao atual), reexecutar a
    revisao daria "table already exists". Por isso o carimbo olha o schema.
    """
    db = str(tmp_path / "e.db")
    engine = make_engine(db)
    init_db(engine)
    with make_session_factory(engine)() as s:
        search = make_search(s)
        make_listing(s, search)
        s.commit()

    run_migrations(engine)
    run_migrations(engine)

    con = sqlite3.connect(db)
    assert con.execute("select count(*) from listing_searches").fetchone() == (1,)
    assert con.execute("pragma foreign_key_check").fetchall() == []
    con.close()


def _banco_no_schema_da_002_com_linhas(engine, db: str) -> None:
    """Reproduz o banco da VPS: schema antigo (com search_id) e sem carimbo."""
    command.upgrade(_cfg(engine), "002")
    con = sqlite3.connect(db)
    con.execute(
        "insert into searches (id, name, url, api_params, chat_id, "
        "interval_minutes, min_score, price_drop_pct, active, archived, "
        "baseline_done, created_at) values "
        "(7, 'iphones', 'https://es.wallapop.com/search?keywords=x', "
        "'{\"keywords\": \"x\"}', '-100', 5, 70, 10, 1, 0, 1, "
        "'2026-07-01 09:00:00')")
    con.execute(
        "insert into listings (id, search_id, title, description, price, "
        "currency, attrs, shipping, refurbished, reserved, views, favorites, "
        "web_url, status, discarded, detail_fetched, first_seen_at, "
        "last_seen_at) values ('velho1', 7, 'iPhone 13 Pro', '', 250.0, "
        "'EUR', '{}', 1, 0, 0, 0, 0, 'https://es.wallapop.com/item/x', "
        "'active', 0, 0, '2026-07-01 10:00:00', '2026-07-02 11:00:00')")
    con.execute("insert into price_history (listing_id, price, observed_at) "
                "values ('velho1', 250.0, '2026-07-01 10:00:00')")
    con.execute("drop table alembic_version")  # banco "de producao" sem carimbo
    con.commit()
    con.close()


def test_banco_pre_alembic_populado_migra_sem_quebrar_chave_estrangeira(tmp_path):
    """O banco da VPS tem linhas, e todo listing tem PricePoint apontando pra ele.

    A recriacao de tabela do batch_alter_table faz DROP TABLE listings, que com
    PRAGMA foreign_keys=ON (ligado em toda conexao por app/db.py) viola a FK de
    price_history. O rollback nao removia a _alembic_tmp_listings, entao a
    segunda tentativa tambem quebrava e o bot nao subia mais.

    A 003 e a revisao que mais mexe nessa tabela: cria listing_searches, faz o
    backfill do vinculo e so entao derruba a coluna search_id.
    """
    db = str(tmp_path / "d.db")
    engine = make_engine(db)
    _banco_no_schema_da_002_com_linhas(engine, db)

    run_migrations(engine)
    run_migrations(engine)  # reexecutar (restart do container) segue limpo

    con = sqlite3.connect(db)
    assert con.execute("select count(*) from listings").fetchone() == (1,)
    assert con.execute("select shipping from listings").fetchone() == (1,)
    assert con.execute("select count(*) from price_history").fetchone() == (1,)
    # o vinculo nasce do backfill, com as datas que o anuncio ja tinha
    assert con.execute(
        "select listing_id, search_id, first_seen_at, last_seen_at "
        "from listing_searches").fetchall() == [
            ("velho1", 7, "2026-07-01 10:00:00", "2026-07-02 11:00:00")]
    colunas = {c[1] for c in con.execute("pragma table_info(listings)")}
    assert "search_id" not in colunas
    indices = {r[0] for r in con.execute(
        "select name from sqlite_master where type='index'")}
    assert "ix_listings_status" in indices
    assert "ix_listings_search_status" not in indices
    assert "profile_key" in {c[1] for c in con.execute(
        "pragma table_info(analyses)")}
    assert "search_id" in {c[1] for c in con.execute(
        "pragma table_info(notifications)")}
    assert con.execute("pragma foreign_key_check").fetchall() == []
    lixo = con.execute("select name from sqlite_master "
                       "where name like '_alembic_tmp%'").fetchall()
    con.close()
    assert lixo == []
