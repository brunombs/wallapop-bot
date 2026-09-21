"""Realerta em queda de preco (T1.16), porte de reaberturas.py da OLX.

`_price_drop_action` e a maquina de estados pura (sem banco); `handle_price_drop`
e a orquestracao: repontua de graca (score_analysis, sem IA) e reabre o
alerta reutilizando a MESMA linha de Notification por par (anuncio, busca),
nunca duplicando (indice unico da migracao 007).
"""
from datetime import timedelta

from app.ai.analyze import _price_drop_action, handle_price_drop
from app.ai.score import SCORE_VERSION
from app.db import utcnow
from app.models import Analysis, Listing, Notification, Search
from app.sweeps import run_baseline, run_full_sweep
from app.telegram import enqueue_alert
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, item, nota_fixa


# --- _price_drop_action: maquina de estados pura ----------------------------

def test_status_none_enqueue():
    assert _price_drop_action(None, 50.0, 10.0, False) == "enqueue"


def test_status_failed_reopen():
    assert _price_drop_action("failed", 1.0, 10.0, False) == "reopen"


def test_status_sent_acima_do_limiar_realert():
    assert _price_drop_action("sent", 10.0, 10.0, False) == "realert"
    assert _price_drop_action("sent", 15.0, 10.0, False) == "realert"


def test_status_sent_abaixo_do_limiar_skip():
    assert _price_drop_action("sent", 9.9, 10.0, False) == "skip"


def test_status_pending_skip():
    assert _price_drop_action("pending", 50.0, 10.0, False) == "skip"


def test_descartado_manual_nunca_reabre_qualquer_que_seja_o_status():
    """Veredito humano e final: nenhuma queda de preco o revoga."""
    for status in (None, "pending", "sent", "failed"):
        assert _price_drop_action(status, 90.0, 10.0, True) == "skip"


# --- handle_price_drop: orquestracao com banco ------------------------------

def _analise_pronta(listing, **kw) -> Analysis:
    dados = dict(listing_id=listing.id, trigger="new", status="done",
                is_product=True, score=80, deal_confirmed=True,
                confirm_reason="ja confirmado", confirm_model="m1",
                confirmed_at=utcnow(), profile_key="iphone")
    dados.update(kw)
    return Analysis(**dados)


def test_sem_analise_pronta_devolve_none_e_nao_mexe_em_nada(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10)
        listing = make_listing(s, search, price=90.0)
        s.flush()
        resultado = handle_price_drop(s, cfg, listing, 100.0,
                                      pontuar=nota_fixa(85))
        assert resultado is None
        assert s.query(Notification).count() == 0


def test_queda_invalida_selo_e_repontua_de_graca(sf, cfg):
    """`deal_confirmed` some (porte literal), e o score novo vem do
    `pontuar` injetado (a estatistica de verdade nao entra neste teste)."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10)
        listing = make_listing(s, search, price=98.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        # queda de 2%, bem abaixo do limiar de realerta (10%)
        handle_price_drop(s, cfg, listing, 100.0, pontuar=nota_fixa(85))
        s.commit()
    with sf() as s:
        a = s.query(Analysis).one()
        assert (a.deal_confirmed, a.confirm_reason, a.confirm_model,
                a.confirmed_at) == (None, None, None, None)
        assert a.score == 85  # repontuado de graca


def test_queda_apaga_a_PROSA_do_juiz_junto_com_o_selo(sf, cfg):
    """Preco novo, negocio novo: a frase e as red flags do juiz caem tambem.

    Este e o caminho que produzia a mensagem contraditoria em producao: o
    anuncio ja fora confirmado num preco anterior, o preco caiu, o juiz nao
    estava disponivel para reler, e o alerta saia mostrando o `verdict` e os
    `risk_flags` daquela leitura antiga LOGO ACIMA do `AVISO_SEM_JUIZ`. O
    leitor via prosa assinada por um juiz e, embaixo, o aviso de que juiz
    nenhum leu o anuncio.
    """
    with sf() as s:
        search = make_search(s, price_drop_pct=10)
        listing = make_listing(s, search, price=98.0)
        analysis = _analise_pronta(
            listing,
            verdict="iPhone 13 mini impecavel, com caixa e fatura",
            risk_flags='["vendedor_pide_envio_previo_acuerdo"]')
        s.add(analysis)
        s.flush()
        handle_price_drop(s, cfg, listing, 100.0, pontuar=nota_fixa(85))
        s.commit()
    with sf() as s:
        a = s.query(Analysis).one()
        assert a.deal_confirmed is None
        assert a.verdict == ""
        assert a.risk_flags == "[]"


def test_queda_de_preco_alerta_abaixo_do_teto_sem_mediana(sf, cfg):
    """Preço caiu para dentro do teto e não há mediana: hoje `handle_price_drop`
    devolve 0 antes de qualquer portão, e o realerta nunca sai.

    `pontuar=nota_fixa(None)` é o cenário inteiro: o alvo novo, sem os 5
    comparáveis, tem score None por construção e mesmo assim está a 100€ num
    teto de 120€.
    """
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70, teto_eur=120)
        listing = make_listing(s, search, price=100.0)
        s.add(_analise_pronta(listing, score=None,
                              variant_key="iphone_12_pro_128"))
        s.flush()
        assert handle_price_drop(s, cfg, listing, 200.0,
                                 pontuar=nota_fixa(None)) == 1
        assert s.query(Notification).count() == 1


def test_queda_abaixo_do_limiar_repontua_sem_mensagem(sf, cfg):
    """Par ja tinha sido AVISADO (status=sent): queda pequena repontua, mas
    nao reenvia (a linha existente fica intocada)."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=98.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(listing_id=listing.id, search_id=search.id,
                              chat_id=search.chat_id, reason="new",
                              text="texto antigo", score=80, price_at=100.0,
                              status="sent")
        s.add(antiga)
        s.flush()
        antiga_id = antiga.id
        contagem = handle_price_drop(s, cfg, listing, 100.0,
                                     pontuar=nota_fixa(85))
        s.commit()
        assert contagem == 0
    with sf() as s:
        assert s.query(Analysis).one().score == 85  # repontuado
        n = s.query(Notification).one()
        assert n.id == antiga_id
        assert (n.status, n.text, n.price_at) == ("sent", "texto antigo", 100.0)


def test_realerta_reusa_a_mesma_linha_nao_duplica(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(listing_id=listing.id, search_id=search.id,
                              chat_id=search.chat_id, reason="new",
                              text="texto antigo", score=80, price_at=100.0,
                              status="sent", attempts=0,
                              telegram_message_id=901)
        s.add(antiga)
        s.flush()
        antiga_id = antiga.id
        # queda de 20%, acima do limiar de 10%
        contagem = handle_price_drop(s, cfg, listing, 100.0,
                                     pontuar=nota_fixa(90))
        s.commit()
        assert contagem == 1
    with sf() as s:
        assert s.query(Notification).count() == 1  # nunca duplica
        n = s.query(Notification).one()
        assert n.id == antiga_id  # MESMA linha
        assert n.status == "pending"
        assert n.telegram_message_id is None
        assert n.price_at == 80.0
        assert n.reason == "price_drop"
        assert "PRECO CAIU" in n.text
        assert "100€ para 80€" in n.text or "100" in n.text


def test_realerta_nao_apaga_id_de_entrega_incerta_para_auditoria(sf):
    """Uma reabertura nao pode apagar a unica prova de entrega ambigua."""
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.add(Notification(
            listing_id=listing.id, search_id=search.id, chat_id=search.chat_id,
            reason="new", text="entrega incerta", price_at=100.0,
            status="delivery_unknown", telegram_message_id=902))
        s.flush()

        enqueue_alert(s, listing, analysis, "price_drop", search, realert=True)
        s.commit()

    with sf() as s:
        notification = s.query(Notification).one()
        assert (notification.status, notification.telegram_message_id,
                notification.text) == ("delivery_unknown", 902, "entrega incerta")


def test_queda_de_preco_passa_pelo_juiz_antes_de_realertar(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id=search.chat_id, reason="new",
                           text="texto antigo", score=80, price_at=100.0,
                           status="sent"))
        s.flush()
        pool = FakePool([[{"id": listing.id, "confirmado": False,
                          "motivo": "preco novo exige veto"}]])

        assert handle_price_drop(
            s, cfg, listing, 100.0, pontuar=nota_fixa(90), pool=pool) == 0
        s.commit()

    with sf() as s:
        assert s.query(Analysis).one().deal_confirmed is False
        notification = s.query(Notification).one()
        assert (notification.status, notification.text) == (
            "sent", "texto antigo")


def test_enqueue_quando_par_nunca_foi_notificado(sf, cfg):
    """Par sem linha nenhuma: a queda destrava o alerta normal (sem cabecalho
    de realerta, porque ninguem tinha recebido o anuncio ainda)."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing, deal_confirmed=None,
                                   confirm_reason=None, confirm_model=None,
                                   confirmed_at=None)
        s.add(analysis)
        s.flush()
        # queda de 1%, mas o "enqueue" nao exige limiar nenhum
        contagem = handle_price_drop(s, cfg, listing, 80.8,
                                     pontuar=nota_fixa(90))
        s.commit()
        assert contagem == 1
    with sf() as s:
        n = s.query(Notification).one()
        assert n.reason == "new"
        assert n.status == "pending"
        assert "PRECO CAIU" not in n.text


def test_failed_reabre_a_mesma_linha_mesmo_com_queda_pequena(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=99.0)
        analysis = _analise_pronta(listing, deal_confirmed=None)
        s.add(analysis)
        s.flush()
        antiga = Notification(listing_id=listing.id, search_id=search.id,
                              chat_id=search.chat_id, reason="new",
                              text="texto antigo", score=80, price_at=100.0,
                              status="failed", attempts=5, error="timeout")
        s.add(antiga)
        s.flush()
        antiga_id = antiga.id
        # queda de 1%, bem abaixo do limiar (10%): "reopen" nao exige limiar
        contagem = handle_price_drop(s, cfg, listing, 100.0,
                                     pontuar=nota_fixa(85))
        s.commit()
        assert contagem == 1
    with sf() as s:
        assert s.query(Notification).count() == 1
        n = s.query(Notification).one()
        assert n.id == antiga_id
        assert n.status == "pending"
        assert n.attempts == 0
        assert n.error is None
        assert "PRECO CAIU" not in n.text  # reopen nao e realert


def test_descartado_manual_nao_reabre_mas_ainda_repontua(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=50.0, discarded=True)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(listing_id=listing.id, search_id=search.id,
                              chat_id=search.chat_id, reason="new",
                              text="texto antigo", score=80, price_at=100.0,
                              status="sent")
        s.add(antiga)
        s.flush()
        contagem = handle_price_drop(s, cfg, listing, 100.0,
                                     pontuar=nota_fixa(95))
        s.commit()
        assert contagem == 0
    with sf() as s:
        n = s.query(Notification).one()
        assert (n.status, n.text) == ("sent", "texto antigo")  # nunca reabre
        # mas a repontuacao de graca aconteceu (selo invalidado, score novo)
        a = s.query(Analysis).one()
        assert a.deal_confirmed is None
        assert a.score == 95


def test_queda_fatiada_realerta_contra_o_preco_do_ultimo_envio(sf, cfg):
    """Rebaixa gradual: -6%, -6%, e nenhum passo cruza os 10% (T1.22, F6).

    A regua certa e o preco do ULTIMO ENVIO daquele par, que a propria linha de
    Notification guarda em `price_at`: o dono ja viu o anuncio a 100 e o que
    importa para ele e quanto caiu DESDE ENTAO, nao desde ontem.
    """
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=94.0)
        s.add(_analise_pronta(listing))
        s.flush()
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id=search.chat_id, reason="new",
                           text="texto antigo", score=80, price_at=100.0,
                           status="sent"))
        s.flush()
        # primeira fatia: -6% sobre 100, ninguem e incomodado
        assert handle_price_drop(s, cfg, listing, 100.0,
                                 pontuar=nota_fixa(85)) == 0
        # segunda fatia: -6.4% sobre 94, mas -12% sobre o preco ALERTADO
        # O adaptador fecha a sessao antes da rede; recarrega para nova coleta.
        listing = s.get(Listing, listing.id)
        listing.price = 88.0
        assert handle_price_drop(s, cfg, listing, 94.0,
                                 pontuar=nota_fixa(85)) == 1
        s.commit()
    with sf() as s:
        n = s.query(Notification).one()
        assert (n.status, n.reason, n.price_at) == ("pending", "price_drop", 88.0)
        assert "PRECO CAIU" in n.text


def test_preco_que_subiu_desde_o_envio_nao_realerta(sf, cfg):
    """A regua do par tambem protege o outro lado: o vendedor que subiu para
    200 e depois "baixou" para 150 nao merece realerta de quem viu 100."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=150.0)
        s.add(_analise_pronta(listing))
        s.flush()
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id=search.chat_id, reason="new",
                           text="texto antigo", score=80, price_at=100.0,
                           status="sent"))
        s.flush()
        assert handle_price_drop(s, cfg, listing, 200.0,
                                 pontuar=nota_fixa(85)) == 0
        s.commit()
    with sf() as s:
        assert s.query(Notification).one().text == "texto antigo"


def test_sensor_nunca_realerta(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70,
                             notify_enabled=False)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing, deal_confirmed=None)
        s.add(analysis)
        s.flush()
        contagem = handle_price_drop(s, cfg, listing, 100.0,
                                     pontuar=nota_fixa(95))
        s.commit()
        assert contagem == 0
    with sf() as s:
        assert s.query(Notification).count() == 0
        assert s.query(Analysis).one().score == 95  # sensor repontua normal


def test_score_none_apos_repontuar_nao_notifica_nem_quebra(sf, cfg):
    def pontuar_ambiguo(_session, _cfg, _listing, analysis):
        analysis.score = None

    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        antiga = Notification(listing_id=listing.id, search_id=search.id,
                              chat_id=search.chat_id, reason="new",
                              text="texto antigo", score=80, price_at=100.0,
                              status="sent")
        s.add(antiga)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        contagem = handle_price_drop(s, cfg, listing, 100.0,
                                     pontuar=pontuar_ambiguo)
        s.commit()
        assert contagem == 0
    with sf() as s:
        n = s.query(Notification).one()
        assert n.text == "texto antigo"  # intocada


# --- integracao ponta a ponta, com o scorer de VERDADE (sem pontuar) --------

def test_run_full_sweep_realerta_com_scorer_real(sf, cfg):
    """`run_full_sweep` -> `handle_price_drop` -> `score_analysis` real, sem
    nenhum `pontuar` injetado: prova que a nota que sai do realerta vem da
    estatistica de verdade (mediana dos comparaveis), nao de um duble.

    Reusa o mesmo ponto de curva que
    `test_score.py::TestScoreAnalysis::test_fim_a_fim_pontua_e_carimba_a_versao`
    ja confere (mediana 400€, desconto de 20% -> score 84), so que aqui a
    queda de preco E o gatilho: 400€ na baseline, 320€ na varredura completa
    (20% de queda, acima do limiar de 10% da busca).
    """
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70,
                             baseline_done=False)
        search_id = search.id
        s.commit()

    # baseline: o alvo entra a 400€, sem desconto nenhum ainda
    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", price=400.0)]]),
                search_id, cfg)

    with sf() as s:
        search = s.get(Search, search_id)
        # 5 comparaveis DE VERDADE, ja analisados, com a mesma variante: a
        # mediana real fica em 400€.
        for i, preco in enumerate([380.0, 400.0, 400.0, 420.0, 400.0]):
            quando = utcnow() - timedelta(days=i + 1)
            comp = make_listing(s, search, price=preco, first_seen_at=quando,
                                last_seen_at=quando)
            s.add(Analysis(listing_id=comp.id, trigger="new", status="done",
                           profile_key="iphone", is_product=True,
                           variant_key="iphone_13_pro_128", condition="bom",
                           confidence=1.0))
        # o retrato do alvo, ja com selo premium (a queda vai derrubar)
        alvo = Analysis(listing_id="alvo", trigger="new", status="done",
                        profile_key="iphone", is_product=True,
                        variant_key="iphone_13_pro_128", condition="bom",
                        confidence=1.0, deal_confirmed=True,
                        confirm_reason="ja confirmado antes")
        s.add(alvo)
        # notificacao ja enviada no preco antigo: e ela que o realerta reusa
        s.add(Notification(listing_id="alvo", search_id=search_id,
                           chat_id=search.chat_id, reason="new",
                           text="texto antigo", score=70, price_at=400.0,
                           status="sent"))
        s.commit()
        alvo_id = alvo.id

    # queda de 20% (400 -> 320), acima do limiar de 10% da busca
    client = FakeWallapopClient(pages=[[item("alvo", price=320.0)]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.drops == 1

    with sf() as s:
        analysis = s.get(Analysis, alvo_id)
        # o scorer de VERDADE rodou: mediana 400, alvo a 320 -> 20% de
        # desconto, o mesmo ponto de curva que test_score.py ja confere
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84
        assert analysis.score_version == SCORE_VERSION
        assert analysis.deal_confirmed is None  # selo caiu de verdade

        assert s.query(Notification).filter_by(listing_id="alvo").count() == 1
        n = s.query(Notification).filter_by(
            listing_id="alvo", search_id=search_id).one()
        assert n.status == "waiting_seller"
        assert n.reason == "price_drop"
        assert "PRECO CAIU" in n.text
        assert n.price_at == 320.0
        assert n.score == 84
