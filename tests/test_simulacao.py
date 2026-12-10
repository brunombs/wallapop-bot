"""O portao de confianca: o que o bot TERIA alertado, sem mandar nada."""

from sqlalchemy import select

from app.ai.portao import MOTIVO_ABAIXO_DO_TETO, MOTIVO_FORA_DA_VARIANTE
from app.models import Analysis, Notification
from app.simulacao import revisar_historico, simular_busca
from tests.factories import make_listing, make_search


def test_simula_o_alvo_novo_que_alerta_pelo_teto(sf):
    with sf() as s:
        search = make_search(s, teto_eur=120, min_score=70, variantes_permitidas="iphone_12_pro*")
        bom = make_listing(s, search, price=100.0)
        s.add(
            Analysis(
                listing_id=bom.id,
                trigger="new",
                status="done",
                is_product=True,
                score=None,
                variant_key="iphone_12_pro_128",
            )
        )
        s.commit()
        linhas = simular_busca(s, search)
    assert [(x.listing_id, x.alerta, x.motivo) for x in linhas] == [
        (bom.id, True, MOTIVO_ABAIXO_DO_TETO)
    ]


def test_simula_e_explica_quem_a_lista_de_variantes_cala(sf):
    """A medição que justifica a reforma: o 17 Pro Max que a busca de 15 Pro
    encontrava agora tem um motivo escrito para não alertar."""
    with sf() as s:
        search = make_search(s, teto_eur=900, variantes_permitidas="iphone_15_pro*")
        intruso = make_listing(s, search, price=800.0)
        s.add(
            Analysis(
                listing_id=intruso.id,
                trigger="new",
                status="done",
                is_product=True,
                score=95,
                variant_key="iphone_17_pro_max_256",
            )
        )
        s.commit()
        linhas = simular_busca(s, search)
    assert linhas[0].alerta is False
    assert linhas[0].motivo == MOTIVO_FORA_DA_VARIANTE


def test_simular_nao_escreve_nada_no_banco(sf):
    """É um portão de LEITURA. Se ele enfileirasse qualquer coisa, o passo 6
    deixaria de ser a trava e passaria a ser o disparo."""
    with sf() as s:
        search = make_search(s, teto_eur=120)
        listing = make_listing(s, search, price=50.0)
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                is_product=True,
                score=None,
                variant_key="iphone_12_pro_128",
            )
        )
        s.commit()
        simular_busca(s, search)
        assert s.execute(select(Notification)).scalars().all() == []


def test_historico_diz_quais_alertas_antigos_nao_sairiam_hoje(sf):
    with sf() as s:
        nova = make_search(s, teto_eur=900, variantes_permitidas="iphone_15_pro*")
        errado = make_listing(s, nova, price=800.0)
        s.add(
            Analysis(
                listing_id=errado.id,
                trigger="new",
                status="done",
                is_product=True,
                score=95,
                variant_key="iphone_17_pro_max_256",
            )
        )
        s.add(
            Notification(
                listing_id=errado.id,
                search_id=nova.id,
                chat_id="-100200300",
                reason="new",
                text="t",
                status="sent",
                price_at=800.0,
                score=95,
            )
        )
        s.commit()
        linhas = revisar_historico(s)
    assert len(linhas) == 1
    assert linhas[0].ainda_alertaria is False
