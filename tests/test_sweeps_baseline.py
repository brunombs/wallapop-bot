from app.ai.analyze import process_pending, repontuar_pendentes
from app.models import Analysis, Listing, Notification, PricePoint, Search
from app.sweeps import run_baseline, run_incremental, upsert_listing
from app.wallapop.client import WallapopBlocked
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, extraido, item, nota_fixa


def test_baseline_salva_tudo_sem_notificar(sf, cfg):
    with sf() as s:
        search = make_search(s, baseline_done=False)
        s.commit()
        search_id = search.id
    client = FakeWallapopClient(pages=[[item("a1"), item("a2")], [item("a3")]])
    result = run_baseline(sf, client, search_id, cfg)
    assert (result.pages, result.new, result.completed) == (2, 3, True)
    with sf() as s:
        assert s.query(Listing).count() == 3
        assert s.query(PricePoint).count() == 3
        assert s.query(Analysis).count() == 0
        assert s.query(Notification).count() == 0
        assert s.get(Search, search_id).baseline_done is True
        lst = s.get(Listing, "a1")
        assert lst.web_url == "https://es.wallapop.com/item/slug-a1"


def test_baseline_sensor_enfileira_so_elegiveis_sem_notificar(sf, cfg):
    with sf() as s:
        search_id = make_search(
            s,
            baseline_done=False,
            notify_enabled=False,
        ).id
        s.commit()

    run_baseline(
        sf,
        FakeWallapopClient(
            pages=[
                [
                    item("com-envio", shipping=True),
                    item("sem-envio", shipping=False),
                    item("desconhecido", shipping=None),
                ]
            ]
        ),
        search_id,
        cfg,
    )

    with sf() as s:
        assert {row.id for row in s.query(Listing).all()} == {
            "com-envio",
            "sem-envio",
            "desconhecido",
        }
        assert [a.listing_id for a in s.query(Analysis).all()] == ["com-envio"]
        assert s.query(Notification).count() == 0


def test_notify_backlog_processa_e_alerta_o_acervo_da_propria_busca(sf, cfg):
    with sf() as s:
        search_id = make_search(
            s,
            baseline_done=False,
            notify_enabled=True,
            notify_backlog=True,
            profile_key="iphone",
        ).id
        s.commit()

    client = FakeWallapopClient(pages=[[item("acervo", shipping=True)]])
    run_baseline(sf, client, search_id, cfg)
    assert client.seller_calls == []
    with sf() as s:
        # O detalhe e externo ao contrato desta regressao; deixa a fila pronta
        # para provar o fluxo baseline -> analise -> notificacao.
        s.get(Listing, "acervo").detail_fetched = True
        s.commit()

    process_pending(
        sf,
        FakePool([[extraido("acervo")]]),
        cfg,
        pontuar=nota_fixa(95),
    )

    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id="acervo").one()
        assert (analysis.trigger, analysis.status) == ("new", "done")
        notification = s.query(Notification).one()
        assert notification.search_id == search_id
        assert notification.reason == "new"


def test_notify_backlog_avisa_a_propria_busca_mesmo_com_analise_de_outra(sf, cfg):
    """Acervo ja retratado por OUTRA busca nao pode silenciar o backlog desta.

    `has_analysis` corretamente evita reanalisar, mas sem `notificar_vinculo_novo`
    o vinculo novo desta busca nunca aplica o proprio corte ao veredito que ja
    existe: o anuncio elegivel do acervo simplesmente desaparece, sem alerta e
    sem nova analise.
    """
    with sf() as s:
        alerta_id = make_search(
            s,
            name="alerta",
            baseline_done=True,
            notify_enabled=True,
            profile_key="iphone",
        ).id
        backlog_id = make_search(
            s,
            name="backlog",
            baseline_done=False,
            notify_enabled=True,
            notify_backlog=True,
            profile_key="iphone",
        ).id
        s.commit()

    run_incremental(
        sf,
        FakeWallapopClient(pages=[[item("compartilhado", shipping=True)]]),
        alerta_id,
        cfg,
    )
    with sf() as s:
        s.get(Listing, "compartilhado").detail_fetched = True
        s.commit()
    process_pending(
        sf,
        FakePool([[extraido("compartilhado")]]),
        cfg,
        pontuar=nota_fixa(95),
    )

    run_baseline(
        sf,
        FakeWallapopClient(pages=[[item("compartilhado", shipping=True)]]),
        backlog_id,
        cfg,
    )

    with sf() as s:
        assert s.query(Analysis).filter_by(listing_id="compartilhado").count() == 1
        notification = s.query(Notification).filter_by(search_id=backlog_id).one()
        assert notification.reason == "new"


def test_notify_backlog_monta_vinculo_depois_de_consultar_vendedor(sf, cfg):
    from datetime import timedelta

    from app.db import utcnow

    with sf() as s:
        primeira = make_search(s)
        listing = make_listing(s, primeira, id="compartilhado", seller_id="v1")
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done", score=90))
        # trava desligada: o teste e da linha do vendedor no alerta, nao da
        # trava (que nasce ligada e calaria a conta nova sem vendas)
        backlog_id = make_search(
            s, baseline_done=False, notify_backlog=True, bloquear_vendedor_suspeito=False
        ).id
        s.commit()

    # 10 dias: na faixa em que as vendas sao consultadas (7 a 30)
    registrado = int((utcnow() - timedelta(days=10)).timestamp() * 1000)
    client = FakeWallapopClient(
        pages=[[item("compartilhado", user_id="v1")]],
        sellers={"v1": {"id": "v1", "registrado_em_ms": registrado, "tipo": "normal", "raw": {}}},
        seller_stats={"v1": {"vendas": 0, "avaliacoes": 0, "denuncias": 0, "nota": 0.0, "raw": {}}},
    )

    run_baseline(sf, client, backlog_id, cfg)

    with sf() as s:
        assert s.query(Notification).one().status == "waiting_seller"
    from app.fila_vendedores import processar_fila_vendedores

    processar_fila_vendedores(sf, client)

    with sf() as s:
        alerta = (
            s.query(Notification).filter_by(listing_id="compartilhado", search_id=backlog_id).one()
        )
        assert "conta criada ha" in alerta.text
        assert "nenhuma venda" in alerta.text


def test_baseline_termina_sem_tocar_endpoint_de_vendedor_bloqueado(sf, cfg):
    class _BloqueiaPrimeiro(FakeWallapopClient):
        def user_profile(self, user_id):
            self.seller_calls.append(user_id)
            raise WallapopBlocked("HTTP 429")

    with sf() as s:
        search_id = make_search(s, baseline_done=False, notify_backlog=True).id
        s.commit()
    paginas = [[item("n1", user_id="v1"), item("n2", user_id="v2")], [item("fim", user_id="v3")]]

    client = _BloqueiaPrimeiro(pages=paginas)
    run_baseline(sf, client, search_id, cfg)
    with sf() as s:
        search = s.get(Search, search_id)
        assert search.baseline_done is True
        assert search.full_sweep_cursor is None
    assert client.seller_calls == []
    assert len(client.search_calls) == 2


def test_baseline_sensor_enfileira_elegivel_ja_persistido_por_alerta(sf, cfg):
    with sf() as s:
        alerta_id = make_search(
            s,
            name="alerta",
            baseline_done=False,
            notify_enabled=True,
        ).id
        sensor_id = make_search(
            s,
            name="sensor",
            baseline_done=False,
            notify_enabled=False,
        ).id
        s.commit()
    pagina = [[item("compartilhado", shipping=True)]]

    run_baseline(sf, FakeWallapopClient(pages=pagina), alerta_id, cfg)
    run_baseline(sf, FakeWallapopClient(pages=pagina), sensor_id, cfg)

    with sf() as s:
        analises = s.query(Analysis).filter_by(listing_id="compartilhado").all()
        assert [(a.trigger, a.status) for a in analises] == [("sensor_baseline", "pending")]
        assert s.query(Notification).count() == 0


def test_baseline_sensor_marca_transicao_de_envio_como_sensor(sf, cfg):
    with sf() as s:
        alerta_id = make_search(
            s,
            name="alerta",
            baseline_done=False,
            notify_enabled=True,
        ).id
        sensor_id = make_search(
            s,
            name="sensor",
            baseline_done=False,
            notify_enabled=False,
        ).id
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", shipping=False)]]), alerta_id, cfg)
    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", shipping=True)]]), sensor_id, cfg)
    with sf() as s:
        assert s.query(Analysis).one().trigger == "sensor_baseline"


def test_baseline_sensor_marca_ressurreicao_como_sensor(sf, cfg):
    with sf() as s:
        alerta_id = make_search(
            s,
            name="alerta",
            baseline_done=False,
            notify_enabled=True,
        ).id
        sensor_id = make_search(
            s,
            name="sensor",
            baseline_done=False,
            notify_enabled=False,
        ).id
        s.commit()
    pagina = [[item("alvo", shipping=True)]]
    run_baseline(sf, FakeWallapopClient(pages=pagina), alerta_id, cfg)
    with sf() as s:
        s.get(Listing, "alvo").status = "gone"
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=pagina), sensor_id, cfg)
    with sf() as s:
        assert s.query(Analysis).one().trigger == "sensor_baseline"


def test_analise_da_baseline_sensor_nao_alerta_busca_ja_vinculada(sf, cfg):
    with sf() as s:
        alerta_id = make_search(
            s,
            name="alerta",
            profile_key="iphone",
            baseline_done=False,
            notify_enabled=True,
        ).id
        sensor_id = make_search(
            s,
            name="sensor",
            profile_key="iphone",
            baseline_done=False,
            notify_enabled=False,
        ).id
        s.commit()
    pagina = [[item("compartilhado", shipping=True)]]
    run_baseline(sf, FakeWallapopClient(pages=pagina), alerta_id, cfg)
    run_baseline(sf, FakeWallapopClient(pages=pagina), sensor_id, cfg)
    with sf() as s:
        s.get(Listing, "compartilhado").detail_fetched = True
        s.commit()

    process_pending(
        sf,
        FakePool([[extraido("compartilhado")]]),
        cfg,
        pontuar=nota_fixa(95),
    )

    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id="compartilhado").one()
        assert (analysis.status, analysis.score) == ("done", 95)
        assert s.query(Notification).count() == 0


def test_sensor_processado_antes_nao_alerta_baseline_de_alerta_posterior(sf, cfg):
    with sf() as s:
        sensor_id = make_search(
            s,
            name="sensor",
            profile_key="iphone",
            baseline_done=False,
            notify_enabled=False,
        ).id
        alerta_id = make_search(
            s,
            name="alerta",
            profile_key="iphone",
            baseline_done=False,
            notify_enabled=True,
        ).id
        s.commit()
    pagina = [[item("compartilhado", shipping=True)]]
    run_baseline(sf, FakeWallapopClient(pages=pagina), sensor_id, cfg)
    run_baseline(sf, FakeWallapopClient(pages=pagina), alerta_id, cfg)
    with sf() as s:
        s.get(Listing, "compartilhado").detail_fetched = True
        s.commit()

    process_pending(
        sf,
        FakePool([[extraido("compartilhado")]]),
        cfg,
        pontuar=nota_fixa(95),
    )

    with sf() as s:
        assert s.query(Analysis).one().status == "done"
        assert s.query(Notification).count() == 0


def test_vinculo_de_alerta_posterior_usa_analise_do_sensor_ao_repontuar(sf, cfg):
    with sf() as s:
        sensor_id = make_search(
            s,
            name="sensor",
            profile_key="iphone",
            baseline_done=False,
            notify_enabled=False,
        ).id
        s.commit()
    pagina = [[item("compartilhado", shipping=True)]]
    run_baseline(sf, FakeWallapopClient(pages=pagina), sensor_id, cfg)
    with sf() as s:
        s.get(Listing, "compartilhado").detail_fetched = True
        s.commit()
    process_pending(
        sf,
        FakePool([[extraido("compartilhado")]]),
        cfg,
        pontuar=nota_fixa(None),
    )
    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id="compartilhado").one()
        analysis.ref_kind = "none"
        alerta_id = make_search(
            s,
            name="alerta posterior",
            profile_key="iphone",
            baseline_done=True,
            notify_enabled=True,
        ).id
        s.commit()

    run_incremental(sf, FakeWallapopClient(pages=pagina), alerta_id, cfg)
    repontuar_pendentes(
        sf,
        cfg,
        pontuar=nota_fixa(95),
    )

    with sf() as s:
        notification = s.query(Notification).one()
        assert notification.search_id == alerta_id
        assert notification.reason == "new"


def test_baseline_e_idempotente(sf, cfg):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1"), item("a2")]])
    run_baseline(sf, client, search_id, cfg)
    client2 = FakeWallapopClient(pages=[[item("a1"), item("a2")]])
    result = run_baseline(sf, client2, search_id, cfg)
    assert result.new == 0
    with sf() as s:
        assert s.query(Listing).count() == 2
        assert s.query(PricePoint).count() == 2  # preco igual nao duplica ponto


def test_baseline_de_alerta_nao_enfileira_quando_envio_vira_true(sf, cfg):
    with sf() as s:
        search_id = make_search(s, baseline_done=False, notify_enabled=True).id
        s.commit()

    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", shipping=False)]]), search_id, cfg)
    with sf() as s:
        s.get(Listing, "alvo").status = "gone"
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", shipping=True)]]), search_id, cfg)

    with sf() as s:
        assert s.get(Listing, "alvo").shipping is True
        assert s.query(Analysis).filter_by(listing_id="alvo").count() == 0


def test_baseline_respeita_max_pages(sf, cfg):
    small = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")], [item("a2")]])
    result = run_baseline(sf, client, search_id, small)
    assert result.pages == 1
    assert result.completed is False


def test_upsert_registra_mudanca_de_preco_e_reaparecimento(sf):
    with sf() as s:
        search = make_search(s)
        upsert_listing(s, search, item("z1", price=300.0))
        s.commit()
        listing, created, prev, vinculo_novo = upsert_listing(s, search, item("z1", price=250.0))
        assert (created, prev, vinculo_novo) == (False, 300.0, False)
        assert listing.price == 250.0
        listing.status = "gone"
        s.flush()
        listing, _, _, _ = upsert_listing(s, search, item("z1", price=250.0))
        assert listing.status == "active"
        s.commit()
        assert s.query(PricePoint).filter_by(listing_id="z1").count() == 2


def test_upsert_detecta_queda_de_um_centavo(sf):
    with sf() as s:
        search = make_search(s)
        upsert_listing(s, search, item("c1", price=250.0))
        s.commit()
        listing, created, prev, _vinculo = upsert_listing(s, search, item("c1", price=249.99))
        assert (created, prev) == (False, 250.0)
        assert listing.price == 249.99
        s.commit()
        assert s.query(PricePoint).filter_by(listing_id="c1").count() == 2


def test_heartbeat_bate_a_cada_pagina(sf, cfg):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("a")], [item("b")]])
    batidas = []
    run_baseline(sf, client, search_id, cfg, heartbeat=lambda: batidas.append(1))
    assert len(batidas) == 2


def test_baseline_truncada_nao_se_declara_pronta(sf, cfg):
    """Baseline que fecha na metade entrega o resto do acervo a completa como
    anuncio NOVO, e o acervo velho vira enxurrada de alerta: e exatamente o
    que a baseline silenciosa existe para evitar."""
    uma_pagina = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    paginas = [[item("a")], [item("b")]]
    result = run_baseline(sf, FakeWallapopClient(pages=paginas), search_id, uma_pagina)
    assert result.completed is False
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.baseline_done is False
        assert busca.full_sweep_cursor is not None


def test_baseline_retoma_do_cursor_e_so_ai_fecha(sf, cfg):
    uma_pagina = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    paginas = [[item("a")], [item("b")]]
    run_baseline(sf, FakeWallapopClient(pages=paginas), search_id, uma_pagina)
    segunda = FakeWallapopClient(pages=paginas)
    result = run_baseline(sf, segunda, search_id, uma_pagina)
    assert [c["next_page"] for c in segunda.search_calls] == ["1"]
    assert result.completed is True
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.baseline_done is True
        assert busca.full_sweep_cursor is None
        assert s.get(Listing, "b") is not None


# --- a trava do envio e da BUSCA, nao global (migracao 018) ------------------


class TestExigeEnvio:
    """Busca de carro precisa analisar anuncio SEM envio.

    Medido em producao em 02/09/2026: a busca sensor de BMW rodou dias, ligou
    171 anuncios e produziu ZERO analises, porque `enfileirar_analise` exigia
    `shipping is True` para TODO mundo e nenhum carro tem envio no Wallapop.
    Sem analise nao ha chave nem nota, e o portao devolve "sem busca, anuncio
    ou analise" — a busca coletava para o vazio, sem erro e sem log.
    """

    def test_sem_envio_continua_barrado_na_busca_que_exige(self, sf):
        """O padrao nao mudou: eletronico sem envio segue fora da fila."""
        from app.sweeps import enfileirar_analise

        with sf() as s:
            busca = make_search(s)  # exige_envio=True por padrao
            listing = make_listing(s, busca, title="iPhone 13 mini 128GB", shipping=False)
            assert enfileirar_analise(s, listing, "new") is None

    def test_busca_que_dispensa_envio_analisa_o_anuncio(self, sf):
        """A busca de carro resgata o anuncio que a trava global calava."""
        from app.sweeps import enfileirar_analise

        with sf() as s:
            busca = make_search(s, profile_key="generico")
            busca.exige_envio = False
            listing = make_listing(s, busca, title="BMW Serie 1 118d 2017", shipping=False)
            analysis = enfileirar_analise(s, listing, "new")
            assert analysis is not None
            assert analysis.status == "pending"

    def test_basta_UMA_busca_dispensar(self, sf):
        """Anuncio coberto por duas buscas: a permissiva vence.

        A pergunta e "alguem esta esperando por ele", e nao "o que ele e" —
        por isso vale qualquer busca ligada, e nao a primeira (ao contrario de
        `profile_key_do_anuncio`).
        """
        from app.models import ListingSearch
        from app.sweeps import enfileirar_analise

        with sf() as s:
            exigente = make_search(s, name="exigente")
            permissiva = make_search(s, name="permissiva", profile_key="generico")
            permissiva.exige_envio = False
            listing = make_listing(s, exigente, title="BMW Serie 1 118d 2017", shipping=False)
            s.add(ListingSearch(listing_id=listing.id, search_id=permissiva.id))
            s.flush()
            assert enfileirar_analise(s, listing, "new") is not None

    def test_com_envio_nao_depende_de_busca_nenhuma(self, sf):
        """Quem tem envio entra pela porta de sempre, sem consultar buscas."""
        from app.sweeps import enfileirar_analise

        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, title="iPhone 13 mini 128GB", shipping=True)
            assert enfileirar_analise(s, listing, "new") is not None
