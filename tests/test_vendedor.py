"""A regra do vendedor suspeito. Modulo puro: sem banco, sem rede."""
from datetime import datetime, timedelta

import pytest

from app.ai.vendedor import (
    DIAS_DE_CONTA_NOVA,
    DIAS_DE_CONTA_NOVISSIMA,
    MOTIVO_CONTA_NOVA_SEM_VENDAS,
    MOTIVO_CONTA_NOVISSIMA,
    MOTIVO_CONTA_SUMIU,
    MOTIVO_SEM_REGISTRO,
    MOTIVO_VENDAS_NAO_MEDIDAS,
    OK,
    SUSPEITO,
    DESCONHECIDO,
    avalia_vendedor,
    data_do_anuncio,
    precisa_das_vendas,
)

AGORA = datetime(2026, 9, 3, 12, 0, 0)


class _Seller:
    """Duble com a mesma superficie que `app.models.Seller` expoe a regra."""

    def __init__(self, dias=None, vendas=None, situacao="ok"):
        self.registrado_em = None if dias is None else AGORA - timedelta(days=dias)
        self.vendas = vendas
        self.situacao = situacao


# --------------------------------------------------------- os casos reais


def test_o_caso_que_motivou_a_regra_e_suspeito():
    # Vendedor de `tests/fixtures/user_profile.json`: criou a conta 12 MINUTOS
    # antes de publicar o anuncio (registro 06/08/2026 15:15, anuncio 15:27),
    # com zero vendas.
    vendedor = _Seller(dias=0, vendas=0)
    vendedor.registrado_em = AGORA - timedelta(minutes=12)
    veredito, motivo = avalia_vendedor(vendedor, AGORA)
    assert veredito == SUSPEITO
    assert motivo == MOTIVO_CONTA_NOVISSIMA


@pytest.mark.parametrize("dias, vendas, esperado", [
    # Medidos ao vivo em 03/09/2026, nos vendedores do proprio acervo.
    (26, 0, SUSPEITO),    # nz0mxw7q23jo, o "Lote PS5 Sony Blanco"
    (405, 5, OK),         # xzo80kk20569
    (1498, 7, OK),        # xzo88qw4ew69
    (2969, 45, OK),       # kp6113q42g65
    (4482, 106, OK),      # 8x6q57y5n6y2
])
def test_vendedores_reais_do_acervo(dias, vendas, esperado):
    assert avalia_vendedor(_Seller(dias=dias, vendas=vendas), AGORA)[0] == esperado


# ------------------------------------------------- as duas condicoes sao E


def test_conta_nova_que_ja_vendeu_nao_e_suspeita():
    # Entre 7 e 30 dias a regra e "conta nova E sem vendas". Vendedor legitimo
    # estreante que ja concluiu venda tem historico, e historico e o que a
    # regra procura.
    assert avalia_vendedor(_Seller(dias=10, vendas=1), AGORA)[0] == OK
    veredito, motivo = avalia_vendedor(_Seller(dias=10, vendas=0), AGORA)
    assert (veredito, motivo) == (SUSPEITO, MOTIVO_CONTA_NOVA_SEM_VENDAS)


def test_conta_de_menos_de_7_dias_e_suspeita_mesmo_com_vendas():
    # Combinado em 22/11/2026: abaixo de 7 dias uma venda nao prova nada
    # (facil de forjar), e o golpe tipico cria a conta na vespera.
    for vendas in (0, 3, None):
        veredito, motivo = avalia_vendedor(_Seller(dias=5, vendas=vendas), AGORA)
        assert (veredito, motivo) == (SUSPEITO, MOTIVO_CONTA_NOVISSIMA), vendas


def test_conta_antiga_sem_nenhuma_venda_nao_e_suspeita():
    # Conta de 2022 com zero vendas existe e e comum (medido em 36ewxeeg186d:
    # registro 2022, 6 anuncios publicados, 0 vendas). Nao e o padrao de golpe
    # que motivou a regra, que e a conta RECEM-CRIADA.
    assert avalia_vendedor(_Seller(dias=1200, vendas=0), AGORA)[0] == OK


# ---------------------------------------------------------- as fronteiras


def test_fronteira_dos_7_dias():
    assert avalia_vendedor(
        _Seller(dias=DIAS_DE_CONTA_NOVISSIMA - 1, vendas=2), AGORA)[0] == SUSPEITO
    assert avalia_vendedor(
        _Seller(dias=DIAS_DE_CONTA_NOVISSIMA, vendas=2), AGORA)[0] == OK


def test_fronteira_dos_30_dias():
    # Um dia antes do corte ainda e conta nova; no corte, ja nao e.
    assert avalia_vendedor(
        _Seller(dias=DIAS_DE_CONTA_NOVA - 1, vendas=0), AGORA)[0] == SUSPEITO
    assert avalia_vendedor(
        _Seller(dias=DIAS_DE_CONTA_NOVA, vendas=0), AGORA)[0] == OK


# ----------------------------------- o que NAO se sabe nunca vira acusacao


def test_vendas_none_nunca_vira_suspeito():
    # ESTE e o teste que morde. `vendas is None` significa "nao perguntei" (o
    # atalho pulou o /stats, ou a requisicao falhou) e NAO "vendeu zero". Um
    # `not vendedor.vendas` no lugar de `vendedor.vendas == 0` faz a regra
    # acusar de golpe justamente o vendedor que ela nao conseguiu medir.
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
    # 404 no /users/{id}: conta apagada ou banida DEPOIS de anunciar. E sinal,
    # mas de outra natureza — nao ha idade nem vendas para medir.
    veredito, motivo = avalia_vendedor(_Seller(situacao="sumiu"), AGORA)
    assert veredito == DESCONHECIDO
    assert motivo == MOTIVO_CONTA_SUMIU


def test_situacao_de_erro_e_desconhecido():
    assert avalia_vendedor(_Seller(dias=3, vendas=0, situacao="erro"),
                           AGORA)[0] == DESCONHECIDO


# ------------------------------------------- o atalho que poupa requisicao


def test_precisa_das_vendas_so_entre_7_e_30_dias():
    # Fora dessa faixa a idade decide sozinha: com 30 dias ou mais nunca e
    # suspeito (~85% dos vendedores), com menos de 7 sempre e. Perguntar as
    # vendas ali gastaria orcamento anti-ban sem mudar veredito nenhum.
    assert precisa_das_vendas(AGORA - timedelta(days=10), AGORA) is True
    assert precisa_das_vendas(AGORA - timedelta(days=3), AGORA) is False
    assert precisa_das_vendas(AGORA - timedelta(days=1200), AGORA) is False
    assert precisa_das_vendas(None, AGORA) is False


def test_o_atalho_concorda_com_a_regra():
    # Trava a fonte unica do limiar: se alguem mudar os 30 dias so num dos
    # dois, o atalho passa a pular justamente a consulta que decidiria.
    for dias in range(0, 60):
        registrado = AGORA - timedelta(days=dias)
        if not precisa_das_vendas(registrado, AGORA):
            # Pulou o /stats: o veredito nao pode depender do que nao se
            # perguntou.
            vereditos = {avalia_vendedor(_Seller(dias=dias, vendas=v), AGORA)[0]
                         for v in (None, 0, 5)}
            assert len(vereditos) == 1, (dias, vereditos)
            assert vereditos != {DESCONHECIDO}, dias


# ------------------------------------------------- o dia em que se mede


def test_idade_e_medida_no_dia_do_anuncio_e_nao_hoje():
    # O golpista de um anuncio de setembro nao vira "estabelecido" em
    # novembro: o veredito sobre um anuncio usa a data dele.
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
