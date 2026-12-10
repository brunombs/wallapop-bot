import json
from datetime import datetime, timedelta

from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, Search
from app.sweeps import run_baseline, run_full_sweep
from tests.factories import make_comparaveis, make_listing, make_search
from tests.fakes import FakeWallapopClient, detail, item, token_de_cursor


def _setup(sf, cfg, baseline_items):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[baseline_items]), search_id, cfg)
    return search_id


def test_queda_de_preco_enfileira_reanalise(sf, cfg):
    search_id = _setup(sf, cfg, [item("a", price=300.0), item("b", price=300.0)])
    client = FakeWallapopClient(
        pages=[[item("a", price=240.0), item("b", price=295.0)]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.drops == 1  # queda de 20% sim, queda de 1.6% nao
    with sf() as s:
        pend = s.query(Analysis).filter_by(status="pending").all()
        assert [(a.listing_id, a.trigger, a.price_at) for a in pend] == [
            ("a", "price_drop", 240.0)]


def test_sumidos_viram_gone_somente_com_varredura_completa(sf, cfg):
    search_id = _setup(sf, cfg, [item("a"), item("b"), item("c")])
    client = FakeWallapopClient(pages=[[item("a")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.completed is True
    assert result.gone == 2
    with sf() as s:
        assert s.get(Listing, "b").status == "gone"
        assert s.get(Listing, "c").status == "gone"
        assert s.get(Listing, "a").status == "active"
        assert s.get(Search, search_id).last_full_sweep_at is not None


def test_varredura_truncada_nao_marca_gone(sf, cfg):
    small = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    search_id = _setup(sf, cfg, [item("a"), item("b")])
    client = FakeWallapopClient(pages=[[item("a")], [item("b")]])
    result = run_full_sweep(sf, client, search_id, small)
    assert result.completed is False
    assert result.gone == 0
    with sf() as s:
        assert s.get(Listing, "b").status == "active"


def test_gone_espera_todas_as_buscas_que_vinculam_o_anuncio(
        sf, cfg, monkeypatch):
    """Anuncio coberto por duas buscas so morre quando some das duas."""
    class _Relogio:
        agora = datetime(2099, 1, 1)

        def __call__(self):
            self.agora += timedelta(seconds=1)
            return self.agora

    monkeypatch.setattr("app.sweeps.utcnow", _Relogio())
    with sf() as s:
        id_a = make_search(s, name="busca A", baseline_done=False).id
        id_b = make_search(s, name="busca B", baseline_done=False).id
        s.commit()
    pagina = [item("x")]
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_a, cfg)
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_b, cfg)
    with sf() as s:
        assert s.query(ListingSearch).filter_by(listing_id="x").count() == 2
    # a B varre tudo e encontra o anuncio: e essa varredura que a cobertura da
    # B tem que provar quando a A perguntar
    run_full_sweep(sf, FakeWallapopClient(pages=[pagina]), id_b, cfg)

    # a A varre tudo e nao acha mais o anuncio, mas a B ainda o cobre
    vazia = run_full_sweep(sf, FakeWallapopClient(pages=[[]]), id_a, cfg)
    assert (vazia.completed, vazia.gone) == (True, 0)
    with sf() as s:
        assert s.get(Listing, "x").status == "active"

    # agora a B tambem varre tudo sem encontrar: ai sim o anuncio morre
    vazia_b = run_full_sweep(sf, FakeWallapopClient(pages=[[]]), id_b, cfg)
    assert vazia_b.gone == 1
    with sf() as s:
        assert s.get(Listing, "x").status == "gone"


def test_busca_pausada_nao_segura_o_gone(sf, cfg):
    with sf() as s:
        id_a = make_search(s, name="busca A", baseline_done=False).id
        pausada = make_search(s, name="busca pausada", baseline_done=False)
        id_pausada = pausada.id
        s.commit()
    pagina = [item("x")]
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_a, cfg)
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_pausada, cfg)
    with sf() as s:
        s.get(Search, id_pausada).active = False
        s.commit()
    result = run_full_sweep(sf, FakeWallapopClient(pages=[[]]), id_a, cfg)
    assert result.gone == 1
    with sf() as s:
        assert s.get(Listing, "x").status == "gone"


def test_novo_descoberto_na_completa_entra_na_fila(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    client = FakeWallapopClient(pages=[[item("a"), item("surpresa")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.new == 1
    with sf() as s:
        pend = s.query(Analysis).filter_by(status="pending").one()
        assert (pend.listing_id, pend.trigger) == ("surpresa", "new")


def _menos_paginas(cfg, quantas):
    return type(cfg)(**{**cfg.__dict__, "max_pages": quantas})


def test_heartbeat_bate_a_cada_pagina(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    client = FakeWallapopClient(pages=[[item("a")], [item("b")], [item("c")]])
    batidas = []
    run_full_sweep(sf, client, search_id, cfg, heartbeat=lambda: batidas.append(1))
    assert len(batidas) == 5  # 3 paginas + 2 tentativas de detalhe


def test_varredura_truncada_nao_carimba_a_data_da_completa(sf, cfg):
    """O defeito herdado da T1.1: truncada carimbava e provava cobertura falsa.

    Com o carimbo indevido, o anuncio que ficou nas paginas nao lidas passava a
    parecer coberto por esta busca e podia virar `gone` cedo demais, com o
    alerta perdido no caminho.
    """
    search_id = _setup(sf, cfg, [item("a"), item("b")])
    client = FakeWallapopClient(pages=[[item("a")], [item("b")]])
    result = run_full_sweep(sf, client, search_id, _menos_paginas(cfg, 1))
    assert result.completed is False
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.last_full_sweep_at is None
        assert busca.full_sweep_cursor is not None


def test_retomada_continua_do_cursor_em_vez_de_recomecar(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    paginas = [[item("a")], [item("b")], [item("c")]]
    uma_pagina = _menos_paginas(cfg, 1)

    primeira = FakeWallapopClient(pages=paginas)
    run_full_sweep(sf, primeira, search_id, uma_pagina)
    assert [c["next_page"] for c in primeira.search_calls] == [None]

    segunda = FakeWallapopClient(pages=paginas)
    run_full_sweep(sf, segunda, search_id, uma_pagina)
    # retomou na pagina 2, nao recomecou do topo
    assert [c["next_page"] for c in segunda.search_calls] == ["1"]

    terceira = FakeWallapopClient(pages=paginas)
    result = run_full_sweep(sf, terceira, search_id, uma_pagina)
    assert [c["next_page"] for c in terceira.search_calls] == ["2"]
    assert result.completed is True
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.full_sweep_cursor is None       # completou: cursor limpo
        assert busca.last_full_sweep_at is not None  # e so agora carimba


def test_retomada_nao_mata_o_que_a_primeira_parte_ja_tinha_visto(sf, cfg):
    """O carimbo da varredura e o inicio da PRIMEIRA parte, e vai no cursor.

    Sem isso, a parte final carimbaria a propria hora de inicio e tudo que a
    parte anterior viu ficaria com `last_seen_at` mais velho que o carimbo, ou
    seja, o anuncio vivo da pagina 1 morreria por causa da retomada.
    """
    search_id = _setup(sf, cfg, [item("a"), item("b")])
    paginas = [[item("a")], [item("b")]]
    uma_pagina = _menos_paginas(cfg, 1)
    run_full_sweep(sf, FakeWallapopClient(pages=paginas), search_id, uma_pagina)
    result = run_full_sweep(sf, FakeWallapopClient(pages=paginas), search_id,
                            uma_pagina)
    assert (result.completed, result.gone) == (True, 0)
    with sf() as s:
        assert s.get(Listing, "a").status == "active"
        assert s.get(Listing, "b").status == "active"


def test_cursor_velho_demais_e_descartado(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    with sf() as s:
        s.get(Search, search_id).full_sweep_cursor = json.dumps({
            "token": "1", "paginas": 1,
            "inicio": (utcnow() - timedelta(days=3)).isoformat()})
        s.commit()
    client = FakeWallapopClient(pages=[[item("a")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert [c["next_page"] for c in client.search_calls] == [None]
    assert result.completed is True


def test_total_remoto_da_primeira_pagina_e_persistido(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    client = FakeWallapopClient(pages=[[item("a")], [item("b")]],
                                tokens=[token_de_cursor(6512)])
    run_full_sweep(sf, client, search_id, cfg)
    with sf() as s:
        assert s.get(Search, search_id).total_remoto == 6512


def test_detalhe_com_mais_de_sete_dias_volta_ao_orcamento(sf, cfg):
    search_id = _setup(sf, cfg, [item("a", price=300.0), item("b", price=300.0)])
    with sf() as s:
        velho = s.get(Listing, "a")
        velho.detail_fetched = True
        velho.detail_fetched_at = utcnow() - timedelta(days=8)
        recente = s.get(Listing, "b")
        recente.detail_fetched = True
        recente.detail_fetched_at = utcnow() - timedelta(days=2)
        s.commit()
    client = FakeWallapopClient(
        pages=[[item("a", price=300.0), item("b", price=300.0)]],
        details={"a": detail("a", views=99, favorites=7, price=280.0),
                 "b": detail("b")})
    run_full_sweep(sf, client, search_id, cfg)
    assert client.detail_calls == ["a"]  # o de 2 dias nao custa requisicao
    with sf() as s:
        anuncio = s.get(Listing, "a")
        assert (anuncio.views, anuncio.favorites) == (99, 7)
        assert anuncio.price == 280.0  # o preco do detalhe corrige o da busca


def test_redetalhe_nao_rouba_o_orcamento_do_anuncio_novo(sf, cfg):
    """Anuncio novo vem primeiro: ele e o que pode virar alerta hoje."""
    um_detalhe = type(cfg)(**{**cfg.__dict__, "detail_budget_per_cycle": 1})
    search_id = _setup(sf, um_detalhe, [item("a")])
    with sf() as s:
        velho = s.get(Listing, "a")
        velho.detail_fetched = True
        velho.detail_fetched_at = utcnow() - timedelta(days=30)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a"), item("novo")]],
                                details={"a": detail("a"), "novo": detail("novo")})
    run_full_sweep(sf, client, search_id, um_detalhe)
    assert client.detail_calls == ["novo"]


def test_completa_nao_consulta_vendedor_mesmo_com_detalhe(sf, cfg):
    um_detalhe = type(cfg)(**{**cfg.__dict__, "detail_budget_per_cycle": 1})
    search_id = _setup(sf, um_detalhe, [item("conhecido")])
    perfil = {
        "registrado_em_ms": 1_500_000_000_000,
        "tipo": "normal",
        "raw": {},
    }
    client = FakeWallapopClient(
        pages=[[item("n1", user_id="v1"), item("n2", user_id="v2")]],
        details={"n1": detail("n1"), "n2": detail("n2")},
        sellers={"v1": {**perfil, "id": "v1"},
                 "v2": {**perfil, "id": "v2"}},
    )

    run_full_sweep(sf, client, search_id, um_detalhe)

    assert client.detail_calls == ["n1"]
    assert client.seller_calls == []


def test_completa_monta_alerta_de_vinculo_depois_do_vendedor(sf, cfg):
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

    run_full_sweep(sf, client, segunda_id, cfg)

    with sf() as s:
        assert s.query(Notification).one().status == "waiting_seller"
    from app.fila_vendedores import processar_fila_vendedores
    processar_fila_vendedores(sf, client)

    with sf() as s:
        alerta = s.query(Notification).filter_by(
            listing_id="compartilhado", search_id=segunda_id).one()
        assert "conta criada ha" in alerta.text
        assert "nenhuma venda" in alerta.text


def test_heartbeat_bate_tambem_entre_os_detalhes(sf, cfg):
    """Ate 20 detalhes cabem entre duas paginas; a API lenta estoura os 600 s
    do watchdog no meio deles e o processo morre em loop."""
    search_id = _setup(sf, cfg, [item("a")])
    client = FakeWallapopClient(
        pages=[[item("a"), item("n1"), item("n2")]],
        details={"n1": detail("n1"), "n2": detail("n2")})
    batidas = []
    run_full_sweep(sf, client, search_id, cfg, heartbeat=lambda: batidas.append(1))
    assert client.detail_calls == ["n1", "n2"]
    assert client.seller_calls == []
    assert len(batidas) == 3  # 1 pagina + 1 por detalhe


def test_completa_carimba_a_agenda_com_o_fim_e_a_cobertura_com_o_inicio(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    run_full_sweep(sf, FakeWallapopClient(pages=[[item("a")]]), search_id, cfg)
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.last_full_sweep_at <= busca.full_sweep_done_at


def test_queda_vista_so_no_detalhe_realerta(sf, cfg):
    """Re-detalhe semanal: a busca traz o preco velho e so o detalhe cai.

    T1.22, achado F2: `apply_detail` devolvia o preco anterior e
    `_aplica_detalhes` so gravava o PricePoint, entao a queda vista pelo
    detalhe (o caminho do `rebuscar`, que por definicao so pega anuncio ativo e
    ja com retrato) nunca chamava o handler.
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
        alvo = s.get(Listing, "alvo")
        alvo.detail_fetched = True
        alvo.detail_fetched_at = utcnow() - timedelta(days=8)
        s.commit()

    client = FakeWallapopClient(
        pages=[[item("alvo", price=400.0)]],
        details={"alvo": detail("alvo", price=320.0)})
    result = run_full_sweep(sf, client, search_id, cfg)

    assert client.detail_calls == ["alvo"]
    assert result.drops == 1
    with sf() as s:
        assert s.get(Listing, "alvo").price == 320.0
        n = s.query(Notification).filter_by(listing_id="alvo").one()
        assert (n.status, n.reason, n.price_at) == ("waiting_seller", "price_drop", 320.0)
        assert "PRECO CAIU" in n.text


def test_cursor_vencido_avisa_ops(sf, cfg):
    """Reinicio silencioso e a busca grande relendo a cabeca para sempre: nunca
    carimba, nunca marca gone, e consome teto toda hora sem ninguem saber."""
    from app.settings_store import set_setting
    search_id = _setup(sf, cfg, [item("a")])
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        s.get(Search, search_id).full_sweep_cursor = json.dumps({
            "token": "1", "paginas": 40,
            "inicio": (utcnow() - timedelta(days=2)).isoformat()})
        s.commit()
    run_full_sweep(sf, FakeWallapopClient(pages=[[item("a")]]), search_id, cfg)
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").one()
        assert "recomecando" in ops.text or "recomecar" in ops.text


def test_completa_bloqueio_no_detalhe_nao_perde_vinculo_nem_detalhe_baixado(sf, cfg):
    import pytest

    from app.wallapop.client import WallapopBlocked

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
        segunda = make_search(s, baseline_done=True)
        segunda_id = segunda.id
        s.commit()

    client = _BloqueiaNoSegundo(
        pages=[[item("n1"), item("n2"),
                item("compartilhado", user_id="v1")]],
        details={"n1": detail("n1"), "n2": detail("n2")})
    with pytest.raises(WallapopBlocked):
        run_full_sweep(sf, client, segunda_id, cfg)
    with sf() as s:
        assert s.query(Notification).filter_by(
            listing_id="compartilhado", search_id=segunda_id).count() == 1
        assert s.get(Listing, "n1").detail_fetched is True
