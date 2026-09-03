"""Coleta e cache do perfil do vendedor: melhor esforco, com balde proprio."""
from datetime import datetime, timedelta

import pytest

from app.limites import CHAVE_VENDEDORES_DIA, resta_vendedores
from app.models import Listing, Seller
from app.settings_store import set_setting
from app.vendedores import VALIDADE_DIAS, atualiza_vendedores
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopNotFound

AGORA = datetime(2026, 9, 3, 12, 0, 0)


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
        return resultado or {"vendas": None, "avaliacoes": None,
                             "denuncias": None, "nota": None, "raw": {}}


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def perfil(user_id, dias_de_conta, **kw):
    base = dict(id=user_id, registrado_em_ms=_ms(AGORA - timedelta(days=dias_de_conta)),
                tipo="normal", featured=False, raw={"id": user_id})
    base.update(kw)
    return base


def stats(vendas, avaliacoes=0, denuncias=0, nota=0.0):
    return dict(vendas=vendas, avaliacoes=avaliacoes, denuncias=denuncias,
                nota=nota, raw={"counters": []})


def _anuncio(s, listing_id, seller_id):
    s.add(Listing(id=listing_id, title="PS5", price=300.0, seller_id=seller_id))
    s.commit()


def test_grava_o_vendedor_com_os_campos_derivados(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 3)},
                            stats={"v1": stats(vendas=0, avaliacoes=0)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    with sf() as s:
        vendedor = s.get(Seller, "v1")
        assert vendedor.situacao == "ok"
        assert vendedor.vendas == 0
        assert vendedor.tipo == "normal"
        assert vendedor.registrado_em.date() == (AGORA - timedelta(days=3)).date()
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
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 3)},
                            stats={"v1": stats(vendas=2)})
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
    atualiza_vendedores(sf, cliente, ["a1", "a2"],
                        agora=AGORA + timedelta(days=VALIDADE_DIAS - 1))
    # Uma consulta para dois anuncios, e nenhuma na segunda volta: e esse
    # aproveitamento que torna a coleta pagavel (medido: 4.717 anuncios com
    # detalhe para 3.274 vendedores distintos).
    assert cliente.chamadas_perfil == ["v1"]


def test_cache_reconsulta_depois_da_validade(sf):
    with sf() as s:
        _anuncio(s, "a1", "v1")
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 1200)})
    atualiza_vendedores(sf, cliente, ["a1"], agora=AGORA)
    atualiza_vendedores(sf, cliente, ["a1"],
                        agora=AGORA + timedelta(days=VALIDADE_DIAS + 1))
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
    cliente = _ClienteFalso(perfis={"v1": perfil("v1", 3)})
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
