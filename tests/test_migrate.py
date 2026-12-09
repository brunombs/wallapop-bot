"""Alembic e create_all precisam produzir o mesmo schema, sempre."""
import sqlite3

import pytest
from alembic import command

import app.migrate as migrate_module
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


def _revision(db_path: str) -> str:
    with sqlite3.connect(db_path) as con:
        return con.execute(
            "select version_num from alembic_version"
        ).fetchone()[0]


def test_banco_novo_migra_sem_backup(tmp_path):
    db = str(tmp_path / "novo.db")
    backup = run_migrations(make_engine(db), str(tmp_path / "backups"))
    assert backup is None
    assert not (tmp_path / "backups").exists()


def test_upgrade_pendente_cria_backup_verificado_antes_de_migrar(tmp_path):
    db = str(tmp_path / "antigo.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "003")
    backup = run_migrations(engine, str(tmp_path / "backups"))
    assert backup is not None and backup.exists()
    with sqlite3.connect(backup) as con:
        assert con.execute("pragma quick_check").fetchone() == ("ok",)
        assert con.execute(
            "select version_num from alembic_version"
        ).fetchone() == ("003",)


def test_revisao_desconhecida_falha_sem_criar_backup(tmp_path):
    """Rollback de imagem nao pode copiar o banco inteiro a cada restart."""
    db = str(tmp_path / "mais-novo.db")
    engine = make_engine(db)
    run_migrations(engine)
    with sqlite3.connect(db) as con:
        con.execute("update alembic_version set version_num = '999'")

    backup_dir = tmp_path / "backups"
    with pytest.raises(RuntimeError):
        run_migrations(engine, str(backup_dir))

    assert not backup_dir.exists()


def test_backup_falhando_impede_stamp_e_upgrade(tmp_path, monkeypatch):
    db = str(tmp_path / "pre-alembic.db")
    engine = make_engine(db)
    init_db(engine)

    def falhar_backup(_db_path: str, _backup_dir: str):
        raise OSError("disco indisponivel")

    monkeypatch.setattr(
        migrate_module, "create_pre_migration_backup", falhar_backup,
        raising=False,
    )

    with pytest.raises(OSError, match="disco indisponivel"):
        run_migrations(engine, str(tmp_path / "backups"))

    with sqlite3.connect(db) as con:
        assert con.execute(
            "select count(*) from sqlite_master "
            "where type = 'table' and name = 'alembic_version'"
        ).fetchone() == (0,)


def test_quick_check_falhando_nao_publica_backup(tmp_path, monkeypatch):
    db = str(tmp_path / "origem.db")
    with sqlite3.connect(db) as con:
        con.execute("create table exemplo (id integer primary key)")

    def falhar_verificacao(_path):
        raise RuntimeError("backup invalido")

    monkeypatch.setattr(
        migrate_module, "_verify_backup", falhar_verificacao, raising=False,
    )
    backup_dir = tmp_path / "backups"

    with pytest.raises(RuntimeError, match="backup invalido"):
        migrate_module.create_pre_migration_backup(db, str(backup_dir))

    assert backup_dir.exists()
    assert list(backup_dir.iterdir()) == []


def test_backups_pre_migracao_nao_se_sobrescrevem(tmp_path):
    db = str(tmp_path / "origem.db")
    with sqlite3.connect(db) as con:
        con.execute("create table exemplo (id integer primary key)")

    backup_dir = str(tmp_path / "backups")
    primeiro = migrate_module.create_pre_migration_backup(db, backup_dir)
    segundo = migrate_module.create_pre_migration_backup(db, backup_dir)

    assert primeiro != segundo
    assert primeiro.exists()
    assert segundo.exists()


def test_backups_pre_migracao_mantem_so_os_tres_mais_recentes(tmp_path):
    db = str(tmp_path / "origem.db")
    with sqlite3.connect(db) as con:
        con.execute("create table exemplo (id integer primary key)")

    backup_dir = str(tmp_path / "backups")
    criados = [
        migrate_module.create_pre_migration_backup(db, backup_dir)
        for _ in range(4)
    ]

    existentes = sorted((tmp_path / "backups").glob("pre-migration-*.db"))
    assert existentes == criados[1:]
    assert not criados[0].exists()


def _seed_analise_v1(db: str) -> None:
    with sqlite3.connect(db) as con:
        con.execute(
            "insert into searches (id, name, url, api_params, chat_id, "
            "interval_minutes, min_score, price_drop_pct, active, archived, "
            "baseline_done, created_at) values "
            "(1, 'busca', 'https://example.invalid/search', '{}', '-100', "
            "5, 70, 10, 1, 0, 1, '2026-08-01 09:00:00')"
        )
        con.execute(
            "insert into listings (id, title, description, price, currency, "
            "attrs, shipping, refurbished, reserved, views, favorites, "
            "web_url, status, discarded, detail_fetched, first_seen_at, "
            "last_seen_at) values "
            "('a', 'Produto', '', 100.0, 'EUR', '{}', 1, 0, 0, 0, 0, "
            "'https://example.invalid/item/a', 'active', 0, 0, "
            "'2026-08-01 09:00:00', '2026-08-01 09:00:00')"
        )
        con.execute(
            "insert into listing_searches "
            "(listing_id, search_id, first_seen_at, last_seen_at) values "
            "('a', 1, '2026-08-01 09:00:00', '2026-08-01 09:00:00')"
        )
        con.execute(
            "insert into analyses (id, listing_id, profile_key, trigger, "
            "status, attempts, defects, red_flags, confirmed, summary, "
            "created_at) values "
            "(1, 'a', 'generico', 'new', 'pending', 0, '[]', '[]', 0, "
            "'analise antiga', '2026-08-01 09:05:00')"
        )


def test_backup_da_003_pode_ser_restaurado_e_descarta_analyses_v1(tmp_path):
    db = str(tmp_path / "original.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "003")
    _seed_analise_v1(db)

    backup = run_migrations(engine, str(tmp_path / "backups"))
    assert backup is not None
    schema_migrado = _schema(db)
    head = _revision(db)
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from analyses").fetchone() == (0,)

    restaurado = str(tmp_path / "restaurado.db")
    with sqlite3.connect(backup) as source, sqlite3.connect(restaurado) as target:
        source.backup(target)
    assert _revision(restaurado) == "003"
    with sqlite3.connect(restaurado) as con:
        assert con.execute(
            "select status, summary from analyses"
        ).fetchall() == [("pending", "analise antiga")]

    run_migrations(
        make_engine(restaurado), str(tmp_path / "backups-restaurado")
    )
    with sqlite3.connect(restaurado) as con:
        assert con.execute("pragma quick_check").fetchone() == ("ok",)
        assert con.execute(
            "select version_num from alembic_version"
        ).fetchone() == (head,)
        assert con.execute("select count(*) from analyses").fetchone() == (0,)
    assert _schema(restaurado) == schema_migrado


def test_upgrade_cria_o_mesmo_schema_que_create_all(tmp_path):
    via_alembic = str(tmp_path / "a.db")
    via_create_all = str(tmp_path / "b.db")
    run_migrations(make_engine(via_alembic))
    init_db(make_engine(via_create_all))
    assert _schema(via_alembic) == _schema(via_create_all)
    # a troca de indice da 003 tambem tem que bater: o batch recria os indices
    # da tabela copiada, e um esquecido so aparece na consulta lenta em producao
    assert _indices(via_alembic) == _indices(via_create_all)


def test_017_adiciona_alvos_preservando_o_comportamento_de_hoje(tmp_path):
    """As três colunas nascem com o padrão que É o comportamento atual.

    É isso que permite migrar o banco de produção ANTES de recriar as buscas,
    sem uma janela em que alguma busca já criada alerte diferente.
    """
    db = str(tmp_path / "alvos.db")
    run_migrations(make_engine(db))

    # _schema devolve {tabela: {(coluna, notnull)}}
    nulidade = dict(_schema(db)["searches"])
    assert nulidade["teto_eur"] == 0            # anulável: NULL = sem teto
    assert nulidade["margem_pct"] == 1          # NOT NULL, com padrão 25
    assert nulidade["variantes_permitidas"] == 1

    con = sqlite3.connect(db)
    padroes = {c[1]: c[4] for c in con.execute("pragma table_info(searches)")}
    con.close()
    assert padroes["teto_eur"] is None          # sem DEFAULT: NULL de verdade
    assert "25" in str(padroes["margem_pct"])


def test_017_preserva_defaults_em_busca_existente(tmp_path):
    db = str(tmp_path / "busca-existente.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "016")
    with sqlite3.connect(db) as con:
        con.execute(
            "insert into searches (id, name, url, api_params, chat_id, "
            "interval_minutes, min_score, price_drop_pct, active, archived, "
            "baseline_done, created_at, profile_key, notify_enabled, "
            "notify_backlog, block_level) values "
            "(1, 'existente', 'https://example.invalid/search', '{}', '', "
            "5, 70, 10, 1, 0, 1, '2026-08-30 09:00:00', 'generico', 1, 0, 0)"
        )

    run_migrations(engine)

    with sqlite3.connect(db) as con:
        alvo = con.execute(
            "select teto_eur, margem_pct, variantes_permitidas "
            "from searches where id = 1"
        ).fetchone()
    assert alvo == (None, 25, "")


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
    assert con.execute(
        "select discovered_in_baseline from listing_searches"
    ).fetchall() == [(1,)]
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


def test_020_adiciona_estado_de_entrega_e_fila_de_vendedor(tmp_path):
    db = str(tmp_path / "notification-state.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "019")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        columns = {row[1]: row for row in con.execute(
            "pragma table_info(notifications)")}
    assert columns["seller_deadline_at"][3] == 0
    assert columns["seller_next_attempt_at"][3] == 0
    assert columns["seller_attempts"][3] == 1
    assert columns["seller_error_kind"][3] == 0
    assert columns["telegram_message_id"][3] == 0


def test_021_cria_indice_da_ultima_analise(tmp_path):
    db = str(tmp_path / "ultima-analise.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "020")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = [row[2] for row in con.execute(
            "pragma index_info(ix_analyses_listing_id)")]
    assert colunas == ["listing_id", "id"]


def test_031_cria_indice_do_historico_de_preco(tmp_path):
    db = str(tmp_path / "historico.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "030")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = [row[2] for row in con.execute(
            "pragma index_info(ix_price_history_listing_id)")]
        plano = " ".join(row[3] for row in con.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM price_history "
            "WHERE listing_id = 'x'"))
    assert colunas == ["listing_id"]
    assert "ix_price_history_listing_id" in plano


def test_022_le_o_envio_da_url_e_apaga_a_coluna(tmp_path):
    import json
    db = str(tmp_path / "envio.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "021")
    with sqlite3.connect(db) as con:
        # colunas obrigatorias da revisao 021, preenchidas com o neutro do tipo
        obrigatorias = {nome: (0 if "INT" in tipo or "BOOL" in tipo else "")
                        for _cid, nome, tipo, notnull, padrao, _pk
                        in con.execute("pragma table_info(searches)")
                        if notnull and padrao is None and nome != "id"}
        for i, params, exige in (
                (1, {"keywords": "ps5", "shipping": "true"}, 1),
                (2, {"keywords": "iphone"}, 1),
                (3, {"category_id": "100"}, 0),
                (4, {"keywords": "x", "is_shippable": "true"}, 0)):
            linha = {**obrigatorias, "id": i, "api_params": json.dumps(params),
                     "exige_envio": exige}
            con.execute(
                f"INSERT INTO searches ({', '.join(linha)}) "
                f"VALUES ({', '.join('?' * len(linha))})", list(linha.values()))
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = {row[1] for row in con.execute("pragma table_info(searches)")}
        params = {i: json.loads(p) for i, p in con.execute(
            "SELECT id, api_params FROM searches")}
    assert "exige_envio" not in colunas
    assert params[1] == {"keywords": "ps5", "is_shippable": "true"}
    assert params[2] == {"keywords": "iphone", "is_shippable": "true"}
    assert params[3] == {"category_id": "100"}
    assert params[4] == {"keywords": "x"}


def test_023_liga_a_trava_do_suspeito_e_muda_o_padrao(tmp_path):
    db = str(tmp_path / "trava.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "022")
    with sqlite3.connect(db) as con:
        obrigatorias = {nome: (0 if "INT" in tipo or "BOOL" in tipo else "")
                        for _cid, nome, tipo, notnull, padrao, _pk
                        in con.execute("pragma table_info(searches)")
                        if notnull and padrao is None and nome != "id"}
        linha = {**obrigatorias, "id": 1, "api_params": "{}"}
        con.execute(
            f"INSERT INTO searches ({', '.join(linha)}) "
            f"VALUES ({', '.join('?' * len(linha))})", list(linha.values()))
        assert con.execute("SELECT bloquear_vendedor_suspeito FROM searches"
                           ).fetchone() == (0,)
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        # a busca que ja existia liga...
        assert con.execute("SELECT bloquear_vendedor_suspeito FROM searches "
                           "WHERE id = 1").fetchone() == (1,)
        # ...e a que nasce sem dizer nada tambem
        linha = {**obrigatorias, "id": 2, "api_params": "{}"}
        linha.pop("bloquear_vendedor_suspeito", None)
        con.execute(
            f"INSERT INTO searches ({', '.join(linha)}) "
            f"VALUES ({', '.join('?' * len(linha))})", list(linha.values()))
        assert con.execute("SELECT bloquear_vendedor_suspeito FROM searches "
                           "WHERE id = 2").fetchone() == (1,)


def test_025_apaga_o_groq_e_tira_o_38_flash_e_o_gemma_das_cadeias(tmp_path):
    db = str(tmp_path / "sem_groq.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "024")
    with sqlite3.connect(db) as con:
        con.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", [
            ("groq_api_key", "gsk_segredo"),
            ("groq_model", "openai/gpt-oss-120b"),
            ("gemini_confirm_models",
             "gemini-3.8-flash:20:12:high,gemini-3.6-flash:20:12:high,"
             "gemini-4-hydrogen:20:12:high"),
            ("gemini_analyze_models", "gemma-4-31b-it:14400:15"),
            ("gemini_api_key", "fica"),
        ])
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        guardado = dict(con.execute("SELECT key, value FROM settings"))
    assert not any(chave.startswith("groq_") for chave in guardado)
    # o resto da cadeia fica na ordem que o dono gravou
    assert guardado["gemini_confirm_models"] == (
        "gemini-3.6-flash:20:12:high,gemini-4-hydrogen:20:12:high")
    # cadeia que fica vazia sai do banco: volta a valer o padrao do codigo
    assert "gemini_analyze_models" not in guardado
    assert guardado["gemini_api_key"] == "fica"


def test_backup_pre_migracao_de_banco_wal_nao_deixa_resto(tmp_path):
    """Regressao 24/11/2026: o banco de producao e WAL, e o backup copiava o
    modo junto e deixava as conexoes abertas (`with sqlite3.connect` so faz
    commit, nao fecha). Sobravam `.pre-migration-*.tmp-shm` e `-wal` vazios
    na pasta de backups a cada boot com migracao."""
    import gc

    db = str(tmp_path / "origem.db")
    con = sqlite3.connect(db)
    con.execute("pragma journal_mode=wal")
    con.execute("create table exemplo (id integer primary key)")
    con.execute("insert into exemplo default values")
    con.commit()
    con.close()

    backup_dir = tmp_path / "backups"
    final = migrate_module.create_pre_migration_backup(db, str(backup_dir))
    gc.collect()  # conexao esquecida aberta so fecha (e apaga) aqui, tarde

    assert sorted(p.name for p in backup_dir.iterdir()) == [final.name]
    # O backup e um arquivo so, que abre sozinho sem -wal ao lado.
    leitura = sqlite3.connect(final)
    try:
        assert leitura.execute("pragma journal_mode").fetchone() == ("delete",)
        assert leitura.execute("select count(*) from exemplo").fetchone() == (1,)
    finally:
        leitura.close()
    assert sorted(p.name for p in backup_dir.iterdir()) == [final.name]


def test_032_cria_silencios_e_colunas_de_revisao(tmp_path):
    db = str(tmp_path / "revisao.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "031")
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO notifications (chat_id, reason, text, status, "
                    "attempts, seller_attempts, created_at) "
                    "VALUES ('1', 'new', 'x', 'sent', 0, 0, '2026-01-01')")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = {row[1] for row in con.execute(
            "pragma table_info(notifications)")}
        antiga = con.execute(
            "SELECT motivo, comentario, comentado_em, foto_status "
            "FROM notifications").fetchone()
        tabelas = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        indices = {row[1]: row[2] for row in con.execute(
            "pragma index_list(silencios)")}
    assert {"motivo", "comentario", "comentado_em", "foto_status"} <= colunas
    assert antiga == (None, None, None, None)
    assert "silencios" in tabelas
    assert indices["ix_silencios_par"] == 1
