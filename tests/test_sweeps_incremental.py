import pytest

from app.models import Analysis, Listing, Search
from app.sweeps import run_baseline, run_incremental
from app.wallapop.client import WallapopBlocked
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, detail, item


def _setup(sf, cfg, baseline_items):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[baseline_items]), search_id, cfg)
    return search_id


def test_novos_sao_detectados_analisados_e_enfileirados(sf, cfg):
    known = [item(f"k{i}") for i in range(6)]
    search_id = _setup(sf, cfg, known)
    client = FakeWallapopClient(
        pages=[[item("novo1", price=199.0)] + known],
        details={"novo1": detail("novo1")})
    new_ids = run_incremental(sf, client, search_id, cfg)
    assert new_ids == ["novo1"]
    with sf() as s:
        lst = s.get(Listing, "novo1")
        assert lst.detail_fetched is True
        assert lst.model_key == "apple iphone 13 pro|128gb"
        pend = s.query(Analysis).filter_by(status="pending").all()
        assert [(a.listing_id, a.trigger) for a in pend] == [("novo1", "new")]
        assert s.get(Search, search_id).last_incremental_at is not None


def test_para_apos_5_conhecidos_e_nao_le_pagina_seguinte(sf, cfg):
    known = [item(f"k{i}") for i in range(8)]
    search_id = _setup(sf, cfg, known)
    client = FakeWallapopClient(pages=[known[:6], [item("nunca_visto")]])
    new_ids = run_incremental(sf, client, search_id, cfg)
    assert new_ids == []
    assert len(client.search_calls) == 1


def test_bumped_conhecido_nao_conta_para_o_streak(sf, cfg):
    known = [item(f"k{i}") for i in range(6)]
    search_id = _setup(sf, cfg, known)
    bumped_known = [item(f"k{i}", bumped=True) for i in range(4)]
    page = bumped_known + [item("novo2"), *known[:5]]
    client = FakeWallapopClient(pages=[page], details={"novo2": detail("novo2")})
    assert run_incremental(sf, client, search_id, cfg) == ["novo2"]


def test_orcamento_de_detalhes_respeitado(sf, cfg):
    small = type(cfg)(**{**cfg.__dict__, "detail_budget_per_cycle": 1})
    search_id = _setup(sf, small, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("n1"), item("n2"), item("k0")]],
        details={"n1": detail("n1"), "n2": detail("n2")})
    new_ids = run_incremental(sf, client, search_id, small)
    assert set(new_ids) == {"n1", "n2"}
    assert len(client.detail_calls) == 1
    with sf() as s:  # os dois entram na fila de IA mesmo sem detalhe
        assert s.query(Analysis).filter_by(status="pending").count() == 2


def test_bloqueio_propaga(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(pages=[[item("k0")]])
    client.raise_blocked = True
    with pytest.raises(WallapopBlocked):
        run_incremental(sf, client, search_id, cfg)


def test_orcamento_conta_tentativas_mesmo_com_falha(sf, cfg):
    small = type(cfg)(**{**cfg.__dict__, "detail_budget_per_cycle": 2})
    search_id = _setup(sf, small, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("n1"), item("n2"), item("n3"), item("k0")]], details={})
    new_ids = run_incremental(sf, client, search_id, small)
    assert set(new_ids) == {"n1", "n2", "n3"}
    assert len(client.detail_calls) == 2


def test_detalhe_e_buscado_fora_da_transacao(sf, cfg):
    from app.settings_store import get_setting, set_setting

    class _ProbeClient(FakeWallapopClient):
        """item_detail abre e comita sua propria escrita (linha nova a cada
        chamada, para nao virar update sem efeito) na mesma session factory
        da pagina. Sob a transacao antiga, a partir do segundo item novo a
        pagina ja tem escrita pendente autoflushada e este commit trava no
        lock ate estourar o busy_timeout; com o detalhe buscado fora da
        transacao da pagina, precisa passar limpo e rapido."""

        def __init__(self, sf, **kw):
            super().__init__(**kw)
            self._sf = sf

        def item_detail(self, item_id):
            self.detail_calls.append(item_id)
            with self._sf() as s2:
                set_setting(s2, f"probe_{item_id}", "ok")
                s2.commit()
            return self.details[item_id]

    known = [item(f"k{i}") for i in range(6)]
    search_id = _setup(sf, cfg, known)
    novos = [item("novo1", price=199.0), item("novo2", price=201.0)]
    client = _ProbeClient(sf, pages=[novos + known],
                         details={"novo1": detail("novo1"), "novo2": detail("novo2")})
    new_ids = run_incremental(sf, client, search_id, cfg)
    assert new_ids == ["novo1", "novo2"]
    with sf() as s:
        assert s.get(Listing, "novo1").detail_fetched is True
        assert s.get(Listing, "novo2").detail_fetched is True
    with sf() as s:
        assert get_setting(s, "probe_novo1") == "ok"
        assert get_setting(s, "probe_novo2") == "ok"


def test_atualizacao_corrige_envio_do_anuncio_conhecido(sf, cfg):
    # O vendedor pode ligar ou desligar o envio depois de publicado, e o valor
    # antigo pode ter vindo da leitura errada do campo: o ramo de update do
    # upsert reavalia shipping a cada varredura.
    search_id = _setup(sf, cfg, [item("k0", shipping=False)])
    with sf() as s:
        assert s.get(Listing, "k0").shipping is False
    client = FakeWallapopClient(pages=[[item("k0", shipping=True)]])
    assert run_incremental(sf, client, search_id, cfg) == []
    with sf() as s:
        assert s.get(Listing, "k0").shipping is True
    # ja desconhecido nao apaga o que se sabe: sem o dict shipping no payload
    # a busca nao esta afirmando que o envio sumiu, so nao informou.
    client2 = FakeWallapopClient(pages=[[item("k0", shipping=None)]])
    run_incremental(sf, client2, search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "k0").shipping is True


def test_anuncio_novo_sem_envio_no_payload_nasce_desconhecido(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(pages=[[item("novoD", shipping=None), item("k0")]])
    assert run_incremental(sf, client, search_id, cfg) == ["novoD"]
    with sf() as s:
        assert s.get(Listing, "novoD").shipping is None


def test_detalhe_preenche_envio_que_a_busca_desconhecia(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("novoE", shipping=None), item("k0")]],
        details={"novoE": detail("novoE", shipping=True)})
    assert run_incremental(sf, client, search_id, cfg) == ["novoE"]
    with sf() as s:
        assert s.get(Listing, "novoE").shipping is True


def test_detalhe_sem_envio_nao_apaga_o_da_busca(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("novoF", shipping=True), item("k0")]],
        details={"novoF": detail("novoF", shipping=None)})
    assert run_incremental(sf, client, search_id, cfg) == ["novoF"]
    with sf() as s:
        assert s.get(Listing, "novoF").shipping is True


def test_reexecutar_nao_duplica_analise(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    page = [item("novo9"), item("k0")]
    client = FakeWallapopClient(pages=[page], details={"novo9": detail("novo9")})
    assert run_incremental(sf, client, search_id, cfg) == ["novo9"]
    client2 = FakeWallapopClient(pages=[page], details={"novo9": detail("novo9")})
    assert run_incremental(sf, client2, search_id, cfg) == []
    with sf() as s:
        assert s.query(Analysis).filter_by(listing_id="novo9").count() == 1
