"""Realerta em queda de preco (T1.16), porte de reaberturas.py da OLX.

`_price_drop_action` e a maquina de estados pura (sem banco); `handle_price_drop`
e a orquestracao: repontua de graca (score_analysis, sem IA) e reabre o
alerta reutilizando a MESMA linha de Notification por par (anuncio, busca),
nunca duplicando (indice unico da migracao 007).
"""
from app.ai.analyze import _price_drop_action, handle_price_drop
from app.db import utcnow
from app.models import Analysis, Notification
from tests.factories import make_listing, make_search
from tests.fakes import nota_fixa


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
                              status="sent", attempts=0)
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
        assert n.price_at == 80.0
        assert n.reason == "price_drop"
        assert "PRECO CAIU" in n.text
        assert "100€ para 80€" in n.text or "100" in n.text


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
