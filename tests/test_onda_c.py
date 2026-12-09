"""Onda C da revisao (12/2026): desempenho e estabilidade.

Os testes de plano capturam o SQL que o app REALMENTE manda (com os mesmos
parametros) e perguntam ao SQLite qual indice ele usa: e a unica forma de
perceber que alguem tirou um indice de uso sem mudar o resultado.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import event, text

import app.worker as worker_mod
from app import espaco, fila_vendedores, retencao
from app.ai.analyze import repontuar_pendentes
from app.ai.score import SCORE_VERSION
from app.api.rotas_status import _fora_do_catalogo_e_sem_chave, _recusas
from app.config import Config, load_config
from app.db import make_engine, utcnow
from app.migrate import _cfg
from app.models import Analysis, Notification, Search
from app.telegram import RETRY_AFTER_MAX_S, TelegramSender
from app.worker import Watchdog, Worker, full_sweep_due
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient
from tests.test_telegram import FakeHttp, _R, _sender_setup


def _capturar(sf, acao) -> list[tuple[str, tuple]]:
    """Roda `acao` e devolve cada (sql, parametros) que foi ao banco."""
    vistos = []

    def _anota(_conn, _cursor, sql, parametros, _context, _many):
        vistos.append((sql, parametros))

    engine = sf.kw["bind"]
    event.listen(engine, "before_cursor_execute", _anota)
    try:
        acao()
    finally:
        event.remove(engine, "before_cursor_execute", _anota)
    return vistos


def _plano(sf, sql, parametros) -> str:
    con = sf.kw["bind"].raw_connection()
    try:
        cursor = con.cursor()
        cursor.execute("EXPLAIN QUERY PLAN " + sql, parametros)
        return " | ".join(linha[3] for linha in cursor.fetchall())
    finally:
        con.close()


# ------------------------------------------------------------ C1 ----------

def _analise(session, listing_id, **kw) -> int:
    campos = dict(listing_id=listing_id, trigger="new", status="done",
                  profile_key="iphone", is_product=True)
    campos.update(kw)
    analise = Analysis(**campos)
    session.add(analise)
    session.flush()
    return analise.id


def test_c1_repontuacao_usa_o_indice_e_nao_o_de_status(sf, cfg):
    vistos = _capturar(sf, lambda: repontuar_pendentes(
        sf, cfg, enqueue=lambda *a, **k: None))
    consultas = [(sql, p) for sql, p in vistos
                 if sql.startswith("SELECT analyses.id")
                 and "analyses.scored_at" in sql]
    assert consultas
    for sql, parametros in consultas:
        plano = _plano(sf, sql, parametros)
        assert "ix_analyses_repontuacao" in plano, plano


def test_c1_repontuacao_escolhe_as_mesmas_analises(sf, cfg):
    velho = utcnow() - timedelta(days=1)
    atual = SCORE_VERSION
    with sf() as s:
        listing = make_listing(s, make_search(s, profile_key="iphone"))
        nula = _analise(s, listing.id, score_version=None, ref_kind="median")
        antiga = _analise(s, listing.id, score_version=atual - 1, score=80,
                          ref_kind="median", scored_at=utcnow())
        espera = _analise(s, listing.id, score_version=atual,
                          ref_kind="carona", scored_at=velho)
        _analise(s, listing.id, score_version=atual, score=80,
                 ref_kind="median", scored_at=velho)
        _analise(s, listing.id, score_version=atual, ref_kind="none",
                 scored_at=utcnow())
        _analise(s, listing.id, score_version=atual, ref_kind="ambiguous",
                 scored_at=velho)
        _analise(s, listing.id, status="pending", score_version=None)
        s.commit()
    escolhidas = []

    def pontuar(session, cfg_, listing_, analise):
        escolhidas.append(analise.id)

    assert repontuar_pendentes(sf, cfg, pontuar=pontuar,
                               enqueue=lambda *a, **k: None) == 3
    assert sorted(escolhidas) == sorted([nula, antiga, espera])


def test_c1_teto_vale_para_a_soma_dos_ramos(sf, cfg):
    with sf() as s:
        listing = make_listing(s, make_search(s, profile_key="iphone"))
        for _ in range(2):
            _analise(s, listing.id, score_version=None)
            _analise(s, listing.id, score_version=SCORE_VERSION - 1)
        s.commit()
    assert repontuar_pendentes(sf, cfg, limite=3, pontuar=lambda *a: None,
                               enqueue=lambda *a, **k: None) == 3


# ------------------------------------------------------------ C2 ----------

def test_c2_backfill_de_vendedor_usa_o_indice_de_data(sf):
    vistos = _capturar(sf, lambda: fila_vendedores.backfill_um_vendedor(sf, None))
    consultas = [(sql, p) for sql, p in vistos
                 if sql.startswith("SELECT listings.seller_id")]
    assert consultas
    plano = _plano(sf, *consultas[-1])
    assert "ix_listings_status_first_seen" in plano, plano


def test_c2_poda_de_payload_usa_os_indices_parciais(sf, cfg):
    def podar():
        with sf() as s:
            retencao.podar_payloads(s, cfg)

    vistos = _capturar(sf, podar)
    updates = [(sql, p) for sql, p in vistos
               if sql.startswith("UPDATE listings")]
    planos = " ".join(_plano(sf, sql, p) for sql, p in updates)
    assert "ix_listings_raw_pendente" in planos, planos
    assert "ix_listings_detail_raw_pendente" in planos, planos


def test_033_cria_os_indices_num_banco_que_vem_da_034(tmp_path):
    db = str(tmp_path / "indices.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "034")
    command.upgrade(_cfg(engine), "head")
    with sqlite3.connect(db) as con:
        analises = [r[2] for r in con.execute(
            "pragma index_info(ix_analyses_repontuacao)")]
        parciais = {r[1]: r[4] for r in con.execute(
            "pragma index_list(listings)")}
    assert analises == ["status", "score_version", "score", "ref_kind",
                        "scored_at"]
    assert parciais["ix_listings_raw_pendente"] == 1
    assert parciais["ix_listings_detail_raw_pendente"] == 1
    assert parciais["ix_listings_status_first_seen"] == 0


# ------------------------------------------------------------ C3 ----------

def test_c3_wal_tem_teto_de_tamanho(sf):
    with sf() as s:
        assert s.execute(text("PRAGMA journal_size_limit")).scalar() == 67108864


# ------------------------------------------------------------ C4 ----------

def test_c4_json_quebrado_nao_derruba_as_contagens_do_status(sf):
    with sf() as s:
        listing = make_listing(s, make_search(s))
        for bruto in ('{"refused_reason": "acessorio"}',
                      '{"refused_reason": "acessorio"}',
                      '{"refused_reason": ""}', "{oops", "[1]", None):
            _analise(s, listing.id, is_product=False, extracted=bruto)
        _analise(s, listing.id, extracted='{"unknown": "geracao"}')
        _analise(s, listing.id, extracted="{oops")
        s.commit()
        recusas = _recusas(s)
        fora, sem_chave = _fora_do_catalogo_e_sem_chave(s)
    assert dict(recusas["top"]) == {"acessorio": 2,
                                    "sem motivo declarado": 4}
    assert recusas["total"] == 6
    assert fora == {"top": [("geracao", 1)], "total": 1}
    assert sem_chave == [{"perfil": "iphone", "quantos": 2}]


def test_c4_status_nao_traz_o_json_inteiro_para_a_memoria(sf):
    with sf() as s:
        vistos = _capturar(sf, lambda: (_recusas(s),
                                        _fora_do_catalogo_e_sem_chave(s)))
    assert all("GROUP BY" in sql for sql, _ in vistos), vistos


def test_c4_tamanho_por_tabela_e_medido_no_maximo_uma_vez_por_hora(
        sf, cfg, monkeypatch):
    medicoes = []
    relogio = [1000.0]
    monkeypatch.setattr(espaco, "tamanho_por_tabela",
                        lambda _s: medicoes.append(1) or [{"tabela": "x"}])
    monkeypatch.setattr(espaco, "_relogio", lambda: relogio[0])
    with sf() as s:
        assert espaco.retrato(s, cfg)["tabelas"] == [{"tabela": "x"}]
        relogio[0] += 3599
        assert espaco.retrato(s, cfg)["tabelas"] == [{"tabela": "x"}]
        assert len(medicoes) == 1
        relogio[0] += 2
        espaco.retrato(s, cfg)
    assert len(medicoes) == 2


# ------------------------------------------------------------ C5 ----------

@pytest.mark.parametrize("hora,minuto,esperado", [(3, 59, 0), (4, 30, 1)])
def test_c5_backup_sai_de_madrugada(sf, cfg, monkeypatch, hora, minuto,
                                    esperado):
    feitos = []
    monkeypatch.setattr(worker_mod, "now_madrid",
                        lambda: datetime(2026, 12, 10, hora, minuto))
    monkeypatch.setattr(worker_mod, "run_backup",
                        lambda *a: feitos.append(a))
    worker = Worker(sf, cfg, client=FakeWallapopClient(pages=[[]]),
                    pool=FakePool([]))
    worker._maybe_backup()
    assert len(feitos) == esperado


def test_c5_guarda_tres_copias(monkeypatch):
    monkeypatch.delenv("BACKUP_KEEP", raising=False)
    assert Config().backup_keep == 3
    assert load_config().backup_keep == 3


# ------------------------------------------------------------ C6 ----------

def _busca(**kw):
    return Search(name="s", url="u", api_params="{}", chat_id="-1",
                  baseline_done=True, **kw)


def test_c6_completas_saem_em_horas_diferentes():
    def devida(busca_id, hora, base=7):
        return full_sweep_due(_busca(id=busca_id),
                              datetime(2026, 12, 10, hora, 0), base)

    assert devida(15, 4) and not devida(15, 3)   # 15 % 6 = 3
    assert devida(12, 7) and not devida(12, 6)   # 12 % 6 = 0
    assert devida(17, 2) and not devida(17, 1)   # 17 % 6 = 5
    # hora 0 continua valendo para todas
    assert all(devida(i, 0, base=0) for i in range(1, 8))


# ------------------------------------------------------------ C7 ----------

def test_c7_watchdog_encerra_se_o_remetente_para_de_bater(sf, cfg):
    worker = Worker(sf, cfg, client=FakeWallapopClient(pages=[[]]),
                    pool=FakePool([]))
    sender = TelegramSender(sf, http=FakeHttp([]), sleep=lambda _s: None)
    saidas = []
    dog = Watchdog(worker, exit_fn=lambda: saidas.append(1), outros=[sender])
    worker.last_loop_at = utcnow()
    sender.step()
    assert sender.last_beat_at is not None
    dog.check()
    assert saidas == []
    sender.last_beat_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert saidas == [1]


def test_c7_retry_after_enorme_nao_passa_do_watchdog(sf):
    _sender_setup(sf, photo=False)
    http = FakeHttp([_R({"ok": False, "parameters": {"retry_after": 3600}})])
    sonos = []
    sender = TelegramSender(sf, http=http, sleep=sonos.append)
    sender.step()
    assert sonos == [float(RETRY_AFTER_MAX_S)]
    assert RETRY_AFTER_MAX_S < worker_mod.WATCHDOG_STALE_S
    with sf() as s:
        assert s.query(Notification).one().status == "pending"


def test_c7_o_app_entrega_o_remetente_ao_watchdog(cfg, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    vigiados = []

    class _Parada:
        def __init__(self, *a, **kw):
            self.name = "parada"
            vigiados.extend(kw.get("outros", ()))

        def start(self):
            pass

        def join(self, timeout=None):
            pass

    for nome in ("Worker", "LacoIA", "Watchdog"):
        monkeypatch.setattr(worker_mod, nome, _Parada)
    monkeypatch.setattr("app.telegram.TelegramSender.start", lambda self: None)
    monkeypatch.setattr("app.telegram.TelegramSender.join",
                        lambda self, timeout=None: None)
    monkeypatch.setattr("app.telegram.CommandPoller.start", lambda self: None)
    monkeypatch.setattr("app.telegram.CommandPoller.join",
                        lambda self, timeout=None: None)
    with TestClient(create_app(cfg, start_threads=True)):
        pass
    assert any(isinstance(v, TelegramSender) for v in vigiados)
