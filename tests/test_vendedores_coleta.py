"""Coleta e cache do perfil do vendedor: melhor esforco, com balde proprio."""

from datetime import UTC, datetime, timedelta

import pytest

from app import limites, vendedores
from app.limites import CHAVE_VENDEDORES_DIA, resta_vendedores
from app.models import Listing, Seller
from app.settings_store import set_setting
from app.vendedores import VALIDADE_DIAS, atualiza_vendedores
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopNotFound

AGORA = datetime(2026, 9, 3, 12, 0, 0)


def test_padrao_de_vendedores_sobe_para_1200(sf):
    with sf() as s:
        assert limites.teto_configurado(s, CHAVE_VENDEDORES_DIA) == 1200


def test_historico_preserva_400_para_alertas(sf):
    with sf() as s:
        limites.registrar_consumo(s, vendedores=798, agora=AGORA)
        s.commit()
        assert resta_vendedores(s, AGORA) == 402
        assert limites.resta_vendedores_historico(s, AGORA) == 2


class _ClienteFalso:
    """Mesma superficie que o WallapopClient expoe a coleta de vendedor."""

    def __init__(self, perfis=None, stats=None):
        self.perfis = perfis or {}
        self.stats = stats or {}
        self.chamadas_perfil = []
        self.chamadas_stats = []

    def user_profile(self, user_id):
        self.chamadas_perfil.append(user_id)
        resultado = self.perfis.get(user_id)
        if isinstance(resultado, Exception):
            raise resultado
        if resultado is None:
            raise WallapopNotFound("404")
        return resultado

    def user_stats(self, user_id):
        self.chamadas_stats.append(user_id)
        resultado = self.stats.get(user_id)
        if isinstance(resultado, Exception):
            raise resultado
        return resultado or {
            "vendas": None,
            "avaliacoes": None,
            "denuncias": None,
            "nota": None,
            "raw": {},
        }


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=UTC).timestamp() * 1000)


def perfil(user_id, dias_de_conta, **kw):
    base = dict(
        id=user_id,
        registrado_em_ms=_ms(AGORA - timedelta(days=dias_de_conta)),
        tipo="normal",
        featured=False,
        raw={"id": user_id},
    )
    base.update(kw)
    return base


def stats(vendas, avaliacoes=0, denuncias=0, nota=0.0):
    return dict(
        vendas=vendas, avaliacoes=avaliacoes, denuncias=denuncias, nota=nota, raw={"counters": []}
    )


def _anuncio(s, listing_id, seller_id):
    s.add(Listing(id=listing_id, title="PS5", price=300.0, seller_id=seller_id))
    s.commit()


def test_grava_o_vendedor_com_os_campos_derivados(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(
        perfis={"v1": perfil("v1", 10)}, stats={"v1": stats(vendas=0, avaliacoes=0)}
    )
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    with sf() as s:
        vendedor = s.get(Seller, "v1")
        assert vendedor.situacao == "ok"
        assert vendedor.vendas == 0
        assert vendedor.tipo == "normal"
        assert vendedor.registrado_em.date() == (AGORA - timedelta(days=10)).date()
        assert vendedor.perfil_raw and vendedor.stats_raw


def test_o_atalho_nao_consulta_stats_de_conta_estabelecida(sf):
    # ~85% dos vendedores caem aqui. Cada /stats poupado e uma requisicao a
    # menos no orcamento anti-ban, sem mudar veredito nenhum.
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    assert cliente.chamadas_perfil == ["v1"]
    assert cliente.chamadas_stats == []
    with sf() as s:
        # `vendas` fica NULL, e NULL e "nao perguntei": a regra tem de
        # devolver `ok` por idade, nunca `suspeito` por vendas ausentes.
        assert s.get(Seller, "v1").vendas is None


def test_conta_nova_consulta_stats(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 10)}, stats={"v1": stats(vendas=2)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    assert cliente.chamadas_stats == ["v1"]
    with sf() as s:
        assert s.get(Seller, "v1").vendas == 2


def test_cache_nao_reconsulta_dentro_da_validade(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
        _anuncio(s, "a2", "v1")  # mesmo vendedor, outro anuncio
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    atualiza_vendedores(sf, cliente, ["a1", "a2"], agora=AGORA)
    atualiza_vendedores(sf, cliente, ["a1", "a2"], agora=AGORA + timedelta(days=VALIDADE_DIAS - 1))
    # Uma consulta para dois anuncios, e nenhuma na segunda volta: e esse
    # aproveitamento que torna a coleta pagavel (medido: 4.717 anuncios com
    # detalhe para 3.274 vendedores distintos).
    assert cliente.chamadas_perfil == ["v1"]


def test_cache_reconsulta_depois_da_validade(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA + timedelta(days=VALIDADE_DIAS + 1))
    assert cliente.chamadas_perfil == ["v1", "v1"]


def test_404_grava_conta_sumiu(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={})  # ausente => WallapopNotFound
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    with sf() as s:
        assert s.get(Seller, "v1").situacao == "sumiu"


def test_falha_passageira_nao_grava_nada(sf):
    # ESTE morde. Gravar "erro" carimbaria `visto_em` e cegaria o bot sobre
    # este vendedor por uma semana inteira por causa de um timeout de rede.
    # Sem linha, a proxima passagem do anuncio pelo detalhe tenta de novo.
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": WallapopError("timeout")})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    with sf() as s:
        assert s.get(Seller, "v1") is None


def test_bloqueio_sobe_para_o_worker(sf):
    # WallapopBlocked NAO pode ser engolido: e ele que aciona o freio anti-ban
    # em `limites.registrar_bloqueio`. Engolido aqui, o bot seguiria batendo no
    # mesmo ritmo depois de um 403.
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": WallapopBlocked("HTTP 403")})
    with pytest.raises(WallapopBlocked):
        atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)


def test_balde_esgotado_nao_consulta(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
        set_setting(s, CHAVE_VENDEDORES_DIA, "0")
        s.commit()
        assert resta_vendedores(s, AGORA) == 0
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 10)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    assert cliente.chamadas_perfil == []


def test_anuncio_sem_seller_id_e_ignorado(sf):
    with sf() as s:
        _anuncio(s, "a1", None)
    cliente = _ClienteFalso()
    assert atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA) == 0
    assert cliente.chamadas_perfil == []


def test_sem_data_de_registro_grava_null_nunca_epoch(sf):
    # `register_date` ausente vira NULL. Zero viraria 1970, ou seja, a conta
    # mais velha do mundo: o veredito oposto ao seguro.
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 3, registrado_em_ms=None)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    with sf() as s:
        assert s.get(Seller, "v1").registrado_em is None


@pytest.mark.parametrize("seller_id", [None, ""])
def test_consulta_sem_id_devolve_missing_id(sf, seller_id):
    cliente = _ClienteFalso()
    resultado = vendedores.consulta_vendedor(
        sf, cliente, seller_id, prioridade="alerta", agora=AGORA
    )
    assert resultado.estado == "missing_id"
    assert resultado.seller_id == seller_id
    assert cliente.chamadas_perfil == []


def test_consulta_distingue_limite_de_falha_temporaria(sf):
    for erro, estado in [
        (vendedores.SellerQuotaExhausted(), "quota_exhausted"),
        (WallapopError("timeout"), "temporary_failure"),
    ]:
        cliente = _ClienteFalso(perfis={"v1": erro})
        resultado = vendedores.consulta_vendedor(
            sf, cliente, "v1", prioridade="alerta", agora=AGORA
        )
        assert resultado == vendedores.ResultadoVendedor(estado, "v1")
        with sf() as s:
            assert s.get(Seller, "v1") is None


def test_consulta_404_fica_em_cache_mesmo_sem_cota(sf):
    cliente = _ClienteFalso()
    resultado = vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="alerta", agora=AGORA)
    assert resultado.estado == "not_found"
    with sf() as s:
        set_setting(s, CHAVE_VENDEDORES_DIA, "0")
        s.commit()
    assert (
        vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="historico", agora=AGORA).estado
        == "not_found"
    )
    assert cliente.chamadas_perfil == ["v1"]


@pytest.mark.parametrize(
    "gasto,prioridade,estado,chamadas",
    [
        (798, "historico", "ready", ["v1"]),
        (799, "historico", "quota_exhausted", []),
        (800, "historico", "quota_exhausted", []),
        (1199, "alerta", "ready", ["v1"]),
        (1200, "alerta", "quota_exhausted", []),
    ],
)
def test_consulta_reserva_historico_e_libera_resto_para_alertas(
    sf, gasto, prioridade, estado, chamadas
):
    with sf() as s:
        limites.registrar_consumo(s, vendedores=gasto, agora=AGORA)
        s.commit()
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    resultado = vendedores.consulta_vendedor(sf, cliente, "v1", prioridade=prioridade, agora=AGORA)
    assert resultado.estado == estado
    assert cliente.chamadas_perfil == chamadas


def test_consulta_cache_completo_dura_sete_dias_e_independe_de_cota(sf):
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    assert (
        vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="alerta", agora=AGORA).estado
        == "ready"
    )
    with sf() as s:
        set_setting(s, CHAVE_VENDEDORES_DIA, "0")
        s.commit()
    assert (
        vendedores.consulta_vendedor(
            sf, cliente, "v1", prioridade="historico", agora=AGORA + timedelta(days=7)
        ).estado
        == "ready"
    )
    assert (
        vendedores.consulta_vendedor(
            sf, cliente, "v1", prioridade="alerta", agora=AGORA + timedelta(days=7, seconds=1)
        ).estado
        == "quota_exhausted"
    )
    assert cliente.chamadas_perfil == ["v1"]


@pytest.mark.parametrize("falha", ["timeout", "quota", "ausente"])
def test_consulta_repete_so_stats_apos_perfil_parcial(sf, falha):
    erro = (
        vendedores.SellerQuotaExhausted()
        if falha == "quota"
        else WallapopError("timeout")
        if falha == "timeout"
        else stats(None)
    )
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 10)}, stats={"v1": erro})
    resultado = vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="alerta", agora=AGORA)
    assert resultado.estado == ("quota_exhausted" if falha == "quota" else "temporary_failure")
    with sf() as s:
        vendedor = s.get(Seller, "v1")
        assert vendedor.registrado_em == AGORA - timedelta(days=10)
        assert vendedor.vendas is None
    cliente.stats["v1"] = stats(2)
    assert (
        vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="alerta", agora=AGORA).estado
        == "ready"
    )
    assert cliente.chamadas_perfil == ["v1"]
    assert cliente.chamadas_stats == ["v1", "v1"]
    with sf() as s:
        assert s.get(Seller, "v1").vendas == 2


@pytest.mark.parametrize("endpoint", ["perfil", "stats"])
def test_consulta_bloqueio_continua_subindo(sf, endpoint):
    erro = WallapopBlocked("403")
    cliente = _ClienteFalso(
        perfis={"v1": erro if endpoint == "perfil" else perfil("v1", 10)}, stats={"v1": erro}
    )
    with pytest.raises(WallapopBlocked):
        vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="alerta", agora=AGORA)


@pytest.mark.parametrize("endpoint", ["user_profile", "user_stats"])
def test_cliente_contado_debita_antes_da_rede_e_distingue_cota(sf, monkeypatch, endpoint):
    from app.worker import _ClienteContado

    monkeypatch.setattr(limites, "now_madrid", lambda: AGORA)
    with sf() as s:
        limites.registrar_consumo(s, vendedores=1199, agora=AGORA)
        s.commit()

    class Rede:
        def __getattr__(self, nome):
            def chamada(seller_id):
                assert nome == endpoint
                assert seller_id == "v1"
                with sf() as s:
                    assert resta_vendedores(s, AGORA) == 0
                raise WallapopError("timeout depois do debito")

            return chamada

    cliente = _ClienteContado(Rede(), sf)
    with pytest.raises(WallapopError, match="timeout depois"):
        getattr(cliente, endpoint)("v1")
    with pytest.raises(vendedores.SellerQuotaExhausted):
        getattr(cliente, endpoint)("v1")
    assert cliente.vendedores == 1


def test_consulta_reserva_usa_o_dia_de_madrid_apos_meia_noite(sf, monkeypatch):
    # O cache usa UTC; o debito diario do cliente contado usa Madrid.
    monkeypatch.setattr(vendedores, "utcnow", lambda: datetime(2026, 9, 3, 22, 30))
    monkeypatch.setattr(limites, "now_madrid", lambda: datetime(2026, 9, 4, 0, 30))
    with sf() as s:
        limites.registrar_consumo(s, vendedores=799)
        s.commit()
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    assert (
        vendedores.consulta_vendedor(sf, cliente, "v1", prioridade="historico").estado
        == "quota_exhausted"
    )
    assert cliente.chamadas_perfil == []
