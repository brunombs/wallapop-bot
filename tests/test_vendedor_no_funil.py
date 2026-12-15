"""The seller where it matters: alert text, funnel gate and median."""

from datetime import datetime, timedelta

import pytest

from app.ai.analyze import motivo_do_silencio
from app.ai.score import reference_prices
from app.config import Config
from app.models import Analysis, Seller
from app.telegram import linha_do_vendedor, render_alert
from tests.factories import make_listing, make_search

AGORA = datetime(2026, 9, 3, 12, 0, 0)


def _vendedor(
    s, seller_id, *, dias=None, vendas=None, nota=None, situacao="ok", veredito=None, visto_em=None
):
    vendedor = Seller(
        id=seller_id,
        situacao=situacao,
        veredito=veredito,
        registrado_em=None if dias is None else AGORA - timedelta(days=dias),
        vendas=vendas,
        nota=nota,
        visto_em=visto_em or AGORA,
    )
    s.add(vendedor)
    s.commit()
    return vendedor


def _analise(listing, **kw):
    dados = dict(
        ref_price=400.0,
        discount_pct=0.25,
        ref_count=10,
        ref_kind="exact",
        profile_key="iphone",
        score=85,
        verdict="",
        condition="bom",
        extracted="{}",
    )
    dados.update(kw)
    return Analysis(listing_id=listing.id, trigger="new", **dados)


def test_linha_marca_a_conta_nova_sem_vendas():
    vendedor = Seller(id="v1", situacao="ok", vendas=0, registrado_em=AGORA - timedelta(days=26))
    linha = linha_do_vendedor(vendedor, AGORA)
    assert linha.startswith("⚠️")
    assert "ha 26 dias" in linha and "nenhuma venda" in linha


def test_linha_do_vendedor_estabelecido_nao_alarma():
    vendedor = Seller(
        id="v1", situacao="ok", vendas=45, nota=4.8, registrado_em=AGORA - timedelta(days=2969)
    )
    linha = linha_do_vendedor(vendedor, AGORA)
    assert not linha.startswith("⚠️")
    assert "desde 07/2018" in linha and "45 vendas" in linha and "nota 4.8" in linha


def test_vendedor_desconhecido_nao_gera_linha():
    # every alert distinguishes established, new and unmeasured accounts
    assert linha_do_vendedor(None, AGORA) == "Vendedor: não foi possível consultar"
    assert (
        linha_do_vendedor(Seller(id="v1", situacao="sumiu"), AGORA)
        == "⚠️ Vendedor: conta não existe mais"
    )
    assert (
        linha_do_vendedor(
            Seller(id="v1", situacao="ok", registrado_em=AGORA - timedelta(days=10), vendas=None),
            AGORA,
        )
        == "Vendedor: conta criada em 24/08/2026, vendas indisponíveis"
    )


def test_alerta_inclui_a_linha_do_vendedor(sf, monkeypatch):
    monkeypatch.setattr("app.telegram.utcnow", lambda: AGORA)
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=300.0, posted_at=AGORA)
        listing.seller_id = "v1"
        vendedor = _vendedor(s, "v1", dias=26, vendas=0)
        texto = render_alert(listing, _analise(listing), "new", search, seller=vendedor)
    assert "⚠️ Vendedor" in texto


def test_trava_desligada_deixa_passar_o_suspeito(sf):
    # with the block off, suspicion only labels the alert
    with sf() as s:
        search = make_search(s, bloquear_vendedor_suspeito=False)
        listing = make_listing(s, search, price=300.0)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=3, vendas=0)
        assert motivo_do_silencio(s, listing, search, _analise(listing)) is None


@pytest.mark.parametrize(
    "datas, dias, vendas",
    [
        ({"posted_at": AGORA}, 3, 0),
        # `posted_at` may be missing, so the first sighting stands in
        ({"posted_at": None, "first_seen_at": AGORA}, 3, 0),
        ({"posted_at": AGORA}, 5, 4),
    ],
    ids=["conta-nova-sem-vendas", "sem-data-de-publicacao", "menos-de-7-dias-com-vendas"],
)
def test_trava_ligada_cala_vendedor_suspeito(sf, datas, dias, vendas):
    """Account age is measured at the listing date, never today."""
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0, **datas)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=dias, vendas=vendas)
        s.commit()
        assert motivo_do_silencio(s, listing, search, _analise(listing)) is not None


def test_busca_nova_nasce_com_a_trava_ligada(sf):
    # blocking suspicious sellers is the default
    from app.models import Search

    with sf() as s:
        search = Search(name="x", url="u", api_params="{}")
        s.add(search)
        s.commit()
        assert search.bloquear_vendedor_suspeito is True


@pytest.mark.parametrize(
    "vendedor",
    [None, {"dias": 2969, "vendas": 45}],
    ids=["consulta-falhou", "estabelecido"],
)
def test_trava_ligada_nao_cala_vendedor_desconhecido_ou_estabelecido(sf, vendedor):
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0)
        listing.seller_id = "v1"
        if vendedor:
            _vendedor(s, "v1", **vendedor)
        s.commit()
        assert motivo_do_silencio(s, listing, search, _analise(listing)) is None


def _comparavel(s, search, price, seller_id, profile_key="iphone"):
    """A listing with a seller and a finished analysis."""
    listing = make_listing(s, search, price=price, seller_id=seller_id)
    s.add(
        Analysis(
            listing_id=listing.id,
            trigger="new",
            is_product=True,
            profile_key=profile_key,
            condition="bom",
            variant_key="ps5_slim",
            extracted="{}",
        )
    )
    s.commit()
    return listing


def test_mediana_ignora_o_anuncio_de_vendedor_suspeito(sf):
    # A bait price is not a cheap comparable and would drag the median down.
    with sf() as s:
        search = make_search(s)
        _comparavel(s, search, 400.0, "vbom")
        _comparavel(s, search, 150.0, "visca")
        _comparavel(s, search, 140.0, "vsumiu")
        _vendedor(s, "vbom", dias=2969, vendas=45, veredito="ok")
        _vendedor(s, "visca", dias=1, vendas=0, veredito="suspeito")
        _vendedor(s, "vsumiu", situacao="sumiu", veredito="desconhecido")
        precos = reference_prices(
            s, Config(), "ps5_slim", Analysis.variant_key, "outro", "iphone", ("bom",)
        )
    assert precos == [400.0]


def test_conta_apagada_cala_mesmo_com_trava_de_suspeito_desligada(sf):
    with sf() as s:
        search = make_search(s, bloquear_vendedor_suspeito=False)
        listing = make_listing(s, search, price=300.0)
        listing.seller_id = "vsumiu"
        _vendedor(s, "vsumiu", situacao="sumiu", veredito="desconhecido")
        assert (
            motivo_do_silencio(s, listing, search, _analise(listing)) == "conta do vendedor apagada"
        )


def test_conta_apagada_barra_realerta_mesmo_com_notificacao_existente(sf):
    from app.db import utcnow
    from app.models import Notification
    from app.telegram import enqueue_alert

    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=300.0, seller_id="vsumiu")
        _vendedor(s, "vsumiu", situacao="sumiu", veredito="desconhecido", visto_em=utcnow())
        analysis = _analise(listing)
        s.add(analysis)
        s.add(
            Notification(
                listing_id=listing.id,
                search_id=search.id,
                chat_id="123",
                reason="new",
                text="old",
                status="filtered",
            )
        )
        s.commit()
        enqueue_alert(s, listing, analysis, "price_drop", search, realert=True)
        s.commit()
        assert s.query(Notification).one().status == "filtered"


def test_mediana_mantem_o_anuncio_de_vendedor_desconhecido(sf):
    # Only known suspicious sellers are removed.
    with sf() as s:
        search = make_search(s)
        _comparavel(s, search, 400.0, "vbom")
        _comparavel(s, search, 380.0, "vsem")  # no row in sellers
        _vendedor(s, "vbom", dias=2969, vendas=45, veredito="ok")
        precos = reference_prices(
            s, Config(), "ps5_slim", Analysis.variant_key, "outro", "iphone", ("bom",)
        )
    assert sorted(precos) == [380.0, 400.0]
