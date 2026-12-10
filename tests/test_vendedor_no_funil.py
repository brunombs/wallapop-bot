"""O vendedor onde ele muda o resultado: mensagem, porta do funil e mediana."""

from datetime import datetime, timedelta

from app.ai.analyze import should_notify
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
        risk_flags="[]",
    )
    dados.update(kw)
    return Analysis(listing_id=listing.id, trigger="new", **dados)


# ------------------------------------------------------ a linha da mensagem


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
    # Ausencia de linha parece ausencia da funcionalidade. Todo alerta precisa
    # distinguir "conta estabelecida", "conta nova" e "nao consegui medir".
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


# ---------------------------------------------------------- a porta do funil


def test_trava_desligada_deixa_passar_o_suspeito(sf):
    # O padrao. A suspeita vira carimbo, nunca silencio, ate o dono decidir.
    with sf() as s:
        search = make_search(s, bloquear_vendedor_suspeito=False)
        listing = make_listing(s, search, price=300.0)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=3, vendas=0)
        assert should_notify(s, listing, search, _analise(listing)) is True


def test_trava_ligada_cala_o_suspeito(sf):
    """A idade da conta e medida NO DIA DO ANUNCIO, nunca no dia de hoje.

    Este teste falhou sozinho de 30/09 a 24/11/2026: ele cria a conta 3 dias
    antes de uma data fixa (03/09), e a porta media a idade contra o relogio
    real. Passados 30 dias, a conta "envelhecia" e o golpista do anuncio de
    setembro virava vendedor estabelecido. O anuncio tem data; a regra usa a
    data dele (`posted_at`).
    """
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0, posted_at=AGORA)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=3, vendas=0)
        s.commit()
        assert should_notify(s, listing, search, _analise(listing)) is False


def test_sem_data_de_publicacao_vale_o_primeiro_avistamento(sf):
    # `posted_at` vem da API e pode faltar; o primeiro avistamento e a melhor
    # aproximacao do dia do anuncio (o bot ve anuncio novo em minutos).
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0, posted_at=None, first_seen_at=AGORA)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=3, vendas=0)
        s.commit()
        assert should_notify(s, listing, search, _analise(listing)) is False


def test_conta_de_menos_de_7_dias_e_calada_mesmo_com_vendas(sf):
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0, posted_at=AGORA)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=5, vendas=4)
        s.commit()
        assert should_notify(s, listing, search, _analise(listing)) is False


def test_busca_nova_nasce_com_a_trava_ligada(sf):
    # Combinado em 22/11/2026: calar o suspeito e o padrao; a busca desliga
    # se quiser.
    from app.models import Search

    with sf() as s:
        search = Search(name="x", url="u", api_params="{}")
        s.add(search)
        s.commit()
        assert search.bloquear_vendedor_suspeito is True


def test_trava_ligada_nao_cala_vendedor_desconhecido(sf):
    # ESTE morde. A coleta e melhor esforco: balde cheio, timeout ou conta
    # sumida deixam o vendedor sem retrato. Calar o que nao se mediu
    # transformaria uma falha de rede em alerta perdido, em silencio.
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0)
        listing.seller_id = "v1"  # sem linha em `sellers`
        s.commit()
        assert should_notify(s, listing, search, _analise(listing)) is True


def test_trava_ligada_nao_cala_vendedor_estabelecido(sf):
    with sf() as s:
        search = make_search(s)
        search.bloquear_vendedor_suspeito = True
        listing = make_listing(s, search, price=300.0)
        listing.seller_id = "v1"
        _vendedor(s, "v1", dias=2969, vendas=45)
        s.commit()
        assert should_notify(s, listing, search, _analise(listing)) is True


# ----------------------------------------------------------------- mediana


def _comparavel(s, search, price, seller_id, profile_key="iphone"):
    """Um comparavel de verdade: anuncio com vendedor + analise concluida."""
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
            risk_flags="[]",
        )
    )
    s.commit()
    return listing


def test_mediana_ignora_o_anuncio_de_vendedor_suspeito(sf):
    # A isca (PS5 a 150 num mercado de 400) nao e comparavel barato: e preco
    # que nao existe. Enquanto contava, puxava a mediana e calava desconto real.
    with sf() as s:
        search = make_search(s)
        _comparavel(s, search, 400.0, "vbom")
        _comparavel(s, search, 150.0, "visca")
        _vendedor(s, "vbom", dias=2969, vendas=45, veredito="ok")
        _vendedor(s, "visca", dias=1, vendas=0, veredito="suspeito")
        precos = reference_prices(
            s, Config(), "ps5_slim", Analysis.variant_key, "outro", "iphone", ("bom",)
        )
    assert precos == [400.0]


def test_mediana_mantem_o_anuncio_de_vendedor_desconhecido(sf):
    # Cobertura parcial e o normal: so quem passou pelo detalhe tem vendedor.
    # O filtro tem de remover suspeito CONHECIDO e nada alem disso.
    with sf() as s:
        search = make_search(s)
        _comparavel(s, search, 400.0, "vbom")
        _comparavel(s, search, 380.0, "vsem")  # sem linha em sellers
        _vendedor(s, "vbom", dias=2969, vendas=45, veredito="ok")
        precos = reference_prices(
            s, Config(), "ps5_slim", Analysis.variant_key, "outro", "iphone", ("bom",)
        )
    assert sorted(precos) == [380.0, 400.0]
