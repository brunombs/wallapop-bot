"""Suspicious seller rule. Pure module: no database, no network."""

from datetime import datetime, timedelta

import pytest

from app.ai.vendedor import (
    DESCONHECIDO,
    DIAS_DE_CONTA_NOVA,
    DIAS_DE_CONTA_NOVISSIMA,
    MOTIVO_CONTA_NOVA_SEM_VENDAS,
    MOTIVO_CONTA_NOVISSIMA,
    MOTIVO_CONTA_SUMIU,
    MOTIVO_SEM_REGISTRO,
    MOTIVO_VENDAS_NAO_MEDIDAS,
    OK,
    SUSPEITO,
    avalia_vendedor,
    data_do_anuncio,
    precisa_das_vendas,
)

AGORA = datetime(2026, 9, 3, 12, 0, 0)


class _Seller:
    """Fake with the surface of `app.models.Seller` that the rule uses."""

    def __init__(self, dias=None, vendas=None, situacao="ok"):
        self.registrado_em = None if dias is None else AGORA - timedelta(days=dias)
        self.vendas = vendas
        self.situacao = situacao


def test_o_caso_que_motivou_a_regra_e_suspeito():
    # account created 12 minutes before posting, with no sales
    vendedor = _Seller(dias=0, vendas=0)
    vendedor.registrado_em = AGORA - timedelta(minutes=12)
    veredito, motivo = avalia_vendedor(vendedor, AGORA)
    assert veredito == SUSPEITO
    assert motivo == MOTIVO_CONTA_NOVISSIMA


@pytest.mark.parametrize(
    "dias, vendas, esperado",
    [
        (26, 0, SUSPEITO),  # a bundle listing from a new account
        (405, 5, OK),
        (1498, 7, OK),
        (2969, 45, OK),
        (4482, 106, OK),
    ],
)
def test_vendedores_reais_do_acervo(dias, vendas, esperado):
    assert avalia_vendedor(_Seller(dias=dias, vendas=vendas), AGORA)[0] == esperado


def test_conta_nova_que_ja_vendeu_nao_e_suspeita():
    # From 7 to 30 days the rule is "new account and no sales".
    assert avalia_vendedor(_Seller(dias=10, vendas=1), AGORA)[0] == OK
    veredito, motivo = avalia_vendedor(_Seller(dias=10, vendas=0), AGORA)
    assert (veredito, motivo) == (SUSPEITO, MOTIVO_CONTA_NOVA_SEM_VENDAS)


def test_conta_de_menos_de_7_dias_e_suspeita_mesmo_com_vendas():
    # Under 7 days sales prove nothing, since they are easy to fake.
    for vendas in (0, 3, None):
        veredito, motivo = avalia_vendedor(_Seller(dias=5, vendas=vendas), AGORA)
        assert (veredito, motivo) == (SUSPEITO, MOTIVO_CONTA_NOVISSIMA), vendas


def test_conta_antiga_sem_nenhuma_venda_nao_e_suspeita():
    # Old accounts with no sales are common; the rule targets new accounts.
    assert avalia_vendedor(_Seller(dias=1200, vendas=0), AGORA)[0] == OK


def test_fronteira_dos_7_dias():
    assert (
        avalia_vendedor(_Seller(dias=DIAS_DE_CONTA_NOVISSIMA - 1, vendas=2), AGORA)[0] == SUSPEITO
    )
    assert avalia_vendedor(_Seller(dias=DIAS_DE_CONTA_NOVISSIMA, vendas=2), AGORA)[0] == OK


def test_fronteira_dos_30_dias():
    # one day short of the cutoff is still new
    assert avalia_vendedor(_Seller(dias=DIAS_DE_CONTA_NOVA - 1, vendas=0), AGORA)[0] == SUSPEITO
    assert avalia_vendedor(_Seller(dias=DIAS_DE_CONTA_NOVA, vendas=0), AGORA)[0] == OK


def test_vendas_none_nunca_vira_suspeito():
    # `vendas is None` means not asked, not zero sales: `not vendas` would accuse
    # the seller that could not be measured.
    veredito, motivo = avalia_vendedor(_Seller(dias=10, vendas=None), AGORA)
    assert veredito == DESCONHECIDO
    assert motivo == MOTIVO_VENDAS_NAO_MEDIDAS


def test_sem_registro_e_desconhecido_nao_suspeito():
    veredito, motivo = avalia_vendedor(_Seller(dias=None, vendas=0), AGORA)
    assert veredito == DESCONHECIDO
    assert motivo == MOTIVO_SEM_REGISTRO


def test_vendedor_ausente_e_desconhecido():
    assert avalia_vendedor(None, AGORA)[0] == DESCONHECIDO


def test_conta_sumiu_tem_motivo_proprio():
    # 404: account removed or banned after posting, a different kind of signal.
    veredito, motivo = avalia_vendedor(_Seller(situacao="sumiu"), AGORA)
    assert veredito == DESCONHECIDO
    assert motivo == MOTIVO_CONTA_SUMIU


def test_situacao_de_erro_e_desconhecido():
    assert avalia_vendedor(_Seller(dias=3, vendas=0, situacao="erro"), AGORA)[0] == DESCONHECIDO


def test_precisa_das_vendas_so_entre_7_e_30_dias():
    # Outside this range age decides alone, so the sales request is skipped.
    assert precisa_das_vendas(AGORA - timedelta(days=10), AGORA) is True
    assert precisa_das_vendas(AGORA - timedelta(days=3), AGORA) is False
    assert precisa_das_vendas(AGORA - timedelta(days=1200), AGORA) is False
    assert precisa_das_vendas(None, AGORA) is False


def test_o_atalho_concorda_com_a_regra():
    # Both must share one threshold, or the shortcut skips a deciding request.
    for dias in range(0, 60):
        registrado = AGORA - timedelta(days=dias)
        if not precisa_das_vendas(registrado, AGORA):
            # the verdict cannot depend on what was not asked
            vereditos = {
                avalia_vendedor(_Seller(dias=dias, vendas=v), AGORA)[0] for v in (None, 0, 5)
            }
            assert len(vereditos) == 1, (dias, vereditos)
            assert vereditos != {DESCONHECIDO}, dias


def test_idade_e_medida_no_dia_do_anuncio_e_nao_hoje():
    # the verdict uses the listing date, not today
    vendedor = _Seller(dias=3, vendas=0)
    assert avalia_vendedor(vendedor, AGORA)[0] == SUSPEITO
    assert avalia_vendedor(vendedor, AGORA + timedelta(days=80))[0] == OK


class _Anuncio:
    def __init__(self, posted_at=None, first_seen_at=None):
        self.posted_at = posted_at
        self.first_seen_at = first_seen_at


def test_data_do_anuncio_prefere_a_publicacao():
    visto = AGORA + timedelta(hours=2)
    assert data_do_anuncio(_Anuncio(AGORA, visto)) == AGORA
    assert data_do_anuncio(_Anuncio(None, visto)) == visto
    assert data_do_anuncio(None) is None
