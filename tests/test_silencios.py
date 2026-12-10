"""Silencio: o que o portao calou perto do teto deixa rastro para revisao."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.ai.analyze import (
    motivo_do_silencio,
    notificar_vinculo_novo,
    repontuar_pendentes,
    should_notify,
)
from app.ai.portao import (
    MOTIVO_ABAIXO_DO_TETO,
    MOTIVO_FORA_DA_VARIANTE,
    MOTIVO_TELA,
)
from app.db import utcnow
from app.fila_vendedores import _apply_result
from app.models import Analysis, Listing, Notification, Search, Seller, Silencio
from app.silencios import (
    MOTIVO_ANTES_DA_BASELINE,
    MOTIVO_CONTA_APAGADA,
    MOTIVO_DESCARTADO_NA_MAO,
    MOTIVO_JA_NA_FILA,
    MOTIVO_MESMO_PRECO,
    MOTIVO_RESERVADO,
    MOTIVO_SEM_DESTINO,
    MOTIVO_SEM_ENVIO,
    MOTIVO_SENSOR,
    MOTIVO_SUMIU,
    MOTIVO_VENDEDOR_SUSPEITO,
    NAO_REGISTRA,
    registrar_silencio,
)
from app.telegram import enqueue_alert
from app.vendedores import ResultadoVendedor
from tests.factories import make_listing, make_search
from tests.fakes import nota_fixa


def _analise(listing, **kw):
    dados = dict(
        status="done",
        profile_key="iphone",
        is_product=True,
        score=80,
        ref_kind="exact",
        extracted="{}",
        risk_flags="[]",
    )
    dados.update(kw)
    return Analysis(listing_id=listing.id, trigger="new", **dados)


def _cenario(s, preco=450.0, **kw_busca):
    busca = dict(teto_eur=500.0, margem_pct=10.0, profile_key="iphone")
    busca.update(kw_busca)
    search = make_search(s, **busca)
    listing = make_listing(s, search, price=preco)
    analysis = _analise(listing)
    s.add(analysis)
    s.flush()
    return search, listing, analysis


def _linhas(sf):
    with sf() as s:
        return s.execute(select(Silencio)).scalars().all()


def test_registra_abaixo_do_teto(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        assert registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)
        s.commit()
    (linha,) = _linhas(sf)
    assert (linha.motivo, linha.price_at) == (MOTIVO_TELA, 450.0)


def test_registra_na_banda_e_nao_acima(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 540.0)
        assert registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)
        listing.price = 560.0
        outra = make_search(s, teto_eur=500.0, margem_pct=10.0)
        assert not registrar_silencio(s, listing, outra, analysis, MOTIVO_TELA)


def test_busca_sem_teto_nao_registra(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0, teto_eur=None)
        assert not registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)


@pytest.mark.parametrize("motivo", sorted(NAO_REGISTRA))
def test_motivo_transitorio_nao_registra(sf, motivo):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        assert not registrar_silencio(s, listing, search, analysis, motivo)
        s.commit()
    assert _linhas(sf) == []


def test_upsert_mantem_uma_linha_e_atualiza_motivo(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)
        s.commit()
    (primeira,) = _linhas(sf)
    criado = primeira.criado_em
    with sf() as s:
        listing = s.query(Listing).one()
        search = s.query(Search).one()
        analysis = s.query(Analysis).one()
        registrar_silencio(s, listing, search, analysis, MOTIVO_RESERVADO)
        s.commit()
    (linha,) = _linhas(sf)
    assert linha.motivo == MOTIVO_RESERVADO
    assert linha.criado_em == criado


def test_linha_comentada_fica_congelada(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)
        s.flush()
        s.query(Silencio).one().comentario = "devia ter avisado"
        s.flush()  # o upsert e SQL puro: nao dispara o autoflush
        listing.price = 400.0
        registrar_silencio(s, listing, search, analysis, MOTIVO_RESERVADO)
        s.commit()
    (linha,) = _linhas(sf)
    assert (linha.motivo, linha.price_at) == (MOTIVO_TELA, 450.0)


def test_traseira_trincada_usa_o_teto_reduzido(sf):
    descricao = "Defectos: cristal trasero agrietado"
    with sf() as s:
        search, listing, analysis = _cenario(s, 480.0)
        listing.description = descricao
        assert not registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)
        listing.price = 470.0
        assert registrar_silencio(s, listing, search, analysis, MOTIVO_TELA)


# ------------------------------------------------ motivo espelha should_notify


def _mexe_sem_envio(s, search, listing, analysis):
    listing.shipping = False
    search.api_params = '{"is_shippable": "true"}'


def _mexe_sensor(s, search, listing, analysis):
    search.notify_enabled = False


def _mexe_baseline(s, search, listing, analysis):
    search.baseline_done = False


def _mexe_descartado(s, search, listing, analysis):
    listing.discarded = True


def _mexe_reservado(s, search, listing, analysis):
    listing.reserved = True


def _mexe_sumiu(s, search, listing, analysis):
    listing.status = "gone"


def _mexe_variante(s, search, listing, analysis):
    search.variantes_permitidas = "iphone_15*"
    analysis.variant_key = "iphone_11_64"


def _mexe_suspeito(s, search, listing, analysis):
    search.bloquear_vendedor_suspeito = True
    listing.posted_at = utcnow()
    listing.seller_id = "v1"
    s.add(
        Seller(
            id="v1",
            situacao="ok",
            vendas=0,
            visto_em=utcnow(),
            registrado_em=utcnow() - timedelta(days=3),
        )
    )


def _mexe_sem_rota(s, search, listing, analysis):
    search.chat_id = ""


def _mexe_pendente(s, search, listing, analysis):
    s.add(
        Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id="-1",
            reason="new",
            text="x",
            status="pending",
        )
    )


def _mexe_mesmo_preco(s, search, listing, analysis):
    s.add(
        Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id="-1",
            reason="new",
            text="x",
            status="sent",
            price_at=listing.price,
        )
    )


def _nada(s, search, listing, analysis):
    pass


@pytest.mark.parametrize(
    "mexe,esperado",
    [
        (_nada, None),
        (_mexe_sem_envio, MOTIVO_SEM_ENVIO),
        (_mexe_sensor, MOTIVO_SENSOR),
        (_mexe_baseline, MOTIVO_ANTES_DA_BASELINE),
        (_mexe_descartado, MOTIVO_DESCARTADO_NA_MAO),
        (_mexe_reservado, MOTIVO_RESERVADO),
        (_mexe_sumiu, MOTIVO_SUMIU),
        (_mexe_variante, MOTIVO_FORA_DA_VARIANTE),
        (_mexe_suspeito, MOTIVO_VENDEDOR_SUSPEITO),
        (_mexe_sem_rota, MOTIVO_SEM_DESTINO),
        (_mexe_pendente, MOTIVO_JA_NA_FILA),
        (_mexe_mesmo_preco, MOTIVO_MESMO_PRECO),
    ],
)
def test_motivo_do_silencio_espelha_should_notify(sf, mexe, esperado):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        mexe(s, search, listing, analysis)
        s.flush()
        motivo = motivo_do_silencio(s, listing, search, analysis)
        assert motivo == esperado
        assert should_notify(s, listing, search, analysis) is (esperado is None)


# ------------------------------------------------------- pontos de captura


def test_vinculo_novo_calado_grava_e_commita(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0, variantes_permitidas="iphone_15*")
        analysis.variant_key = "iphone_11_64"
        lid, sid = listing.id, search.id
        s.commit()

    def falha(*a, **k):
        pytest.fail("nao devia enfileirar")

    assert notificar_vinculo_novo(sf, lid, sid, enqueue=falha) is False
    (linha,) = _linhas(sf)
    assert linha.motivo == MOTIVO_FORA_DA_VARIANTE


def test_repontuacao_grava_silencio_da_tela(sf, cfg):
    with sf() as s:
        search = make_search(s, teto_eur=500.0, margem_pct=10.0, profile_key="iphone")
        listing = make_listing(s, search, price=300.0, description="pantalla rota")
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                profile_key="iphone",
                is_product=True,
                score=None,
                ref_kind="none",
                score_version=None,
                extracted="{}",
            )
        )
        s.commit()

    repontuar_pendentes(
        sf, cfg, pontuar=nota_fixa(80), enqueue=lambda *a, **k: pytest.fail("nao enfileira")
    )
    (linha,) = _linhas(sf)
    assert linha.motivo == MOTIVO_TELA


def test_conta_apagada_no_enqueue_deixa_rastro(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        listing.seller_id = "v1"
        s.add(Seller(id="v1", situacao="sumiu", visto_em=utcnow()))
        s.flush()
        enqueue_alert(s, listing, analysis, "new", search)
        s.commit()
    with sf() as s:
        assert s.query(Notification).count() == 0
    (linha,) = _linhas(sf)
    assert linha.motivo == MOTIVO_CONTA_APAGADA


def test_fila_de_vendedor_not_found_registra(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        n = Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id="-1",
            reason="new",
            text="x",
            status="waiting_seller",
            seller_deadline_at=utcnow() + timedelta(seconds=100),
            seller_next_attempt_at=utcnow(),
        )
        s.add(n)
        s.commit()
        nid = n.id
    _apply_result(sf, nid, ResultadoVendedor("not_found", None), utcnow())
    with sf() as s:
        assert s.get(Notification, nid).status == "filtered"
    (linha,) = _linhas(sf)
    assert linha.motivo == MOTIVO_CONTA_APAGADA


def test_enqueue_grava_motivo_do_portao_e_realerta_preserva_comentario(sf):
    with sf() as s:
        search, listing, analysis = _cenario(s, 450.0)
        enqueue_alert(s, listing, analysis, "new", search)
        s.flush()
        notif = s.query(Notification).one()
        assert notif.motivo == MOTIVO_ABAIXO_DO_TETO
        notif.status = "sent"
        notif.comentario = "bom alerta"
        notif.motivo = "velho"
        s.commit()
        listing.price = 400.0
        enqueue_alert(s, listing, analysis, "price_drop", search, realert=True)
        s.commit()
    with sf() as s:
        notif = s.query(Notification).one()
        assert notif.motivo == MOTIVO_ABAIXO_DO_TETO
        assert notif.comentario == "bom alerta"
