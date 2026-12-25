"""Alembic and create_all must produce the same schema."""

import sqlite3

import pytest
from alembic import command

import app.migrate as migrate_module
from app.db import make_engine, make_session_factory
from app.migrate import _cfg, run_migrations  # _cfg builds the project's Alembic config
from app.models import Base, Notification, Setting
from tests.factories import make_listing, make_search


def _schema(db_path: str) -> dict[str, set[tuple[str, int]]]:
    # Compares name and nullability (c[1] and c[3] of the pragma): names alone
    # would miss a NOT NULL mismatch between a migration and create_all.
    con = sqlite3.connect(db_path)
    tabelas = {
        r[0]
        for r in con.execute(
            "select name from sqlite_master where type='table' "
            "and name not like 'sqlite_%' and name != 'alembic_version'"
        )
    }
    out = {t: {(c[1], c[3]) for c in con.execute(f"pragma table_info({t})")} for t in tabelas}
    con.close()
    return out


def _indices(db_path: str) -> set[str]:
    con = sqlite3.connect(db_path)
    nomes = {
        r[0]
        for r in con.execute(
            "select name from sqlite_master where type='index' and name not like 'sqlite_%'"
        )
    }
    con.close()
    return nomes


def _revision(db_path: str) -> str:
    with sqlite3.connect(db_path) as con:
        return con.execute("select version_num from alembic_version").fetchone()[0]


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
        assert con.execute("select version_num from alembic_version").fetchone() == ("003",)


def test_revisao_desconhecida_falha_sem_criar_backup(tmp_path):
    """An image rollback must not copy the whole database on every restart."""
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
    Base.metadata.create_all(engine)

    def falhar_backup(_db_path: str, _backup_dir: str):
        raise OSError("disco indisponivel")

    monkeypatch.setattr(
        migrate_module,
        "create_pre_migration_backup",
        falhar_backup,
        raising=False,
    )

    with pytest.raises(OSError, match="disco indisponivel"):
        run_migrations(engine, str(tmp_path / "backups"))

    with sqlite3.connect(db) as con:
        assert con.execute(
            "select count(*) from sqlite_master where type = 'table' and name = 'alembic_version'"
        ).fetchone() == (0,)


def test_quick_check_falhando_nao_publica_backup(tmp_path, monkeypatch):
    db = str(tmp_path / "origem.db")
    with sqlite3.connect(db) as con:
        con.execute("create table exemplo (id integer primary key)")

    def falhar_verificacao(_path):
        raise RuntimeError("backup invalido")

    monkeypatch.setattr(
        migrate_module,
        "_verify_backup",
        falhar_verificacao,
        raising=False,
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
    criados = [migrate_module.create_pre_migration_backup(db, backup_dir) for _ in range(4)]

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
        assert con.execute("select status, summary from analyses").fetchall() == [
            ("pending", "analise antiga")
        ]

    run_migrations(make_engine(restaurado), str(tmp_path / "backups-restaurado"))
    with sqlite3.connect(restaurado) as con:
        assert con.execute("pragma quick_check").fetchone() == ("ok",)
        assert con.execute("select version_num from alembic_version").fetchone() == (head,)
        assert con.execute("select count(*) from analyses").fetchone() == (0,)
    assert _schema(restaurado) == schema_migrado


def test_upgrade_cria_o_mesmo_schema_que_create_all(tmp_path):
    via_alembic = str(tmp_path / "a.db")
    via_create_all = str(tmp_path / "b.db")
    run_migrations(make_engine(via_alembic))
    Base.metadata.create_all(make_engine(via_create_all))
    assert _schema(via_alembic) == _schema(via_create_all)
    # The batch mode recreates indexes, so a forgotten one must show up here.
    assert _indices(via_alembic) == _indices(via_create_all)


def test_017_adiciona_alvos_preservando_o_comportamento_de_hoje(tmp_path):
    """New columns default to the previous behavior, so old searches keep working."""
    db = str(tmp_path / "alvos.db")
    run_migrations(make_engine(db))

    nulidade = dict(_schema(db)["searches"])
    assert nulidade["teto_eur"] == 0  # nullable: NULL means no ceiling
    assert nulidade["margem_pct"] == 1  # NOT NULL, default 25
    assert nulidade["variantes_permitidas"] == 1

    con = sqlite3.connect(db)
    padroes = {c[1]: c[4] for c in con.execute("pragma table_info(searches)")}
    con.close()
    assert padroes["teto_eur"] is None  # no DEFAULT: a real NULL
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
            "select teto_eur, margem_pct, variantes_permitidas from searches where id = 1"
        ).fetchone()
    assert alvo == (None, 25, "")


def test_banco_pre_alembic_e_carimbado_sem_recriar(tmp_path):
    db = str(tmp_path / "c.db")
    engine = make_engine(db)
    Base.metadata.create_all(engine)  # a database without alembic_version
    run_migrations(engine)  # must not try to recreate existing tables
    con = sqlite3.connect(db)
    (versao,) = con.execute("select version_num from alembic_version").fetchone()
    con.close()
    assert versao


def test_banco_create_all_de_hoje_nao_replica_revisao_ja_aplicada(tmp_path):
    """A current create_all schema is stamped by inspection, not replayed."""
    db = str(tmp_path / "e.db")
    engine = make_engine(db)
    Base.metadata.create_all(engine)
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
    """Builds a populated database in the 002 schema, with no Alembic stamp."""
    command.upgrade(_cfg(engine), "002")
    con = sqlite3.connect(db)
    con.execute(
        "insert into searches (id, name, url, api_params, chat_id, "
        "interval_minutes, min_score, price_drop_pct, active, archived, "
        "baseline_done, created_at) values "
        "(7, 'iphones', 'https://es.wallapop.com/search?keywords=x', "
        "'{\"keywords\": \"x\"}', '-100', 5, 70, 10, 1, 0, 1, "
        "'2026-07-01 09:00:00')"
    )
    con.execute(
        "insert into listings (id, search_id, title, description, price, "
        "currency, attrs, shipping, refurbished, reserved, views, favorites, "
        "web_url, status, discarded, detail_fetched, first_seen_at, "
        "last_seen_at) values ('velho1', 7, 'iPhone 13 Pro', '', 250.0, "
        "'EUR', '{}', 1, 0, 0, 0, 0, 'https://es.wallapop.com/item/x', "
        "'active', 0, 0, '2026-07-01 10:00:00', '2026-07-02 11:00:00')"
    )
    con.execute(
        "insert into price_history (listing_id, price, observed_at) "
        "values ('velho1', 250.0, '2026-07-01 10:00:00')"
    )
    con.execute("drop table alembic_version")
    con.commit()
    con.close()


def test_banco_pre_alembic_populado_migra_sem_quebrar_chave_estrangeira(tmp_path):
    """Table recreation in batch mode must not break foreign keys on real rows.

    PRAGMA foreign_keys is on for every connection, and revision 003 recreates
    `listings`, which price_history references.
    """
    db = str(tmp_path / "d.db")
    engine = make_engine(db)
    _banco_no_schema_da_002_com_linhas(engine, db)

    run_migrations(engine)
    run_migrations(engine)

    con = sqlite3.connect(db)
    assert con.execute("select count(*) from listings").fetchone() == (1,)
    assert con.execute("select shipping from listings").fetchone() == (1,)
    assert con.execute("select count(*) from price_history").fetchone() == (1,)
    # the link comes from the backfill, with the listing's own dates
    assert con.execute(
        "select listing_id, search_id, first_seen_at, last_seen_at from listing_searches"
    ).fetchall() == [("velho1", 7, "2026-07-01 10:00:00", "2026-07-02 11:00:00")]
    assert con.execute("select discovered_in_baseline from listing_searches").fetchall() == [(1,)]
    colunas = {c[1] for c in con.execute("pragma table_info(listings)")}
    assert "search_id" not in colunas
    indices = {r[0] for r in con.execute("select name from sqlite_master where type='index'")}
    assert "ix_listings_status" in indices
    assert "ix_listings_search_status" not in indices
    assert "profile_key" in {c[1] for c in con.execute("pragma table_info(analyses)")}
    assert "search_id" in {c[1] for c in con.execute("pragma table_info(notifications)")}
    assert con.execute("pragma foreign_key_check").fetchall() == []
    lixo = con.execute("select name from sqlite_master where name like '_alembic_tmp%'").fetchall()
    con.close()
    assert lixo == []


def _seed_par_duplicado(engine, db: str) -> None:
    """Seeds, on the 006 schema, a duplicated (listing_id, search_id) pair.

    Also seeds rows with NULL search_id or listing_id, which never collide in the
    unique index added by 007.
    """
    command.upgrade(_cfg(engine), "006")
    con = sqlite3.connect(db)
    con.execute(
        "insert into searches (id, name, url, api_params, chat_id, "
        "interval_minutes, min_score, price_drop_pct, notify_enabled, "
        "notify_backlog, active, archived, baseline_done, created_at) "
        "values (1, 'busca', 'https://es.wallapop.com/search?keywords=x', "
        "'{\"keywords\": \"x\"}', '-100', 5, 70, 10, 1, 0, 1, 0, 1, "
        "'2026-08-01 09:00:00')"
    )
    con.execute(
        "insert into listings (id, title, description, price, currency, "
        "attrs, shipping, refurbished, reserved, views, favorites, web_url, "
        "status, discarded, detail_fetched, first_seen_at, last_seen_at) "
        "values ('a', 'iPhone 13 Pro', '', 300.0, 'EUR', '{}', 1, 0, 0, 0, "
        "0, 'https://es.wallapop.com/item/a', 'active', 0, 0, "
        "'2026-08-01 09:00:00', '2026-08-01 09:00:00')"
    )
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, score, price_at, attempts, status, created_at) "
        "values (1, 'a', 1, '-100', 'new', 'texto velho', 70, 300.0, 0, "
        "'sent', '2026-08-01 10:00:00')"
    )
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, score, price_at, attempts, status, created_at) "
        "values (2, 'a', 1, '-100', 'price_drop', 'texto novo', 90, 240.0, "
        "0, 'pending', '2026-08-01 11:00:00')"
    )
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (3, 'a', NULL, '-100', 'new', 'legado 1', 0, 'sent', "
        "'2026-08-01 08:00:00')"
    )
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (4, 'a', NULL, '-100', 'new', 'legado 2', 0, 'sent', "
        "'2026-08-01 08:30:00')"
    )
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (5, NULL, NULL, '-200', 'ops', 'aviso 1', 0, 'sent', "
        "'2026-08-01 08:00:00')"
    )
    con.execute(
        "insert into notifications (id, listing_id, search_id, chat_id, "
        "reason, text, attempts, status, created_at) "
        "values (6, NULL, NULL, '-200', 'ops', 'aviso 2', 0, 'sent', "
        "'2026-08-01 08:30:00')"
    )
    # The 006 stamp makes `run_migrations` run 007 instead of treating this as
    # an up-to-date pre-Alembic database.
    con.commit()
    con.close()


def test_par_duplicado_e_deduplicado_antes_do_indice_unico(tmp_path):
    """Revision 007 dedupes before creating the unique index on a populated database."""
    db = str(tmp_path / "dup.db")
    engine = make_engine(db)
    _seed_par_duplicado(engine, db)

    run_migrations(engine)
    run_migrations(engine)

    con = sqlite3.connect(db)
    # only the newest row of the pair (id 2) survives
    assert con.execute(
        "select id, status, text, price_at from notifications "
        "where listing_id = 'a' and search_id = 1"
    ).fetchall() == [(2, "pending", "texto novo", 240.0)]
    # NULL rows never collide, so the dedup leaves them alone
    assert con.execute(
        "select count(*) from notifications where listing_id = 'a' and search_id is null"
    ).fetchone() == (2,)
    assert con.execute(
        "select count(*) from notifications where listing_id is null"
    ).fetchone() == (2,)
    indices = {r[0] for r in con.execute("select name from sqlite_master where type='index'")}
    assert "ix_notifications_listing_search" in indices
    con.close()


def test_020_adiciona_estado_de_entrega_e_fila_de_vendedor(tmp_path):
    db = str(tmp_path / "notification-state.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "019")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        columns = {row[1]: row for row in con.execute("pragma table_info(notifications)")}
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
        colunas = [row[2] for row in con.execute("pragma index_info(ix_analyses_listing_id)")]
    assert colunas == ["listing_id", "id"]


def test_031_cria_indice_do_historico_de_preco(tmp_path):
    db = str(tmp_path / "historico.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "030")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = [row[2] for row in con.execute("pragma index_info(ix_price_history_listing_id)")]
        plano = " ".join(
            row[3]
            for row in con.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM price_history WHERE listing_id = 'x'"
            )
        )
    assert colunas == ["listing_id"]
    assert "ix_price_history_listing_id" in plano


def test_022_le_o_envio_da_url_e_apaga_a_coluna(tmp_path):
    import json

    db = str(tmp_path / "envio.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "021")
    with sqlite3.connect(db) as con:
        # required columns of revision 021, filled with neutral values
        obrigatorias = {
            nome: (0 if "INT" in tipo or "BOOL" in tipo else "")
            for _cid, nome, tipo, notnull, padrao, _pk in con.execute("pragma table_info(searches)")
            if notnull and padrao is None and nome != "id"
        }
        for i, params, exige in (
            (1, {"keywords": "ps5", "shipping": "true"}, 1),
            (2, {"keywords": "iphone"}, 1),
            (3, {"category_id": "100"}, 0),
            (4, {"keywords": "x", "is_shippable": "true"}, 0),
        ):
            linha = {
                **obrigatorias,
                "id": i,
                "api_params": json.dumps(params),
                "exige_envio": exige,
            }
            con.execute(
                f"INSERT INTO searches ({', '.join(linha)}) VALUES ({', '.join('?' * len(linha))})",
                list(linha.values()),
            )
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = {row[1] for row in con.execute("pragma table_info(searches)")}
        params = {i: json.loads(p) for i, p in con.execute("SELECT id, api_params FROM searches")}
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
        obrigatorias = {
            nome: (0 if "INT" in tipo or "BOOL" in tipo else "")
            for _cid, nome, tipo, notnull, padrao, _pk in con.execute("pragma table_info(searches)")
            if notnull and padrao is None and nome != "id"
        }
        linha = {**obrigatorias, "id": 1, "api_params": "{}"}
        con.execute(
            f"INSERT INTO searches ({', '.join(linha)}) VALUES ({', '.join('?' * len(linha))})",
            list(linha.values()),
        )
        assert con.execute("SELECT bloquear_vendedor_suspeito FROM searches").fetchone() == (0,)
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        assert con.execute(
            "SELECT bloquear_vendedor_suspeito FROM searches WHERE id = 1"
        ).fetchone() == (1,)
        linha = {**obrigatorias, "id": 2, "api_params": "{}"}
        linha.pop("bloquear_vendedor_suspeito", None)
        con.execute(
            f"INSERT INTO searches ({', '.join(linha)}) VALUES ({', '.join('?' * len(linha))})",
            list(linha.values()),
        )
        assert con.execute(
            "SELECT bloquear_vendedor_suspeito FROM searches WHERE id = 2"
        ).fetchone() == (1,)


def test_025_apaga_o_groq_e_tira_o_38_flash_e_o_gemma_das_cadeias(tmp_path):
    db = str(tmp_path / "sem_groq.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "024")
    with sqlite3.connect(db) as con:
        con.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            [
                ("groq_api_key", "gsk_segredo"),
                ("groq_model", "openai/gpt-oss-120b"),
                (
                    "gemini_confirm_models",
                    "gemini-3.8-flash:20:12:high,gemini-3.6-flash:20:12:high,"
                    "gemini-4-hydrogen:20:12:high",
                ),
                ("gemini_analyze_models", "gemma-4-31b-it:14400:15"),
                ("gemini_api_key", "fica"),
            ],
        )
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        guardado = dict(con.execute("SELECT key, value FROM settings"))
    assert not any(chave.startswith("groq_") for chave in guardado)
    # the rest of the chain keeps its saved order
    assert guardado["gemini_confirm_models"] == (
        "gemini-3.6-flash:20:12:high,gemini-4-hydrogen:20:12:high"
    )
    # an emptied chain is removed, so the code default applies again
    assert "gemini_analyze_models" not in guardado
    assert guardado["gemini_api_key"] == "fica"


def test_backup_pre_migracao_de_banco_wal_nao_deixa_resto(tmp_path):
    """Backing up a WAL database must not leave -wal/-shm files behind."""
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
    gc.collect()  # a leaked connection only closes (and cleans up) here

    assert sorted(p.name for p in backup_dir.iterdir()) == [final.name]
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
        con.execute(
            "INSERT INTO notifications (chat_id, reason, text, status, "
            "attempts, seller_attempts, created_at) "
            "VALUES ('1', 'new', 'x', 'sent', 0, 0, '2026-01-01')"
        )
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        colunas = {row[1] for row in con.execute("pragma table_info(notifications)")}
        antiga = con.execute(
            "SELECT motivo, comentario, comentado_em, foto_status FROM notifications"
        ).fetchone()
        tabelas = {
            row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        indices = {row[1]: row[2] for row in con.execute("pragma index_list(silencios)")}
    assert {"motivo", "comentario", "comentado_em", "foto_status"} <= colunas
    assert antiga == (None, None, None, None)
    assert "silencios" in tabelas
    assert indices["ix_silencios_par"] == 1


def test_upgrade_da_034_cria_os_indices_de_desempenho(tmp_path):
    db = str(tmp_path / "indices.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "034")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        analises = [r[2] for r in con.execute("pragma index_info(ix_analyses_repontuacao)")]
        parciais = {r[1]: r[4] for r in con.execute("pragma index_list(listings)")}
    assert analises == ["status", "score_version", "score", "ref_kind", "scored_at"]
    assert parciais["ix_listings_raw_pendente"] == 1
    assert parciais["ix_listings_detail_raw_pendente"] == 1
    assert parciais["ix_listings_status_first_seen"] == 0


def test_034_acrescenta_as_colunas_sem_perder_linhas(tmp_path):
    db = str(tmp_path / "bot.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "032")
    with sqlite3.connect(db) as con:
        con.execute(
            "insert into ai_uso (dia, modelo, cadeia, resultado, n, "
            "tokens_entrada, tokens_saida, tokens_pensamento, segundos, "
            "segundos_max) values ('2026-12-01','m','analyze','ok',1,1,1,0,1,1)"
        )
    command.upgrade(_cfg(engine), "034")
    with sqlite3.connect(db) as con:
        assert con.execute("select n, tokens_cache, anuncios from ai_uso").fetchall() == [(1, 0, 0)]


def _banco_na_037(tmp_path, popular):
    """A database at revision 037, filled by `popular(session)`."""
    db = str(tmp_path / "antigo.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "037")
    with make_session_factory(engine)() as s:
        popular(s)
        s.commit()
    return db, engine


def _idioma_gravado(db: str) -> str | None:
    with sqlite3.connect(db) as con:
        linha = con.execute("select value from settings where key = 'idioma'").fetchone()
    return linha[0] if linha else None


def _busca_antiga(s):
    from sqlalchemy import text

    s.execute(
        text(
            "INSERT INTO searches (name, url, api_params, chat_id, interval_minutes, "
            "min_score, margem_pct, variantes_permitidas, regras, centro_nome, "
            "bloquear_vendedor_suspeito, price_drop_pct, notify_enabled, notify_backlog, "
            "profile_key, active, archived, baseline_done, block_level, created_at) "
            "VALUES ('antiga', 'https://es.wallapop.com/search?keywords=x', '{}', '', 5, "
            "70, 25, '', '', '', 1, 10, 1, 0, 'generico', 1, 0, 1, 0, '2026-12-01 00:00:00')"
        )
    )


def _aviso_antigo(s):
    s.add(Notification(chat_id="-1", reason="ops", text="antigo"))


@pytest.mark.parametrize("popular", [_busca_antiga, _aviso_antigo], ids=["busca", "aviso"])
def test_038_instalacao_com_dados_continua_em_portugues(tmp_path, popular):
    db, engine = _banco_na_037(tmp_path, popular)
    run_migrations(engine, str(tmp_path / "backups"))
    assert _idioma_gravado(db) == "pt-BR"


def test_038_banco_vazio_fica_com_o_padrao(tmp_path):
    db, engine = _banco_na_037(tmp_path, lambda s: None)
    run_migrations(engine, str(tmp_path / "backups"))
    assert _idioma_gravado(db) is None


def test_038_banco_novo_fica_com_o_padrao(tmp_path):
    db = str(tmp_path / "novo.db")
    run_migrations(make_engine(db), str(tmp_path / "backups"))
    assert _idioma_gravado(db) is None


@pytest.mark.parametrize(("escolhido", "esperado"), [("es", "es"), ("", "pt-BR")])
def test_038_respeita_o_idioma_ja_escolhido(tmp_path, escolhido, esperado):
    def popular(s):
        _busca_antiga(s)
        s.add(Setting(key="idioma", value=escolhido))

    db, engine = _banco_na_037(tmp_path, popular)
    run_migrations(engine, str(tmp_path / "backups"))
    assert _idioma_gravado(db) == esperado


def test_039_marca_o_lixo_dos_anuncios_que_ja_existem(tmp_path):
    db = str(tmp_path / "lixo.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "038")
    with sqlite3.connect(db) as con:
        agora = "2026-01-01 00:00:00"
        for id_, descricao in (("a", "se vende para piezas"), ("b", "impecable")):
            con.execute(
                "INSERT INTO listings (id, title, description, price, currency, attrs, "
                "reserved, refurbished, discarded, detail_fetched, views, favorites, web_url, "
                "status, first_seen_at, last_seen_at) "
                "VALUES (?, 'iPhone', ?, 100, 'EUR', '{}', 0, 0, 0, 0, 0, 0, '', 'active', ?, ?)",
                (id_, descricao, agora, agora),
            )
            con.execute(
                "INSERT INTO analyses (listing_id, trigger, status, attempts, extracted, "
                "profile_key, verdict, risk_flags, confirm_count, created_at) "
                "VALUES (?, 'new', 'done', 0, '{}', 'iphone', '', '[]', 0, ?)",
                (id_, agora),
            )
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        lixo = dict(con.execute("SELECT id, lixo FROM listings"))
    assert lixo["a"] and lixo["b"] is None


def test_039_marca_o_lixo_em_mais_de_um_lote(tmp_path):
    db = str(tmp_path / "lixo_lotes.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "038")
    agora = "2026-01-01 00:00:00"
    ids = [f"{i:05d}" for i in range(4500)]
    with sqlite3.connect(db) as con:
        con.executemany(
            "INSERT INTO listings (id, title, description, price, currency, attrs, "
            "reserved, refurbished, discarded, detail_fetched, views, favorites, web_url, "
            "status, first_seen_at, last_seen_at) "
            "VALUES (?, 'iPhone', ?, 100, 'EUR', '{}', 0, 0, 0, 0, 0, 0, '', 'active', ?, ?)",
            [
                (id_, "se vende para piezas" if int(id_) % 3 == 0 else "impecable", agora, agora)
                for id_ in ids
            ],
        )
        con.executemany(
            "INSERT INTO analyses (listing_id, trigger, status, attempts, extracted, "
            "profile_key, verdict, risk_flags, confirm_count, created_at) "
            "VALUES (?, 'new', 'done', 0, '{}', 'iphone', '', '[]', 0, ?)",
            [(id_, agora) for id_ in ids],
        )
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        marcados = {r[0] for r in con.execute("SELECT id FROM listings WHERE lixo IS NOT NULL")}
    assert marcados == {id_ for id_ in ids if int(id_) % 3 == 0}


def test_041_remove_tabelas_e_colunas_legadas(tmp_path):
    db = str(tmp_path / "legado.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "040")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        tabelas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "segunda_olhada" not in tabelas
        assert "custom_profiles" not in tabelas
        assert "profile_overrides" not in tabelas
        cols_listings = {c[1] for c in con.execute("PRAGMA table_info(listings)")}
        assert "model_key" not in cols_listings
        cols_analyses = {c[1] for c in con.execute("PRAGMA table_info(analyses)")}
        assert not (
            {
                "human_verdict",
                "deal_confirmed",
                "risk_flags",
                "confirm_count",
            }
            & cols_analyses
        )
        cols_notifications = {c[1] for c in con.execute("PRAGMA table_info(notifications)")}
        assert "juiz_no_envio" not in cols_notifications


def _indices_dos_avisos(db_path: str) -> dict[str, list[str]]:
    with sqlite3.connect(db_path) as con:
        return {
            r[1]: [c[2] for c in con.execute(f"pragma index_info({r[1]})")]
            for r in con.execute("pragma index_list(notifications)")
        }


def test_043_troca_o_indice_de_status_e_volta(tmp_path):
    db = str(tmp_path / "avisos.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "042")
    antes = _indices_dos_avisos(db)
    command.upgrade(_cfg(engine), "043")
    depois = _indices_dos_avisos(db)
    assert "ix_notifications_status" not in depois
    assert depois["ix_notifications_status_sent"] == ["status", "sent_at", "id"]
    assert depois["ix_notifications_listing_status"] == ["listing_id", "status", "sent_at"]
    command.downgrade(_cfg(engine), "042")
    assert _indices_dos_avisos(db) == antes


@pytest.mark.parametrize(
    "ja_feito",
    [
        [
            "CREATE INDEX ix_notifications_listing_status "
            "ON notifications (listing_id, status, sent_at)"
        ],
        [
            "CREATE INDEX ix_notifications_listing_status "
            "ON notifications (listing_id, status, sent_at)",
            "CREATE INDEX ix_notifications_status_sent ON notifications (status, sent_at, id)",
            "DROP INDEX ix_notifications_status",
        ],
    ],
)
def test_043_interrompida_termina_na_subida_seguinte(tmp_path, ja_feito):
    db = str(tmp_path / "meio.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "042")
    with sqlite3.connect(db) as con:
        for sql in ja_feito:
            con.execute(sql)
    run_migrations(engine, str(tmp_path / "backups"))
    novo = str(tmp_path / "novo.db")
    run_migrations(make_engine(novo))
    assert _indices_dos_avisos(db) == _indices_dos_avisos(novo)
