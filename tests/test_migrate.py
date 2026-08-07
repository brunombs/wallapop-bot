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


def _seed_par_duplicado(engine, db: str) -> None:
    """Popula, sob o schema da 006 (antes do indice unico da 007), o par
    duplicado (listing_id, search_id) que o codigo PRE-T1.16 produzia de
    verdade: o caminho antigo de queda de preco reenfileirava analise a cada
    ciclo acima do limiar, e o `enqueue_alert` de entao inseria uma segunda
    linha "sent"/"pending" para o mesmo par, num preco diferente, sem checar
    a existente primeiro.

    Tambem seeda duas linhas com `search_id` nulo (legado, anterior a
    associacao N:N) e duas com `listing_id` nulo (avisos de ops): nenhuma
    delas colide no indice unico (NULL e distinto de qualquer NULL no
    SQLite), e e isso que o teste prova ao conferir que elas sobrevivem
    intocadas.
    """
    command.upgrade(_cfg(engine), "006")
    con = sqlite3.connect(db)
    con.execute(
        "insert into searches (id, name, url, api_params, chat_id, "
        "interval_minutes, min_score, price_drop_pct, notify_enabled, "
        "notify_backlog, active, archived, baseline_done, created_at) "
        "values (1, 'busca', 'https://es.wallapop.com/search?keywords=x', "
        "'{\"keywords\": \"x\"}', '-100', 5, 70, 10, 1, 0, 1, 0, 1, "
        "'2026-08-01 09:00:00')")
    con.execute(
        "insert into listings (id, title, description, price, currency, "
        "attrs, shipping, refurbished, reserved, views, favorites, web_url, "
        "status, discarded, detail_fetched, first_seen_at, last_seen_at) "
        "values ('a', 'iPhone 13 Pro', '', 300.0, 'EUR', '{}', 1, 0, 0, 0, "
        "0, 'https://es.wallapop.com/item/a', 'active', 0, 0, "
        "'2026-08-01 09:00:00', '2026-08-01 09:00:00')")
    # o par duplicado de verdade: enviado no preco velho, e uma segunda
    # linha (id maior, mais nova) que o codigo antigo inseria cego na queda
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, score, price_at, attempts, status, created_at) "
        "values (1, 'a', 1, '-100', 'new', 'texto velho', 70, 300.0, 0, "
        "'sent', '2026-08-01 10:00:00')")
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, score, price_at, attempts, status, created_at) "
        "values (2, 'a', 1, '-100', 'price_drop', 'texto novo', 90, 240.0, "
        "0, 'pending', '2026-08-01 11:00:00')")
    # legado (search_id nulo): duas linhas, nunca colidem entre si
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (3, 'a', NULL, '-100', 'new', 'legado 1', 0, 'sent', "
        "'2026-08-01 08:00:00')")
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (4, 'a', NULL, '-100', 'new', 'legado 2', 0, 'sent', "
        "'2026-08-01 08:30:00')")
    # ops (listing_id nulo): duas linhas, nunca colidem entre si
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (5, NULL, NULL, '-200', 'ops', 'aviso 1', 0, 'sent', "
        "'2026-08-01 08:00:00')")
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (6, NULL, NULL, '-200', 'ops', 'aviso 2', 0, 'sent', "
        "'2026-08-01 08:30:00')")
    # alembic_version fica carimbada em "006" (o proprio `command.upgrade`
    # cuida disso): e essa presenca que faz `run_migrations` seguir dai em
    # diante, em vez de reconhecer o schema como "de hoje" e so estampar o
    # topo sem rodar a 007 (o heuristico de banco pre-Alembic olha so a
    # coluna listings.search_id, que ja sumiu desde a 003).
    con.commit()
    con.close()


def test_par_duplicado_e_deduplicado_antes_do_indice_unico(tmp_path):
    """A 007 tem que ser correta contra banco POPULADO (regra desde a T0.1):
    sem o dedup defensivo, `CREATE UNIQUE INDEX` quebraria contra o par que
    o codigo pre-T1.16 duplicava de verdade."""
    db = str(tmp_path / "dup.db")
    engine = make_engine(db)
    _seed_par_duplicado(engine, db)

    run_migrations(engine)  # nao pode falhar por causa da duplicata
    run_migrations(engine)  # reexecutar (restart do container) segue limpo

    con = sqlite3.connect(db)
    # do par duplicado, so a linha mais nova (id 2) sobrevive
    assert con.execute(
        "select id, status, text, price_at from notifications "
        "where listing_id = 'a' and search_id = 1").fetchall() == [
            (2, "pending", "texto novo", 240.0)]
    # legado e ops nunca colidem no indice unico: o dedup nao mexe neles
    assert con.execute(
        "select count(*) from notifications "
        "where listing_id = 'a' and search_id is null").fetchone() == (2,)
    assert con.execute(
        "select count(*) from notifications where listing_id is null"
    ).fetchone() == (2,)
    indices = {r[0] for r in con.execute(
        "select name from sqlite_master where type='index'")}
    assert "ix_notifications_listing_search" in indices
    con.close()
