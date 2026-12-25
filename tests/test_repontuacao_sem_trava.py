"""Scoring reads the medians without the write lock, and never keeps a stale score."""

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, text

import app.db
from app.ai import analyze, score
from app.ai.analyze import (
    PriceDropWork,
    finish_price_drops,
    process_pending,
    repontuar_pendentes,
)
from app.ai.score import SCORE_VERSION, rescore, score_analysis
from app.db import make_engine, make_session_factory, utcnow
from app.models import Analysis, Base, Listing, Notification, Search
from app.retencao import apagar_anuncios
from tests.factories import make_comparaveis, make_listing, make_search
from tests.fakes import FakePool
from tests.test_analyze import PAYLOAD_IPHONE, _extraido

CHAVE = "iphone_13_pro_128"

# The two branches of the rescoring queue.
RAMOS = {
    "versao antiga": dict(
        score_version=SCORE_VERSION - 1,
        score=55,
        ref_kind="exact",
        ref_price=350.0,
        ref_count=9,
        discount_pct=0.08,
        variant_key="chave_antiga",
        fallback_key="antiga",
    ),
    "referencia faltando": dict(
        score_version=SCORE_VERSION, score=None, ref_kind="none", variant_key=CHAVE, confidence=1.0
    ),
}


@pytest.fixture(params=RAMOS.values(), ids=RAMOS.keys())
def ramo(request):
    return request.param


def _alvo(sf, comparaveis=(380.0, 400.0, 400.0, 420.0, 400.0), listing_id="alvo", **analise) -> int:
    campos = dict(
        trigger="new",
        status="done",
        profile_key="iphone",
        is_product=True,
        extracted=PAYLOAD_IPHONE,
        scored_at=utcnow() - timedelta(hours=7),
    )
    with sf() as s:
        search = s.query(Search).first() or make_search(s, profile_key="iphone", min_score=70)
        make_comparaveis(s, search, comparaveis)
        listing = make_listing(s, search, id=listing_id, price=320.0, detail_fetched=True)
        analysis = Analysis(listing_id=listing.id, **{**campos, **analise})
        s.add(analysis)
        s.commit()
        return analysis.id


def _linha(sf, analysis_id) -> dict:
    with sf() as s:
        return dict(
            s.execute(text("SELECT * FROM analyses WHERE id = :i"), {"i": analysis_id})
            .mappings()
            .one()
        )


def _nota_certa(sf, cfg, analysis_id) -> tuple:
    """What scoring from the current database gives, without storing it."""
    with sf() as s:
        analysis = s.get(Analysis, analysis_id)
        rescore(s, cfg, s.get(Listing, analysis.listing_id), analysis)
        nota = _nota(analysis)
        s.rollback()
        return nota


def _nota(analysis) -> tuple:
    return tuple(
        getattr(analysis, c)
        for c in ("ref_kind", "ref_price", "ref_count", "discount_pct", "score", "variant_key")
    )


def _baixar_preco(sf, preco: float) -> PriceDropWork:
    with sf() as s:
        listing = s.get(Listing, "alvo")
        antes, listing.price = listing.price, preco
        s.commit()
    return PriceDropWork("alvo", antes)


def _com_interrupcao(pontuar, interromper):
    """`pontuar` followed, the first time only, by another writer's work."""
    precos = []

    def _pontuar(session, cfg, listing, analysis):
        pontuar(session, cfg, listing, analysis)
        precos.append(listing.price)
        if len(precos) == 1:
            interromper()

    return _pontuar, precos


# --- the lock -------------------------------------------------------------------


def _repontuar(sf, cfg, ramo):
    _alvo(sf, **ramo)
    return lambda: repontuar_pendentes(sf, cfg)


def _extrair(sf, cfg, _ramo):
    _alvo(sf, status="pending", is_product=None, extracted="{}", scored_at=None)
    return lambda: process_pending(sf, FakePool([[_extraido("alvo", storage_gb=128)]]), cfg)


def _queda(sf, cfg, ramo):
    _alvo(sf, **{**ramo, "variant_key": CHAVE})
    works = [_baixar_preco(sf, 300.0)]
    return lambda: finish_price_drops(sf, cfg, works)


@pytest.mark.parametrize("comparaveis", [5, 1], ids=["com mediana", "sem mediana"])
@pytest.mark.parametrize("preparar", [_repontuar, _extrair, _queda])
def test_outro_escritor_grava_durante_as_medianas(sf, cfg, ramo, preparar, comparaveis):
    acao = preparar(sf, replace(cfg, ref_min_samples=5 if comparaveis == 5 else 50), ramo)
    outro = sqlite3.connect(cfg.db_path, timeout=0)
    gravacoes = []

    def _gravar(_conn, _cursor, sql, *_resto):
        if "max(analyses.id)" in sql:
            outro.execute("INSERT INTO settings (key, value) VALUES (?, '')", (len(gravacoes),))
            outro.commit()
            gravacoes.append(sql)

    engine = sf.kw["bind"]
    event.listen(engine, "after_cursor_execute", _gravar)
    try:
        acao()
    finally:
        event.remove(engine, "after_cursor_execute", _gravar)
        outro.close()

    # Without a median the coverage query runs too.
    assert len(gravacoes) == (1 if comparaveis == 5 else 2)
    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id="alvo").one()
        assert analysis.ref_kind == ("exact" if comparaveis == 5 else "none")
        assert analysis.variant_key == CHAVE


# --- another writer in the middle -------------------------------------------------


@pytest.mark.parametrize("queda_concluida", [True, False])
def test_preco_novo_no_meio_da_conta_nao_fica_com_a_nota_velha(sf, cfg, ramo, queda_concluida):
    analysis_id = _alvo(sf, **ramo)

    def _outra_thread():
        work = _baixar_preco(sf, 290.0)
        if queda_concluida:
            finish_price_drops(sf, cfg, [work])

    pontuar, precos = _com_interrupcao(rescore, _outra_thread)
    repontuar_pendentes(sf, cfg, pontuar=pontuar)

    assert precos == [320.0, 290.0]
    with sf() as s:
        analysis = s.get(Analysis, analysis_id)
        assert _nota(analysis) == _nota_certa(sf, cfg, analysis_id)
        assert (analysis.ref_kind, analysis.discount_pct) == ("exact", 0.275)
        aviso = s.query(Notification).one()
        assert (aviso.price_at, aviso.score) == (290.0, analysis.score)


def test_preco_novo_no_meio_da_extracao_avisa_com_a_nota_certa(sf, cfg):
    _alvo(sf, status="pending", is_product=None, extracted="{}", scored_at=None)
    pontuar, precos = _com_interrupcao(score_analysis, lambda: _baixar_preco(sf, 290.0))
    process_pending(
        sf, FakePool([[_extraido("alvo", storage_gb=128, confidence=1.0)]]), cfg, pontuar=pontuar
    )

    assert precos == [320.0, 290.0]
    with sf() as s:
        aviso = s.query(Notification).one()
        assert (aviso.price_at, aviso.score, aviso.reason) == (290.0, 90, "new")


def test_queda_e_repontuacao_juntas_nao_misturam_as_colunas(sf, cfg):
    """The ORM only writes what changed since the read, so two scores could mix."""
    analysis_id = _alvo(
        sf, comparaveis=(380.0, 400.0, 400.0, 420.0), **RAMOS["referencia faltando"], ref_count=0
    )
    work = _baixar_preco(sf, 300.0)

    def _amostra_cresce_e_a_outra_thread_repontua():
        with sf() as s:
            make_comparaveis(s, s.query(Search).one(), [400.0])
            s.commit()
        repontuar_pendentes(sf, cfg)

    pontuar, precos = _com_interrupcao(score_analysis, _amostra_cresce_e_a_outra_thread_repontua)
    finish_price_drops(sf, cfg, [work], pontuar=pontuar)

    assert len(precos) == 2
    with sf() as s:
        assert _nota(s.get(Analysis, analysis_id))[:4] == ("exact", 400.0, 5, 0.25)
    assert _nota(_objeto(sf, analysis_id)) == _nota_certa(sf, cfg, analysis_id)


def _objeto(sf, analysis_id):
    with sf() as s:
        return s.get(Analysis, analysis_id)


def _apagar(sf):
    with sf() as s:
        apagar_anuncios(s, ["alvo"])
        s.commit()


def test_anuncio_apagado_no_meio_nao_derruba_o_resto_do_ciclo(sf, cfg, ramo):
    _alvo(sf, **ramo)
    outro = _alvo(sf, comparaveis=(), listing_id="seguinte", **ramo)
    pontuar, precos = _com_interrupcao(rescore, lambda: _apagar(sf))

    repontuar_pendentes(sf, cfg, pontuar=pontuar)

    assert len(precos) == 2
    with sf() as s:
        assert s.get(Listing, "alvo") is None
        assert s.get(Analysis, outro).ref_kind == "exact"
        assert [n.listing_id for n in s.query(Notification)] == ["seguinte"]


def test_anuncio_apagado_no_meio_da_queda(sf, cfg):
    _alvo(sf, **RAMOS["referencia faltando"])
    work = _baixar_preco(sf, 300.0)
    pontuar, _ = _com_interrupcao(score_analysis, lambda: _apagar(sf))
    assert finish_price_drops(sf, cfg, [work], pontuar=pontuar) == 0


# --- failures -----------------------------------------------------------------------


@pytest.mark.parametrize("onde", ["compute_reference", "compute_pre_score"])
def test_falha_no_meio_devolve_a_analise_intacta_para_a_fila(sf, cfg, ramo, onde, monkeypatch):
    analysis_id = _alvo(sf, **ramo)
    antes = _linha(sf, analysis_id)

    def _quebra(*_args):
        raise RuntimeError("caiu")

    with monkeypatch.context() as m:
        m.setattr(score, onde, _quebra)
        with pytest.raises(RuntimeError):
            repontuar_pendentes(sf, cfg)

    assert _linha(sf, analysis_id) == antes
    assert repontuar_pendentes(sf, cfg) == 1
    assert _nota(_objeto(sf, analysis_id)) == _nota_certa(sf, cfg, analysis_id)


# --- same result as flushing before the medians ---------------------------------------


def _acervo(sf):
    """One listing per outcome; the new keys are not in the database yet."""

    def _payload(**kw):
        return json.dumps({**json.loads(PAYLOAD_IPHONE), **kw})

    titulos = {
        "aproximada": "iPhone 13 Pro 128GB o 256GB",
        "ambigua": "iPhone",
        "propria chave": "iPhone 15 256GB",
        "carona": "iPhone 14 512GB",
        "novo 1": "iPhone 15 128GB",
        "novo 2": "iPhone 14 512GB, pantalla rota",
    }

    agora = utcnow()
    casos = {
        "exata": {},
        "defeito": dict(extracted=_payload(condition="defeito_leve", defects=["pantalla rota"])),
        "sucata": dict(extracted=_payload(condition="pecas")),
        "aproximada": {},
        "ambigua": dict(extracted=_payload(model="iphone")),
        "recusada": dict(is_product=False),
        # The only other listing of the variant is from another day, so these
        # are covered only if their own new key counts.
        "propria chave": dict(extracted=_payload(model="iphone 15", storage_gb=256)),
        "carona": dict(extracted=_payload(model="iphone 14", storage_gb=512)),
    }
    with sf() as s:
        busca = make_search(s, id=1, profile_key="iphone", min_score=70, teto_eur=350)
        make_search(s, id=2, profile_key="iphone", min_score=99)
        make_comparaveis(s, busca, [380.0, 400.0, 400.0, 420.0, 400.0, 390.0])
        make_comparaveis(s, busca, [600.0], variante="iphone_15_256")
        for analise in s.query(Analysis).filter_by(variant_key=CHAVE):
            analise.fallback_key = "iphone_13_pro"
        for i, (nome, analise) in enumerate(casos.items()):
            for versao, ref in ((SCORE_VERSION - 1, "exact"), (SCORE_VERSION, "none")):
                listing_id = f"{nome} {versao}"
                titulo = titulos.get(nome, "iPhone 13 Pro 128GB")
                make_listing(s, busca, id=listing_id, title=titulo, price=300.0 + i)
                campos = dict(is_product=True, extracted=PAYLOAD_IPHONE) | analise
                s.add(
                    Analysis(
                        listing_id=listing_id,
                        trigger="new",
                        status="done",
                        profile_key="iphone",
                        variant_key="chave_antiga",
                        fallback_key="antiga",
                        score_version=versao,
                        ref_kind=ref,
                        scored_at=agora - timedelta(hours=7),
                        **campos,
                    )
                )
        for i in range(3):
            titulo = titulos.get(f"novo {i}", "iPhone 13 Pro 128GB")
            make_listing(
                s, busca, id=f"novo {i}", title=titulo, price=280.0 + i, detail_fetched=True
            )
            s.add(Analysis(listing_id=f"novo {i}", trigger="new", profile_key="iphone"))
        s.commit()


def _retrato(sf) -> dict:
    with sf() as s:
        return {
            tabela: s.execute(text(f"SELECT * FROM {tabela} ORDER BY id")).fetchall()
            for tabela in ("analyses", "notifications", "silencios")
        } | {"lixo": s.execute(text("SELECT id, lixo FROM listings ORDER BY id")).fetchall()}


def _rodar(tmp_path, cfg, nome, monkeypatch) -> dict:
    agora = datetime(2026, 12, 1, 12)

    class _Congelado(datetime):
        @classmethod
        def now(cls, tz=None):
            return agora.replace(tzinfo=tz)

    monkeypatch.setattr(app.db, "datetime", _Congelado)
    monkeypatch.setattr("tests.factories._seq", iter(range(10_000)))
    monkeypatch.setattr(analyze, "_volta", 0)
    engine = make_engine(str(tmp_path / nome))
    Base.metadata.create_all(engine)
    sf = make_session_factory(engine)
    _acervo(sf)
    respostas = [
        _extraido("novo 0", storage_gb=128),
        _extraido("novo 1", model="iphone 15", storage_gb=128),
        _extraido("novo 2", model="iphone 14", storage_gb=512, defects=["pantalla rota"]),
    ]
    process_pending(sf, FakePool([respostas]), cfg)
    repontuar_pendentes(sf, cfg)
    with sf() as s:
        for listing in s.query(Listing).filter(Listing.id.like("%a %")):
            listing.price = 250.0
        works = [PriceDropWork(i, 300.0) for (i,) in s.query(Listing.id).filter_by(price=250.0)]
        s.commit()
    finish_price_drops(sf, cfg, works)
    retrato = _retrato(sf)
    engine.dispose()
    return retrato


def test_mesmo_resultado_de_gravar_antes_das_medianas(tmp_path, cfg, monkeypatch):
    novo = _rodar(tmp_path, cfg, "novo.db", monkeypatch)

    def _gravando_antes(session, cfg, listing, analysis, pontuar):
        pontuar(session, cfg, listing, analysis)
        return True

    monkeypatch.setattr(analyze, "_pontuar_sem_travar", _gravando_antes)
    antigo = _rodar(tmp_path, cfg, "antigo.db", monkeypatch)

    assert novo == antigo
    tipos = {linha.ref_kind for linha in novo["analyses"]}
    assert tipos >= {"exact", "fallback", "none", "carona", "ambiguous"}
    assert novo["notifications"] and novo["silencios"]


def test_a_propria_chave_nova_conta_na_cobertura(sf, cfg):
    analysis_id = _alvo(sf, comparaveis=(400.0,), **RAMOS["versao antiga"])
    repontuar_pendentes(sf, cfg)
    assert _objeto(sf, analysis_id).ref_kind == "none"
