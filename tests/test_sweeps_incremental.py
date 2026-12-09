from datetime import datetime, timedelta

import pytest

from app.ai.analyze import process_pending
from app.ai.providers import AllProvidersExhausted
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, Search
from app.sweeps import (
    run_baseline,
    run_full_sweep,
    run_incremental,
    upsert_listing,
)
from app.wallapop.client import WallapopBlocked
from tests.factories import make_comparaveis, make_listing, make_search
from tests.fakes import (
    FakePool,
    FakeWallapopClient,
    detail,
    extraido,
    item,
    nota_fixa,
)


def _setup(sf, cfg, baseline_items):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[baseline_items]), search_id, cfg)
    return search_id


@pytest.mark.parametrize("sweep", [run_baseline, run_incremental, run_full_sweep])
def test_varreduras_nao_gastam_cota_de_vendedor(sf, cfg, sweep):
    with sf() as s:
        search_id = make_search(s, notify_backlog=True).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("novo")]],
                               details={"novo": detail("novo")})
    sweep(sf, client, search_id, cfg)
    assert client.seller_calls == client.seller_stats_calls == []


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
    perfil = {
        "registrado_em_ms": 1_500_000_000_000,
        "tipo": "normal",
        "raw": {},
    }
    client = FakeWallapopClient(
        pages=[[item("n1", user_id="v1"), item("n2", user_id="v2"),
                item("k0")]],
        details={"n1": detail("n1"), "n2": detail("n2")},
        sellers={"v1": {**perfil, "id": "v1"},
                 "v2": {**perfil, "id": "v2"}})
    new_ids = run_incremental(sf, client, search_id, small)
    assert set(new_ids) == {"n1", "n2"}
    assert len(client.detail_calls) == 1
    # So os alertas aprovados consultam vendedor pela fila persistida.
    assert client.seller_calls == []
    with sf() as s:  # os dois entram na fila de IA mesmo sem detalhe
        assert s.query(Analysis).filter_by(status="pending").count() == 2


def test_vinculo_novo_espera_fila_antes_de_montar_alerta_com_vendedor(sf, cfg):
    with sf() as s:
        primeira = make_search(s)
        listing = make_listing(
            s, primeira, id="compartilhado", seller_id="v1")
        s.add(Analysis(
            listing_id=listing.id, trigger="new", status="done", score=90))
        # trava desligada: o teste e da linha do vendedor no alerta, nao da
        # trava (que nasce ligada e calaria a conta nova sem vendas)
        segunda_id = make_search(s, bloquear_vendedor_suspeito=False).id
        s.commit()

    # 10 dias: na faixa em que as vendas sao consultadas (7 a 30)
    registrado = int((utcnow() - timedelta(days=10)).timestamp() * 1000)
    client = FakeWallapopClient(
        pages=[[item("compartilhado", user_id="v1")]],
        sellers={"v1": {"id": "v1", "registrado_em_ms": registrado,
                         "tipo": "normal", "raw": {}}},
        seller_stats={"v1": {"vendas": 0, "avaliacoes": 0,
                             "denuncias": 0, "nota": 0.0, "raw": {}}})

    run_incremental(sf, client, segunda_id, cfg)

    with sf() as s:
        assert s.query(Notification).one().status == "waiting_seller"
    assert client.seller_calls == []
    from app.fila_vendedores import processar_fila_vendedores
    processar_fila_vendedores(sf, client)

    with sf() as s:
        alerta = s.query(Notification).filter_by(
            listing_id="compartilhado", search_id=segunda_id).one()
        assert "conta criada ha" in alerta.text
        assert "nenhuma venda" in alerta.text



def test_trava_ligada_cala_vinculo_novo_de_conta_suspeita(sf, cfg):
    """O caminho de producao desde 24/11/2026: a trava nasce ligada, o
    vendedor e consultado na fila e a conta de 3 dias cala o alerta (sem nem
    gastar a consulta de vendas, que abaixo de 7 dias nao muda nada)."""
    with sf() as s:
        primeira = make_search(s)
        listing = make_listing(
            s, primeira, id="compartilhado", seller_id="v1")
        s.add(Analysis(
            listing_id=listing.id, trigger="new", status="done", score=90))
        segunda = make_search(s)
        assert segunda.bloquear_vendedor_suspeito is True
        segunda_id = segunda.id
        s.commit()

    registrado = int((utcnow() - timedelta(days=3)).timestamp() * 1000)
    client = FakeWallapopClient(
        pages=[[item("compartilhado", user_id="v1")]],
        sellers={"v1": {"id": "v1", "registrado_em_ms": registrado,
                         "tipo": "normal", "raw": {}}})

    run_incremental(sf, client, segunda_id, cfg)
    from app.fila_vendedores import processar_fila_vendedores
    processar_fila_vendedores(sf, client)

    assert client.seller_calls == ["v1"]
    assert client.seller_stats_calls == []
    with sf() as s:
        alerta = s.query(Notification).filter_by(
            listing_id="compartilhado", search_id=segunda_id).one()
        assert alerta.status == "filtered"

def test_bloqueio_do_vendedor_nao_cala_alerta_de_vinculo_novo(sf, cfg):
    class _BloqueiaVendedor(FakeWallapopClient):
        def user_profile(self, user_id):
            self.seller_calls.append(user_id)
            raise WallapopBlocked("HTTP 429")

    with sf() as s:
        primeira = make_search(s)
        listing = make_listing(
            s, primeira, id="compartilhado", seller_id="v1")
        s.add(Analysis(
            listing_id=listing.id, trigger="new", status="done", score=90))
        segunda_id = make_search(s).id
        s.commit()

    client = _BloqueiaVendedor(
        pages=[[item("compartilhado", user_id="v1")]])
    run_incremental(sf, client, segunda_id, cfg)
    assert client.seller_calls == []
    from app.fila_vendedores import processar_fila_vendedores
    with pytest.raises(WallapopBlocked):
        processar_fila_vendedores(sf, client)

    with sf() as s:
        alerta = s.query(Notification).filter_by(
            listing_id="compartilhado", search_id=segunda_id).one()
        assert alerta.status == "waiting_seller"


def test_bloqueio_do_vendedor_nao_descarta_detalhe_ja_baixado(sf, cfg):
    class _BloqueiaVendedor(FakeWallapopClient):
        def user_profile(self, user_id):
            raise WallapopBlocked("HTTP 429")

    search_id = _setup(sf, cfg, [item("conhecido")])
    client = _BloqueiaVendedor(
        pages=[[item("novo", user_id="v1")]],
        details={"novo": detail("novo")})

    run_incremental(sf, client, search_id, cfg)
    assert client.seller_calls == []

    with sf() as s:
        assert s.get(Listing, "novo").detail_fetched is True


def test_detalhe_vale_assim_que_chega(sf, cfg):
    """Um detalhe por transacao: a IA (outro laco) ve o do n1 enquanto o do
    n2 ainda esta a caminho, em vez de esperar o lote da pagina inteira."""
    visto = {}

    class _Espia(FakeWallapopClient):
        def item_detail(self, item_id):
            if item_id == "n2":
                with sf() as s2:
                    visto["n1"] = s2.get(Listing, "n1").detail_fetched
            return super().item_detail(item_id)

    search_id = _setup(sf, cfg, [item("k0")])
    client = _Espia(pages=[[item("n1"), item("n2"), item("k0")]],
                    details={"n1": detail("n1"), "n2": detail("n2")})
    run_incremental(sf, client, search_id, cfg)
    assert visto["n1"] is True


def test_bloqueio_no_detalhe_nao_perde_vinculo_nem_detalhe_baixado(sf, cfg):
    class _BloqueiaNoSegundo(FakeWallapopClient):
        def item_detail(self, item_id):
            self.detail_calls.append(item_id)
            if len(self.detail_calls) == 2:
                raise WallapopBlocked("HTTP 403")
            return self.details[item_id]

    with sf() as s:
        primeira = make_search(s)
        listing = make_listing(
            s, primeira, id="compartilhado", seller_id="v1")
        s.add(Analysis(
            listing_id=listing.id, trigger="new", status="done", score=90))
        segunda_id = make_search(s).id
        s.commit()

    client = _BloqueiaNoSegundo(
        pages=[[item("n1"), item("n2"),
                item("compartilhado", user_id="v1")]],
        details={"n1": detail("n1"), "n2": detail("n2")})
    with pytest.raises(WallapopBlocked):
        run_incremental(sf, client, segunda_id, cfg)
    with sf() as s:
        assert s.query(Notification).filter_by(
            listing_id="compartilhado", search_id=segunda_id).count() == 1
        assert s.get(Listing, "n1").detail_fetched is True


def test_varreduras_seguidas_nao_consultam_vendedor_fora_da_fila(sf, cfg):
    from app.models import Seller
    from app.wallapop.client import WallapopError

    class _FalhaTemporaria(FakeWallapopClient):
        def user_profile(self, user_id):
            self.seller_calls.append(user_id)
            raise WallapopError("timeout")

    search_id = _setup(sf, cfg, [item("conhecido")])
    primeira = _FalhaTemporaria(
        pages=[[item("novo", user_id="v1"), item("conhecido")]],
        details={"novo": detail("novo")})
    run_incremental(sf, primeira, search_id, cfg)
    with sf() as s:
        assert s.get(Seller, "v1") is None

    perfil = {"id": "v1", "registrado_em_ms": 1_500_000_000_000,
              "tipo": "normal", "raw": {}}
    segunda = FakeWallapopClient(
        pages=[[item("novo", user_id="v1"), item("conhecido")]],
        sellers={"v1": perfil})
    run_incremental(sf, segunda, search_id, cfg)

    assert primeira.seller_calls == segunda.seller_calls == []
    with sf() as s:
        assert s.get(Seller, "v1") is None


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
        assert s.query(Analysis).filter_by(listing_id="novoD").count() == 0


def test_so_enfileira_quando_envio_muda_para_true_e_nao_duplica(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    sem_envio = [item("alvo", shipping=False), item("k0")]

    run_incremental(sf, FakeWallapopClient(pages=[sem_envio]), search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "alvo").shipping is False
        assert s.query(Analysis).filter_by(listing_id="alvo").count() == 0

    com_envio = [item("alvo", shipping=True), item("k0")]
    run_incremental(sf, FakeWallapopClient(pages=[com_envio]), search_id, cfg)
    run_incremental(sf, FakeWallapopClient(pages=[com_envio]), search_id, cfg)

    with sf() as s:
        analises = s.query(Analysis).filter_by(listing_id="alvo").all()
        assert [(a.trigger, a.status) for a in analises] == [("new", "pending")]


def test_incremental_le_o_topo_em_toda_volta(sf, cfg):
    """Com uma pagina por volta o topo (o alerta) nunca cede a continuacao;
    a continuacao so anda nas voltas com folga (max_pages=2)."""
    conhecidos = [item(f"k{i}") for i in range(5)]
    search_id = _setup(sf, cfg, conhecidos)
    paginas = [[item("novo-topo")], [item("antigo-1")], [item("antigo-2")]]

    def volta(max_pages):
        c = FakeWallapopClient(pages=paginas)
        run_incremental(sf, c, search_id,
                        type(cfg)(**{**cfg.__dict__, "max_pages": max_pages}))
        return [x["next_page"] for x in c.search_calls]

    assert volta(1) == [None]
    assert volta(1) == [None]       # hoje a 2a volta lia "1": topo adiado
    assert volta(2) == [None, "1"]
    assert volta(2) == [None, "2"]
    with sf() as s:
        assert s.get(Search, search_id).incremental_sweep_cursor is None
        assert {row.id for row in s.query(Listing).all()} >= {
            "novo-topo", "antigo-1", "antigo-2"}


def test_rajada_com_horizonte_pendente_empilha_o_do_topo(sf, cfg):
    import json
    conhecidos = [item(f"k{i}") for i in range(5)]
    search_id = _setup(sf, cfg, conhecidos)
    with sf() as s:
        s.get(Search, search_id).incremental_sweep_cursor = json.dumps(
            {"horizontes": [{"token": "1", "desde": utcnow().isoformat()}]})
        s.commit()
    um = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    client = FakeWallapopClient(
        pages=[[item(f"r{i}") for i in range(40)], [item("x")], [item("y")]],
        tokens=["t1", "t2"])
    run_incremental(sf, client, search_id, um)
    with sf() as s:
        cursor = s.get(Search, search_id).incremental_sweep_cursor
    assert [h["token"] for h in json.loads(cursor)["horizontes"]] == ["t1", "1"]


def test_cursor_no_formato_antigo_continua(sf, cfg):
    import json
    conhecidos = [item(f"k{i}") for i in range(5)]
    search_id = _setup(sf, cfg, conhecidos)
    with sf() as s:
        s.get(Search, search_id).incremental_sweep_cursor = json.dumps(
            {"token": "1", "proxima_origem": "continuacao"})
        s.commit()
    dois = type(cfg)(**{**cfg.__dict__, "max_pages": 2})
    client = FakeWallapopClient(
        pages=[conhecidos, [item("antigo-1")], [item("antigo-2")]])
    run_incremental(sf, client, search_id, dois)
    assert [c["next_page"] for c in client.search_calls] == [None, "1"]


def test_horizontes_limitados_a_tres(sf, cfg):
    import json
    conhecidos = [item(f"k{i}") for i in range(5)]
    search_id = _setup(sf, cfg, conhecidos)
    um = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    for rodada in range(5):
        client = FakeWallapopClient(
            pages=[[item(f"r{rodada}-{i}") for i in range(10)], [item("x")]],
            tokens=[f"t{rodada}"])
        run_incremental(sf, client, search_id, um)
    with sf() as s:
        cursor = s.get(Search, search_id).incremental_sweep_cursor
    assert [h["token"] for h in json.loads(cursor)["horizontes"]] == [
        "t4", "t3", "t2"]


def test_horizonte_vencido_e_descartado(sf, cfg):
    import json
    conhecidos = [item(f"k{i}") for i in range(5)]
    search_id = _setup(sf, cfg, conhecidos)
    velho = (utcnow() - timedelta(hours=30)).isoformat()
    with sf() as s:
        s.get(Search, search_id).incremental_sweep_cursor = json.dumps(
            {"horizontes": [{"token": "1", "desde": velho}]})
        s.commit()
    dois = type(cfg)(**{**cfg.__dict__, "max_pages": 2})
    client = FakeWallapopClient(pages=[conhecidos, [item("antigo-1")]])
    run_incremental(sf, client, search_id, dois)
    assert [c["next_page"] for c in client.search_calls] == [None]


def test_detalhe_preenche_envio_que_a_busca_desconhecia(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("novoE", shipping=None), item("k0")]],
        details={"novoE": detail("novoE", shipping=True)})
    assert run_incremental(sf, client, search_id, cfg) == ["novoE"]
    with sf() as s:
        assert s.get(Listing, "novoE").shipping is True
        assert s.query(Analysis).filter_by(listing_id="novoE").count() == 1


def test_detalhe_sem_envio_nao_apaga_o_da_busca(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("novoF", shipping=True), item("k0")]],
        details={"novoF": detail("novoF", shipping=None)})
    assert run_incremental(sf, client, search_id, cfg) == ["novoF"]
    with sf() as s:
        assert s.get(Listing, "novoF").shipping is True


def test_anuncio_visto_pela_busca_b_ganha_vinculo_e_analise_na_b(sf, cfg):
    """O defeito que a N:N corrige: anuncio capturado pela A alerta na B.

    A extracao e uma so (a Analysis e por anuncio), mas o par (anuncio, B)
    nasce na varredura da B e essa busca avalia seu proprio min_score e manda
    para o seu proprio chat, sem gastar IA de novo.
    """
    with sf() as s:
        busca_a = make_search(s, name="busca A", chat_id="chatA")
        busca_b = make_search(s, name="busca B", chat_id="chatB")
        s.commit()
        id_a, id_b = busca_a.id, busca_b.id
    pagina = [item("comum", price=199.0)]
    run_incremental(sf, FakeWallapopClient(pages=[pagina],
                                           details={"comum": detail("comum")}),
                    id_a, cfg)
    process_pending(sf, FakePool([[extraido("comum")], AllProvidersExhausted("cota")]),
                    cfg, pontuar=nota_fixa(90))
    with sf() as s:
        assert s.query(Notification).one().chat_id == "chatA"

    novos_b = run_incremental(sf, FakeWallapopClient(pages=[pagina]), id_b, cfg)

    assert novos_b == ["comum"]
    with sf() as s:
        assert s.get(ListingSearch, ("comum", id_b)) is not None
        # nenhuma extracao nova: a analise continua unica, por anuncio
        assert s.query(Analysis).filter_by(listing_id="comum").count() == 1
        assert s.query(Analysis).filter_by(status="pending").count() == 0
        alerta_b = s.query(Notification).filter_by(chat_id="chatB").one()
        assert (alerta_b.search_id, alerta_b.score) == (id_b, 90)


def test_vinculo_existente_so_atualiza_last_seen(sf, cfg, monkeypatch):
    with sf() as s:
        search = make_search(s)
        search_id = search.id
        _l, criado, _prev, novo_vinculo = upsert_listing(s, search, item("k0"))
        assert (criado, novo_vinculo) == (True, True)
        s.commit()
        vinculo = s.get(ListingSearch, ("k0", search_id))
        nascimento, primeira_vista = vinculo.first_seen_at, vinculo.last_seen_at
    momentos = iter([
        datetime(2099, 1, 1, 0, 0, 1),
        datetime(2099, 1, 1, 0, 0, 2),
    ])
    monkeypatch.setattr("app.sweeps.utcnow", lambda: next(momentos))
    with sf() as s:
        search = s.get(Search, search_id)
        _l, criado, _prev, novo_vinculo = upsert_listing(s, search, item("k0"))
        assert (criado, novo_vinculo) == (False, False)
        s.commit()
    with sf() as s:
        assert s.query(ListingSearch).count() == 1
        vinculo = s.get(ListingSearch, ("k0", search_id))
        assert vinculo.first_seen_at == nascimento
        assert vinculo.last_seen_at == datetime(2099, 1, 1, 0, 0, 2)
        assert vinculo.last_seen_at > primeira_vista


def test_reexecutar_nao_duplica_analise(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    page = [item("novo9"), item("k0")]
    client = FakeWallapopClient(pages=[page], details={"novo9": detail("novo9")})
    assert run_incremental(sf, client, search_id, cfg) == ["novo9"]
    client2 = FakeWallapopClient(pages=[page], details={"novo9": detail("novo9")})
    assert run_incremental(sf, client2, search_id, cfg) == []
    with sf() as s:
        assert s.query(Analysis).filter_by(listing_id="novo9").count() == 1


def test_fora_do_escopo_sem_envio_nao_gasta_detalhe_nem_ia(sf, cfg):
    """O filtro do perfil roda na PERSISTENCIA, antes do recurso escasso.

    O escasso nao e a cota de IA, e a requisicao do detalhe: filtrar so na
    frente da IA economizaria a cota que sobra e nao a que falta.
    """
    with sf() as s:
        search_id = make_search(s, profile_key="rayban",
                               baseline_done=True).id
        s.commit()
    fora = item("stories1", title="Ray-Ban Stories originales", shipping=None)
    dentro = item("meta1", title="Ray-Ban Meta gen 2")
    client = FakeWallapopClient(pages=[[fora, dentro]],
                               details={"meta1": detail("meta1"),
                                        "stories1": detail("stories1")})
    run_incremental(sf, client, search_id, cfg)

    assert client.detail_calls == ["meta1"]  # o irmao nem custou requisicao
    with sf() as s:
        assert s.query(Analysis).filter_by(listing_id="stories1").count() == 0
        assert s.query(Analysis).filter_by(listing_id="meta1").one().status \
            == "pending"
    # e a IA tambem nao o ve: a fila so entrega o que esta pendente
    pool = FakePool([[extraido("meta1")]])
    process_pending(sf, pool, cfg)
    assert pool.calls[0]["ids"] == ["meta1"]


def test_preco_simbolico_abaixo_do_piso_do_perfil_nao_gasta_detalhe(sf, cfg):
    """"1 EUR" e o "escribeme" do vendedor, nao um preco: nao vale a requisicao."""
    with sf() as s:
        search_id = make_search(s, profile_key="iphone", baseline_done=True).id
        s.commit()
    client = FakeWallapopClient(
        pages=[[item("isca", title="iPhone 15 Pro", price=1.0),
                item("real", title="iPhone 15 Pro", price=600.0)]],
        details={"isca": detail("isca"), "real": detail("real")})
    run_incremental(sf, client, search_id, cfg)
    assert client.detail_calls == ["real"]
    with sf() as s:
        # segue na fila da IA (o piso e sobre o DETALHE, nao sobre a analise)
        assert s.query(Analysis).filter_by(listing_id="isca").one().status \
            == "pending"


def test_queda_vista_pela_incremental_realerta(sf, cfg):
    """A queda mais comum do Wallapop e vista PRIMEIRO aqui (T1.22, achado F1).

    A incremental roda a cada ~30 min e a completa uma vez por dia, e o padrao
    do vendedor e subir o anuncio (bump) junto com a rebaja. Enquanto a
    incremental descartava o preco anterior que `upsert_listing` devolve, a
    queda morria: a completa do dia seguinte ja via o preco NOVO, sem nada com
    que comparar, e o realerta nunca acontecia. Fluxo inteiro, com o scorer
    real: 400 EUR alertados, 320 EUR vistos pela incremental.
    """
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70,
                             baseline_done=False)
        search_id = search.id
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", price=400.0)]]),
                 search_id, cfg)
    with sf() as s:
        search = s.get(Search, search_id)
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        s.add(Analysis(listing_id="alvo", trigger="new", status="done",
                       profile_key="iphone", is_product=True,
                       variant_key="iphone_13_pro_128", condition="bom",
                       confidence=1.0))
        s.add(Notification(listing_id="alvo", search_id=search_id,
                           chat_id=search.chat_id, reason="new",
                           text="texto antigo", score=70, price_at=400.0,
                           status="sent"))
        s.commit()

    client = FakeWallapopClient(pages=[[item("alvo", price=320.0, bumped=True)]])
    run_incremental(sf, client, search_id, cfg)

    with sf() as s:
        n = s.query(Notification).filter_by(listing_id="alvo").one()
        assert (n.status, n.reason, n.price_at) == ("waiting_seller", "price_drop", 320.0)
        assert "PRECO CAIU" in n.text
        # o realerta repontuou de graca com a estatistica de verdade
        assert s.query(Analysis).filter_by(listing_id="alvo").one().score == 84


def test_queda_pequena_na_incremental_enfileira_analise_quando_falta_retrato(sf, cfg):
    """Sem retrato nenhum, a queda cai no caminho caro: fila de extracao.

    E o mesmo par de acoes da varredura completa (`handle_price_drop` primeiro,
    `enfileirar_analise` como plano B), e o limiar da busca vale aqui tambem.
    """
    search_id = _setup(sf, cfg, [item("a", price=300.0), item("b", price=300.0)])
    client = FakeWallapopClient(
        pages=[[item("a", price=240.0, bumped=True),
                item("b", price=295.0, bumped=True)]])
    run_incremental(sf, client, search_id, cfg)
    with sf() as s:
        pend = s.query(Analysis).filter_by(status="pending").all()
        # queda de 20% sim, queda de 1.6% nao
        assert [(a.listing_id, a.trigger, a.price_at) for a in pend] == [
            ("a", "price_drop", 240.0)]


def test_anuncio_que_volta_do_gone_volta_para_a_fila(sf, cfg):
    """gone -> reaparece era silencio permanente e sem contador (T1.22, F5).

    A analise pendente no momento em que o anuncio sai do ar e fechada sem IA;
    quando o vendedor o reativa, `criado` e `vinculo_novo` sao os dois falsos e
    nada re-enfileirava. So uma queda de preco acima do limiar o resgataria.
    """
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(pages=[[item("volta"), item("k0")]],
                                details={"volta": detail("volta")})
    assert run_incremental(sf, client, search_id, cfg) == ["volta"]

    # o vendedor pausa o anuncio: a completa o marca gone e a fila fecha a
    # pendente sem gastar requisicao
    run_full_sweep(sf, FakeWallapopClient(pages=[[item("k0")]]), search_id, cfg)
    process_pending(sf, FakePool([]), cfg)
    with sf() as s:
        assert s.get(Listing, "volta").status == "gone"
        assert s.query(Analysis).filter_by(listing_id="volta").one().status \
            == "skipped"

    # e reativa: o anuncio volta ao feed e precisa voltar tambem para a fila
    run_incremental(sf, FakeWallapopClient(pages=[[item("volta"), item("k0")]]),
                    search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "volta").status == "active"
        assert s.query(Analysis).filter_by(listing_id="volta",
                                           status="pending").count() == 1


def test_anuncio_que_volta_do_gone_com_retrato_pronto_nao_regasta_ia(sf, cfg):
    """Quem ja foi extraido uma vez nao volta para a fila: a volta ao ar nao
    apaga o retrato, e re-analisar de graca custaria cota de verdade."""
    search_id = _setup(sf, cfg, [item("k0")])
    run_incremental(sf, FakeWallapopClient(pages=[[item("volta"), item("k0")]]),
                    search_id, cfg)
    with sf() as s:
        analise = s.query(Analysis).filter_by(listing_id="volta").one()
        analise.status = "done"
        analise.is_product = True
        s.get(Listing, "volta").status = "gone"
        s.commit()
    run_incremental(sf, FakeWallapopClient(pages=[[item("volta"), item("k0")]]),
                    search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "volta").status == "active"
        assert s.query(Analysis).filter_by(listing_id="volta").count() == 1


def test_volta_do_gone_com_retrato_reavalia_o_portao(sf, cfg):
    """Em gone o should_notify cala; ao voltar ao ar com retrato pronto, nada
    mais reavaliava e o anuncio bom ficava mudo."""
    with sf() as s:
        search = make_search(s)
        make_listing(s, search, id="g1", status="gone", seller_id="v1")
        s.add(Analysis(listing_id="g1", trigger="new", status="done",
                       score=90, is_product=True))
        s.commit()
        search_id = search.id
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("g1", user_id="v1")]]), search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "g1").status == "active"
        assert s.query(Analysis).filter_by(listing_id="g1").count() == 1
        assert s.query(Notification).filter_by(
            listing_id="g1", search_id=search_id).count() == 1


def _reservado_com_nota(sf, reservado=True):
    with sf() as s:
        search = make_search(s)
        make_listing(s, search, id="r1", reserved=reservado, seller_id="v1")
        s.add(Analysis(listing_id="r1", trigger="new", status="done",
                       score=90))
        s.commit()
        return search.id


def test_reserva_que_cai_reavalia_o_portao(sf, cfg):
    """O portao calou na hora da analise porque o anuncio estava reservado;
    a reserva caiu e nada reavaliava: silencio permanente."""
    search_id = _reservado_com_nota(sf)
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("r1", reserved=False, user_id="v1")]]), search_id, cfg)
    with sf() as s:
        alerta = s.query(Notification).filter_by(
            listing_id="r1", search_id=search_id).one()
        assert alerta.status == "waiting_seller"


def test_continua_reservado_nao_reavalia(sf, cfg):
    search_id = _reservado_com_nota(sf)
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("r1", reserved=True, user_id="v1")]]), search_id, cfg)
    with sf() as s:
        assert s.query(Notification).count() == 0


def test_reserva_que_cai_na_completa_tambem_reavalia(sf, cfg):
    search_id = _reservado_com_nota(sf)
    run_full_sweep(sf, FakeWallapopClient(
        pages=[[item("r1", reserved=False, user_id="v1")]]), search_id, cfg)
    with sf() as s:
        assert s.query(Notification).filter_by(
            listing_id="r1", search_id=search_id).count() == 1


def test_reserva_que_cai_nao_repete_alerta_ja_enviado(sf, cfg):
    search_id = _reservado_com_nota(sf)
    with sf() as s:
        s.add(Notification(listing_id="r1", search_id=search_id, chat_id="-1",
                           reason="new", text="x", status="sent"))
        s.commit()
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("r1", reserved=False, user_id="v1")]]), search_id, cfg)
    with sf() as s:
        assert s.query(Notification).one().status == "sent"


def _recusado_pela_ia(sf, cfg, listing_id="volta"):
    """Busca com o anuncio ja recusado pela IA ("nao e o produto")."""
    search_id = _setup(sf, cfg, [item("k0")])
    run_incremental(sf, FakeWallapopClient(
        pages=[[item(listing_id, price=300.0), item("k0")]]), search_id, cfg)
    with sf() as s:
        analise = s.query(Analysis).filter_by(listing_id=listing_id).one()
        analise.status = "skipped"
        analise.is_product = False
        analise.provider = "gemini-3.5-flash-lite"
        s.commit()
    return search_id


def test_recusado_pela_ia_que_volta_do_gone_nao_regasta_ia(sf, cfg):
    """A recusa e veredito tanto quanto o retrato (onda 0, 22/11/2026).

    So o `done` contava, e 16.588 chamadas (19% de todas) reanalisaram anuncio
    que a IA ja tinha recusado; 99,4% foram recusados de novo.
    """
    search_id = _recusado_pela_ia(sf, cfg)
    with sf() as s:
        s.get(Listing, "volta").status = "gone"
        s.commit()
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("volta", price=300.0), item("k0")]]), search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "volta").status == "active"
        assert s.query(Analysis).filter_by(listing_id="volta").count() == 1


def test_recusado_pela_ia_com_queda_de_preco_nao_regasta_ia(sf, cfg):
    search_id = _recusado_pela_ia(sf, cfg)
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("volta", price=200.0, bumped=True), item("k0")]]),
        search_id, cfg)
    with sf() as s:
        assert s.query(Analysis).filter_by(listing_id="volta").count() == 1


def test_recusado_pela_ia_que_liga_o_envio_nao_regasta_ia(sf, cfg):
    search_id = _recusado_pela_ia(sf, cfg)
    with sf() as s:
        s.get(Listing, "volta").shipping = False
        s.commit()
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("volta", price=300.0), item("k0")]]), search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "volta").shipping is True
        assert s.query(Analysis).filter_by(listing_id="volta").count() == 1


def test_recusado_pela_ia_com_titulo_novo_volta_para_a_fila(sf, cfg):
    """Titulo novo e anuncio novo para a IA: "Movil" pode virar "iPhone 13"."""
    search_id = _recusado_pela_ia(sf, cfg)
    run_incremental(sf, FakeWallapopClient(
        pages=[[item("volta", price=300.0, title="iPhone 13 128GB"),
                item("k0")]]), search_id, cfg)
    with sf() as s:
        assert s.query(Analysis).filter_by(listing_id="volta",
                                           status="pending").count() == 1


def test_heartbeat_bate_a_cada_pagina(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(pages=[[item("k0")]])
    batidas = []
    run_incremental(sf, client, search_id, cfg, heartbeat=lambda: batidas.append(1))
    assert len(batidas) == 1


def test_heartbeat_bate_tambem_entre_os_detalhes(sf, cfg):
    search_id = _setup(sf, cfg, [item("k0")])
    client = FakeWallapopClient(
        pages=[[item("n1"), item("n2"), item("k0")]],
        details={"n1": detail("n1"), "n2": detail("n2")})
    batidas = []
    run_incremental(sf, client, search_id, cfg, heartbeat=lambda: batidas.append(1))
    assert client.seller_calls == []
    assert len(batidas) == 3  # 1 pagina + 1 por detalhe
