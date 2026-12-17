"""Database performance regressions.

The query plan tests capture the SQL the app actually sends and ask SQLite
which index it uses.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event, text

from app import espaco, fila_vendedores, retencao
from app.ai.analyze import repontuar_pendentes
from app.ai.score import SCORE_VERSION
from app.api.rotas_status import _fora_do_catalogo_e_sem_chave, _recusas
from app.db import utcnow
from app.models import Analysis
from tests.factories import make_listing, make_search


def _capturar(sf, acao) -> list[tuple[str, tuple]]:
    """Runs `acao` and returns every (sql, parameters) sent to the database."""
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


def _analise(session, listing_id, **kw) -> int:
    campos = dict(
        listing_id=listing_id, trigger="new", status="done", profile_key="iphone", is_product=True
    )
    campos.update(kw)
    analise = Analysis(**campos)
    session.add(analise)
    session.flush()
    return analise.id


def test_repontuacao_usa_o_indice_proprio_e_nao_o_de_status(sf, cfg):
    vistos = _capturar(sf, lambda: repontuar_pendentes(sf, cfg, enqueue=lambda *a, **k: None))
    consultas = [
        (sql, p)
        for sql, p in vistos
        if sql.startswith("SELECT analyses.id") and "analyses.scored_at" in sql
    ]
    assert consultas
    for sql, parametros in consultas:
        plano = _plano(sf, sql, parametros)
        assert "ix_analyses_repontuacao" in plano, plano


def test_repontuacao_escolhe_so_analises_sem_nota_antigas_ou_em_espera(sf, cfg):
    velho = utcnow() - timedelta(days=1)
    atual = SCORE_VERSION
    with sf() as s:
        listing = make_listing(s, make_search(s, profile_key="iphone"))
        nula = _analise(s, listing.id, score_version=None, ref_kind="median")
        antiga = _analise(
            s, listing.id, score_version=atual - 1, score=80, ref_kind="median", scored_at=utcnow()
        )
        espera = _analise(s, listing.id, score_version=atual, ref_kind="carona", scored_at=velho)
        _analise(s, listing.id, score_version=atual, score=80, ref_kind="median", scored_at=velho)
        _analise(s, listing.id, score_version=atual, ref_kind="none", scored_at=utcnow())
        _analise(s, listing.id, score_version=atual, ref_kind="ambiguous", scored_at=velho)
        _analise(s, listing.id, status="pending", score_version=None)
        s.commit()
    escolhidas = []

    def pontuar(session, cfg_, listing_, analise):
        escolhidas.append(analise.id)

    assert repontuar_pendentes(sf, cfg, pontuar=pontuar, enqueue=lambda *a, **k: None) == 3
    assert sorted(escolhidas) == sorted([nula, antiga, espera])


def test_limite_da_repontuacao_vale_para_a_soma_das_consultas(sf, cfg):
    with sf() as s:
        listing = make_listing(s, make_search(s, profile_key="iphone"))
        for _ in range(2):
            _analise(s, listing.id, score_version=None)
            _analise(s, listing.id, score_version=SCORE_VERSION - 1)
        s.commit()
    assert (
        repontuar_pendentes(
            sf, cfg, limite=3, pontuar=lambda *a: None, enqueue=lambda *a, **k: None
        )
        == 3
    )


def test_backfill_de_vendedor_usa_o_indice_de_data(sf):
    vistos = _capturar(sf, lambda: fila_vendedores.backfill_um_vendedor(sf, None))
    consultas = [(sql, p) for sql, p in vistos if sql.startswith("SELECT listings.seller_id")]
    assert consultas
    plano = _plano(sf, *consultas[-1])
    assert "ix_listings_status_first_seen" in plano, plano


def test_poda_de_payload_usa_os_indices_parciais(sf, cfg):
    def podar():
        with sf() as s:
            retencao.podar_payloads(s, cfg)

    vistos = _capturar(sf, podar)
    updates = [(sql, p) for sql, p in vistos if sql.startswith("UPDATE listings")]
    planos = " ".join(_plano(sf, sql, p) for sql, p in updates)
    assert "ix_listings_raw_pendente" in planos, planos
    assert "ix_listings_detail_raw_pendente" in planos, planos


def test_wal_tem_teto_de_tamanho(sf):
    with sf() as s:
        assert s.execute(text("PRAGMA journal_size_limit")).scalar() == 67108864


def test_json_quebrado_nao_derruba_as_contagens_do_status(sf):
    with sf() as s:
        listing = make_listing(s, make_search(s))
        for bruto in (
            '{"refused_reason": "acessorio"}',
            '{"refused_reason": "acessorio"}',
            '{"refused_reason": ""}',
            "{oops",
            "[1]",
            None,
        ):
            _analise(s, listing.id, is_product=False, extracted=bruto)
        _analise(s, listing.id, extracted='{"unknown": "geracao"}')
        _analise(s, listing.id, extracted="{oops")
        s.commit()
        recusas = _recusas(s)
        fora, sem_chave = _fora_do_catalogo_e_sem_chave(s)
    assert dict(recusas["top"]) == {"acessorio": 2, "sem motivo declarado": 4}
    assert recusas["total"] == 6
    assert fora == {"top": [("geracao", 1)], "total": 1}
    assert sem_chave == [{"perfil": "iphone", "quantos": 2}]


def test_contagens_do_status_agrupam_no_banco_sem_carregar_o_json(sf):
    with sf() as s:
        vistos = _capturar(sf, lambda: (_recusas(s), _fora_do_catalogo_e_sem_chave(s)))
    assert all("GROUP BY" in sql for sql, _ in vistos), vistos


def test_tamanho_por_tabela_e_medido_no_maximo_uma_vez_por_hora(sf, cfg, monkeypatch):
    medicoes = []
    relogio = [1000.0]
    monkeypatch.setattr(
        espaco, "tamanho_por_tabela", lambda _s: medicoes.append(1) or [{"tabela": "x"}]
    )
    monkeypatch.setattr(espaco, "_relogio", lambda: relogio[0])
    with sf() as s:
        assert espaco.retrato(s, cfg)["tabelas"] == [{"tabela": "x"}]
        relogio[0] += 3599
        assert espaco.retrato(s, cfg)["tabelas"] == [{"tabela": "x"}]
        assert len(medicoes) == 1
        relogio[0] += 2
        espaco.retrato(s, cfg)
    assert len(medicoes) == 2


@pytest.mark.parametrize("ordem", ["recentes", "preco", "nota", "desconto"])
@pytest.mark.parametrize("dias", [0, 7])
def test_ordens_da_lista_de_anuncios_nao_varrem_a_tabela(sf, ordem, dias):
    from app.api.rotas_anuncios import consulta_de_anuncios

    consulta = consulta_de_anuncios(dias=dias, ordem=ordem)
    vistos = _capturar(sf, lambda: sf().execute(consulta).all())
    (sql, parametros) = next(v for v in vistos if "FROM listings" in v[0])
    passos = _plano(sf, sql, parametros).split(" | ")
    lidos = [p for p in passos[: passos.index("SCAN pg")] if "listings" in p]
    assert lidos and all("USING INDEX" in p for p in lidos), passos
    if ordem != "recentes":
        # The index already delivers the order, so the page needs no sort.
        assert not any("TEMP B-TREE" in p for p in passos[: passos.index("SCAN pg")]), passos


def test_ordem_por_nota_e_desconto_acompanha_a_ultima_analise_concluida(sf):
    with sf() as s:
        a = make_listing(s, id="a")
        b = make_listing(s, id="b")
        _analise(s, a.id, score=90, discount_pct=40.0)
        ultima = _analise(s, a.id, score=10, discount_pct=5.0)
        _analise(s, a.id, score=99, status="pending")
        _analise(s, b.id, score=50, discount_pct=20.0)
        s.commit()
        s.refresh(a)
        assert (a.nota_atual, a.desconto_atual) == (10, 5.0)
        s.get(Analysis, ultima).score = 60
        s.commit()
        s.refresh(a)
        assert a.nota_atual == 60
        s.delete(s.get(Analysis, ultima))
        s.commit()
        s.refresh(a)
        assert (a.nota_atual, a.desconto_atual) == (90, 40.0)
