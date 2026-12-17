import json
import logging
from contextlib import contextmanager

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.centro import Centro
from app.models import Analysis, Notification, PricePoint
from app.settings_store import get_setting, set_setting
from app.telegram import (
    CommandPoller,
    TelegramSender,
    build_status_text,
    enqueue_alert,
    notify_ops,
    render_alert,
    send_test,
)
from tests.factories import make_listing, make_search


class _R:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None):
        self.calls.append({"url": url, "json": json})
        return self.responses.pop(0)


def _analysis(listing, score=85, defects=None, **kw):
    # Defects come from the raw LLM payload (`extracted`), and the price reference
    # from the analysis that produced the score.
    dados = dict(
        ref_price=285.0,
        discount_pct=0.2982,
        ref_count=41,
        ref_kind="exact",
        variant_key="iphone_13_pro_128",
        profile_key="iphone",
        condition="Bom estado",
    )
    dados.update(kw)
    return Analysis(
        listing_id=listing.id,
        trigger="new",
        score=score,
        extracted=json.dumps({"defects": defects or []}),
        **dados,
    )


def test_alerta_completo_traz_nota_e_escapa_o_titulo(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, title="iPhone <13> Pro", price=200.0)
        text = render_alert(listing, _analysis(listing, defects=["bateria 84%"]), "new", search)
    assert "85/100" in text
    assert "iPhone &lt;13&gt; Pro" in text
    assert "200€" in text and "30% abaixo do preço de comparação (285€)" in text
    assert "iPhone 13 Pro 128GB" in text and "amostra" not in text
    assert "bateria 84%" in text


def test_render_alert_sem_mediana_so_mostra_o_preco(sf):
    # no reference (none/carona/ambiguous): the alert invents none
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0)
        text = render_alert(
            listing,
            _analysis(listing, ref_price=None, discount_pct=None, ref_kind="none"),
            "new",
            search,
        )
    assert "200€" in text and "mediana" not in text


def test_render_alert_acima_da_mediana_nao_diz_abaixo(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=320.0)
        text = render_alert(
            listing, _analysis(listing, ref_price=285.0, discount_pct=-0.1228), "new", search
        )
    assert "12% acima" in text


def test_render_alert_usa_a_chave_grossa_quando_a_mediana_veio_dela(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0, title="Iphone pro 13")
        text = render_alert(
            listing,
            _analysis(listing, ref_kind="fallback", fallback_key="iphone_13_pro"),
            "new",
            search,
        )
    assert text.endswith("\niPhone 13 Pro")  # the coarse key label, without capacity


def test_aviso_enxuto_omite_o_que_nao_muda_a_decisao(sf):
    # the alert omits noise lines
    with sf() as s:
        search = make_search(s)
        search.teto_eur = 700
        listing = make_listing(
            s,
            search,
            price=697.0,
            shipping=True,
            city="Castellón de la Plana",
            views=0,
            favorites=0,
            attrs=json.dumps({"lat": 39.98, "lon": -0.05}),
        )
        analise = _analysis(listing, condition="unknown")
        text = render_alert(listing, analise, "new", search, centro=Centro("", 40.4168, -3.7038))
    for ruido in (
        "Cabe",
        "km",
        "unknown",
        "Estado",
        "envio",
        "Castell",
        "views",
        "favs",
        "Vendedor",
    ):
        assert ruido not in text, ruido


def test_aviso_traduz_o_estado_conhecido(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0)
        text = render_alert(listing, _analysis(listing, condition="excelente"), "new", search)
    assert "como novo" in text


def test_aviso_acima_do_teto_nao_diz_quanto_pedir(sf):
    # no negotiation suggestion line
    with sf() as s:
        search = make_search(s)
        search.teto_eur = 200
        listing = make_listing(s, search, price=220.0)
        text = render_alert(listing, _analysis(listing), "new", search)
    assert "Pedir" not in text


def test_aviso_de_iphone_com_traseira_trincada_diz_o_teto_reduzido(sf):
    with sf() as s:
        search = make_search(s)
        search.teto_eur = 550
        listing = make_listing(
            s, search, price=490.0, description="Defectos: cristal trasero agrietado"
        )
        analise = _analysis(listing)
        analise.profile_key = "iphone"
        text = render_alert(listing, analise, "new", search)
    assert "Traseira trincada: seu teto cai para 495€" in text


def test_render_alert_queda_mostra_os_dois_precos(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=240.0)
        text = render_alert(listing, _analysis(listing), "price_drop", search, prev_price=300.0)
    assert "300€ para 240€" in text


def test_enqueue_alert_grava_notification_com_preco_anterior(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=240.0)
        s.add(PricePoint(listing_id=listing.id, price=300.0))
        s.flush()
        s.add(PricePoint(listing_id=listing.id, price=240.0))
        s.flush()
        analysis = _analysis(listing)
        s.add(analysis)
        s.flush()
        enqueue_alert(s, listing, analysis, reason="price_drop", search=search)
        s.commit()
        n = s.query(Notification).one()
        assert n.chat_id == search.chat_id
        assert n.status == "pending"
        assert n.price_at == 240.0
        assert "300€ para 240€" in n.text


def test_notify_ops_exige_chat_configurado(sf):
    with sf() as s:
        assert notify_ops(s, "erro X") is False
        s.commit()
        assert s.query(Notification).count() == 0
        set_setting(s, "error_chat_id", "-100999")
        assert notify_ops(s, "erro X") is True
        s.commit()
        n = s.query(Notification).one()
        assert (n.chat_id, n.reason) == ("-100999", "ops")


def test_mensagem_de_teste_devolve_sucesso_ou_o_erro_do_telegram():
    ok, _msg = send_test("t", "c", http=FakeHttp([_R({"ok": True})]))
    assert ok is True
    ok, msg = send_test(
        "t", "c", http=FakeHttp([_R({"ok": False, "description": "chat not found"})])
    )
    assert ok is False and "chat not found" in msg


def _sender_setup(sf, notifications=1, photo=True):
    with sf() as s:
        set_setting(s, "telegram_token", "tok")
        search = make_search(s)
        for _ in range(notifications):
            listing = make_listing(s, search, image_url="https://cdn/x.jpg" if photo else None)
            s.add(
                Notification(
                    listing_id=listing.id,
                    chat_id="-100",
                    reason="new",
                    text="alerta",
                    photo_url=listing.image_url,
                    score=80,
                )
            )
        s.commit()


def test_sender_envia_foto_e_marca_sent(sf):
    _sender_setup(sf)
    sender = TelegramSender(sf, http=FakeHttp([_R({"ok": True})]), sleep=lambda _s: None)
    assert sender.step() == 1
    with sf() as s:
        n = s.query(Notification).one()
        assert n.status == "sent" and n.sent_at is not None
    assert "sendPhoto" in sender._http.calls[0]["url"]


def test_sender_registra_transicao_correlacionada_sem_token(sf, caplog):
    """The log ties the send to the stored id without leaking the token."""
    _sender_setup(sf, photo=False)
    with sf() as s:
        set_setting(s, "telegram_token", "token-ultra-secreto")
        notification_id = s.query(Notification).one().id
        s.commit()
    sender = TelegramSender(
        sf, http=FakeHttp([_R({"ok": True, "result": {"message_id": 777}})]), sleep=lambda _s: None
    )

    with caplog.at_level(logging.INFO, logger="app.telegram"):
        assert sender.step() == 1

    assert (
        f"notification_id={notification_id} status=sent seller_result=None telegram_message_id=777"
    ) in caplog.text
    assert "token-ultra-secreto" not in caplog.text


def test_sender_fallback_para_texto_quando_foto_falha(sf):
    _sender_setup(sf)
    http = FakeHttp([_R({"ok": False, "description": "PHOTO_INVALID"}), _R({"ok": True})])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)
    assert sender.step() == 1
    assert "sendMessage" in http.calls[1]["url"]


def test_sender_respeita_retry_after_e_preserva_fila(sf):
    _sender_setup(sf, photo=False)
    http = FakeHttp([_R({"ok": False, "parameters": {"retry_after": 9}})])
    slept = []
    sender = TelegramSender(sf, http=http, sleep=slept.append)
    sender.step()
    assert 9.0 in slept
    with sf() as s:
        assert s.query(Notification).one().status == "pending"


def test_http_ok_com_commit_bloqueado_nao_repete_post(sf, monkeypatch):
    _sender_setup(sf, photo=False)
    http = FakeHttp([_R({"ok": True, "result": {"message_id": 321}})])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)
    original = sender._commit_sent_once
    attempts = 0

    def locked_once(notification_id, message_id):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("update", {}, Exception("database is locked"))
        return original(notification_id, message_id)

    monkeypatch.setattr(sender, "_commit_sent_once", locked_once)
    assert sender.step() == 1
    assert sender.step() == 0
    assert len(http.calls) == 1
    with sf() as s:
        row = s.query(Notification).one()
        assert row.status == "sent"
        assert row.telegram_message_id == 321


def test_delivery_unknown_nao_e_selecionado_automaticamente(sf):
    _sender_setup(sf)
    http = FakeHttp([_R({"ok": True})])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)
    with sf() as s:
        s.query(Notification).one().status = "delivery_unknown"
        s.commit()
    assert sender.step() == 0
    assert http.calls == []


def test_commit_esgotado_tenta_so_persistencia_no_proximo_step(sf, monkeypatch):
    _sender_setup(sf)
    http = FakeHttp([_R({"ok": True, "result": {"message_id": 321}})])
    sleeps = []
    sender = TelegramSender(sf, http=http, sleep=sleeps.append)
    original = sender._commit_sent_once

    def locked(notification_id, message_id):
        raise OperationalError("update", {}, Exception("database is locked"))

    monkeypatch.setattr(sender, "_commit_sent_once", locked)
    assert sender.step() == 1
    assert sleeps == [0.05, 0.1, 0.2, 0.4, 0.8, 3.0]
    with sf() as s:
        assert s.query(Notification).one().status == "sending"
    monkeypatch.setattr(sender, "_commit_sent_once", original)
    assert sender.step() == 0
    assert len(http.calls) == 1
    with sf() as s:
        row = s.query(Notification).one()
        assert row.status == "sent"
        assert row.telegram_message_id == 321
        assert row.sent_at is not None


@pytest.mark.parametrize(
    "failure, status",
    [
        (httpx.ConnectError("connection refused"), "pending"),
        (httpx.PoolTimeout("pool unavailable"), "pending"),
        (httpx.ReadTimeout("timeout"), "delivery_unknown"),
        (httpx.WriteError("write interrupted"), "delivery_unknown"),
    ],
)
def test_sender_classifica_falha_de_transporte(sf, failure, status):
    _sender_setup(sf)

    class BrokenHttp(FakeHttp):
        def post(self, url, json=None):
            self.calls.append({"url": url, "json": json})
            raise failure

    http = BrokenHttp([])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)
    assert sender.step() == 0
    with sf() as s:
        row = s.query(Notification).one()
        assert row.status == status
        assert row.attempts == 1
        assert row.error
    assert len(http.calls) == 1
    if status == "delivery_unknown":
        assert sender.step() == 0
        assert len(http.calls) == 1


@pytest.mark.parametrize("payload", [None, [], {}, {"ok": "true"}, "invalid-json"])
def test_resposta_ilegivel_nao_faz_fallback_nem_reenvia(sf, payload):
    _sender_setup(sf)

    class BadResponse(_R):
        def json(self):
            if payload == "invalid-json":
                raise ValueError("invalid json")
            return payload

    http = FakeHttp([BadResponse(payload)])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)
    assert sender.step() == 0
    assert sender.step() == 0
    assert len(http.calls) == 1
    with sf() as s:
        assert s.query(Notification).one().status == "delivery_unknown"


def test_reserva_persistida_e_sessao_fechada_antes_do_http(sf):
    _sender_setup(sf)
    active = 0

    @contextmanager
    def tracked_sf():
        nonlocal active
        with sf() as s:
            active += 1
            try:
                yield s
            finally:
                active -= 1

    class CheckingHttp(FakeHttp):
        def post(self, url, json=None):
            assert active == 0
            with sf() as s:
                assert s.query(Notification).one().status == "sending"
            return super().post(url, json=json)

    sender = TelegramSender(
        tracked_sf, http=CheckingHttp([_R({"ok": True})]), sleep=lambda _s: None
    )
    assert sender.step() == 1


def test_run_recupera_so_envios_interrompidos_uma_vez(sf, monkeypatch):
    from app.telegram import recover_interrupted_deliveries

    with sf() as s:
        for status in ("sending", "pending", "sent", "delivery_unknown", "waiting_seller"):
            s.add(Notification(chat_id="-100", reason="ops", text=status, status=status))
        s.commit()
    assert recover_interrupted_deliveries(sf) == 1
    assert recover_interrupted_deliveries(sf) == 0
    with sf() as s:
        rows = {n.text: n for n in s.query(Notification).all()}
        assert rows["sending"].status == "delivery_unknown"
        assert rows["sending"].error == "processo reiniciado durante o envio"
        for status in ("pending", "sent", "delivery_unknown", "waiting_seller"):
            assert rows[status].status == status
        rows["sending"].status = "sending"
        s.commit()
    sender = TelegramSender(sf, http=FakeHttp([]), sleep=lambda _s: None)
    monkeypatch.setattr(sender.stop_event, "wait", lambda _seconds: True)
    sender.run()
    with sf() as s:
        assert s.query(Notification).filter_by(text="sending").one().status == "delivery_unknown"


def test_run_repete_recuperacao_bloqueada_antes_de_enviar(sf, monkeypatch):
    from app import telegram

    _sender_setup(sf, notifications=2, photo=False)
    with sf() as s:
        s.query(Notification).first().status = "sending"
        s.commit()
    http = FakeHttp([_R({"ok": True})])
    sender = TelegramSender(sf, http=http, sleep=lambda _seconds: None)
    recover = telegram.recover_interrupted_deliveries
    attempts = 0
    waits = []

    def recovery_locked_once(factory):
        nonlocal attempts
        attempts += 1
        assert http.calls == []
        if attempts == 1:
            raise OperationalError("update", {}, Exception("database is locked"))
        return recover(factory)

    def wait(seconds):
        waits.append(seconds)
        return sender.stop_event.is_set()

    step = sender.step

    def send_and_stop():
        step()
        sender.stop_event.set()

    monkeypatch.setattr(telegram, "recover_interrupted_deliveries", recovery_locked_once)
    monkeypatch.setattr(sender.stop_event, "wait", wait)
    monkeypatch.setattr(sender, "step", send_and_stop)
    sender.run()
    assert attempts == 2
    assert waits == [2.0, 2.0, 2.0]
    assert len(http.calls) == 1
    with sf() as s:
        assert [n.status for n in s.query(Notification).order_by(Notification.id)] == [
            "delivery_unknown",
            "sent",
        ]


def test_run_respeita_parada_durante_recuperacao_bloqueada(sf, monkeypatch):
    from app import telegram

    _sender_setup(sf, photo=False)
    http = FakeHttp([])
    sender = TelegramSender(sf, http=http, sleep=lambda _seconds: None)
    attempts = 0

    def recovery_locked(factory):
        nonlocal attempts
        attempts += 1
        sender.stop_event.set()
        raise OperationalError("update", {}, Exception("database is locked"))

    monkeypatch.setattr(telegram, "recover_interrupted_deliveries", recovery_locked)
    sender.run()
    assert attempts == 1
    assert http.calls == []
    with sf() as s:
        assert s.query(Notification).one().status == "pending"


def test_sender_erro_temporario_apos_limite_continua_na_fila(sf):
    _sender_setup(sf, photo=False)
    with sf() as s:
        s.query(Notification).one().attempts = 4
        s.commit()

    http = FakeHttp(
        [
            _R({"ok": False, "description": "HTTP 503 temporario"}),
            _R({"ok": True}),
        ]
    )
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)

    sender.step()
    with sf() as s:
        notification = s.query(Notification).one()
        assert notification.status == "pending"
        assert notification.attempts == 5

    assert sender.step() == 1
    with sf() as s:
        assert s.query(Notification).one().status == "sent"


@pytest.mark.parametrize(
    "description",
    [
        "Bad Request: chat not found",
        "Forbidden: bot was blocked by the user",
        "Forbidden: bot was kicked from the supergroup chat",
        "Forbidden: bot was removed from the group chat",
        "Forbidden: bot is deactivated",
        "Forbidden: user is deactivated",
        "Bad Request: group chat was deactivated",
    ],
)
def test_sender_falha_permanente_de_chat_nao_volta_para_fila(sf, description):
    """A dead chat is a terminal failure, never retried forever."""
    _sender_setup(sf, photo=False)
    sender = TelegramSender(
        sf, http=FakeHttp([_R({"ok": False, "description": description})]), sleep=lambda _s: None
    )

    assert sender.step() == 0

    with sf() as s:
        notification = s.query(Notification).one()
        assert notification.status == "failed"
        assert notification.error == description


def test_sender_sem_token_nao_faz_nada(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search)
        s.add(Notification(listing_id=listing.id, chat_id="-1", reason="new", text="x"))
        s.commit()
    sender = TelegramSender(sf, http=FakeHttp([]), sleep=lambda _s: None)
    assert sender.step() == 0


def test_status_e_command_poller(sf):
    with sf() as s:
        set_setting(s, "telegram_token", "tok")
        set_setting(s, "telegram_chat_id", "-42")
        make_search(s, name="iphone 13 pro")
        s.commit()
        status = build_status_text(s, [{"model": "m1", "used": 3, "rpd": 500}])
    assert "iphone 13 pro" in status
    assert "m1: 3/500" in status

    updates = {
        "ok": True,
        "result": [
            {"update_id": 7, "message": {"text": "/status", "chat": {"id": -42}}},
            # Stranger chat must be ignored when an authorized chat is configured.
            {"update_id": 8, "message": {"text": "/status", "chat": {"id": -999}}},
        ],
    }
    poller = CommandPoller(sf, quotas_fn=lambda: [], http=FakeHttp([_R(updates)]))
    poller.step()
    with sf() as s:
        n = s.query(Notification).filter_by(reason="ops").one()
        assert n.chat_id == "-42"
        assert "Status do bot" in n.text
        assert get_setting(s, "tg_offset") == "8"


def test_sender_nao_trava_se_notificacao_for_apagada_em_voo(sf):
    """Deleting a search while an alert is in flight must not stall TelegramSender."""
    with sf() as s:
        set_setting(s, "telegram_token", "tok")
        search = make_search(s)
        listing = make_listing(s, search)
        n = Notification(
            listing_id=listing.id, search_id=search.id, chat_id="-1", reason="new", text="hi"
        )
        s.add(n)
        s.commit()
        nid = n.id

    class DeleteMidFlight(FakeHttp):
        def post(self, url, json=None):
            with sf() as s:
                s.delete(s.get(Notification, nid))
                s.commit()
            return super().post(url, json=json)

    sender = TelegramSender(
        sf,
        http=DeleteMidFlight([_R({"ok": True, "result": {"message_id": 77}})]),
        sleep=lambda _s: None,
    )
    assert sender.step() == 1
    assert sender._confirmed_http == {}


def test_status_do_telegram_resume_freio_e_silencio_contavel(sf):
    """/status includes a short summary of the throttle and the LLM rejections."""
    with sf() as s:
        search = make_search(s)
        recusado = make_listing(s, search, id="recusado-tg")
        s.add(
            Analysis(
                listing_id=recusado.id,
                trigger="new",
                status="skipped",
                is_product=False,
                extracted=json.dumps({"refused_reason": "sem motivo declarado"}),
            )
        )
        s.commit()
        status = build_status_text(s, [])
    assert "Autofreio: 100%" in status
    assert "Recusas da IA: 1" in status


def test_render_alert_escapa_url_com_ampersand(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, web_url="https://es.wallapop.com/item/x?a=1&b=2")
        text = render_alert(listing, _analysis(listing), "new", search)
    assert 'href="https://es.wallapop.com/item/x?a=1&amp;b=2"' in text


def test_notify_ops_escapa_html(sf):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        notify_ops(s, "erro <class 'ConnectionError'> & timeout")
        s.commit()
        n = s.query(Notification).one()
        assert "&lt;class" in n.text and "&amp;" in n.text


def test_ficha_mostra_armazenamento_e_bateria():
    from app.models import Analysis
    from app.telegram import _linha_da_ficha

    a = Analysis(
        listing_id="x", trigger="new", extracted='{"storage_gb": 256, "battery_health_pct": 87}'
    )
    assert _linha_da_ficha(a) == "256 GB · bateria 87%"
    assert _linha_da_ficha(Analysis(listing_id="x", trigger="new", extracted="{}")) is None


def test_render_alert_avisa_preco_suspeito_sem_calar(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=300.0)
        suspeito = render_alert(
            listing, _analysis(listing, ref_price=600.0, discount_pct=0.5), "new", search
        )
        normal = render_alert(listing, _analysis(listing), "new", search)
    assert "Muito abaixo do mercado" in suspeito
    assert "Muito abaixo do mercado" not in normal


def test_aviso_mostra_vendedor_so_quando_suspeito(sf):
    from datetime import timedelta

    from app.db import utcnow
    from app.models import Seller

    agora = utcnow()
    novo = Seller(
        id="v-novo",
        registrado_em=agora - timedelta(days=2),
        vendas=0,
        situacao="ok",
        visto_em=agora,
    )
    antigo = Seller(
        id="v-antigo",
        registrado_em=agora - timedelta(days=900),
        vendas=40,
        situacao="ok",
        visto_em=agora,
    )
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0)
        textos = [
            render_alert(listing, _analysis(listing), "new", search, seller=v)
            for v in (novo, antigo)
        ]
    assert "⚠️ Vendedor" in textos[0] and "nenhuma venda" in textos[0]
    assert "Vendedor" not in textos[1]


def test_conta_apagada_nao_avisa(sf):
    # a deleted seller account must not show in the alert
    from app.db import utcnow
    from app.models import Notification, Seller

    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0, seller_id="sumido")
        s.add(Seller(id="sumido", situacao="sumiu", visto_em=utcnow()))
        analise = _analysis(listing)
        s.add(analise)
        s.flush()
        enqueue_alert(s, listing, analise, "new", search)
        s.flush()
        assert s.query(Notification).count() == 0


class _RespRecusa:
    def __init__(self, data):
        self._d = data
        self.status_code = 200

    def json(self):
        return self._d


class _HttpRecusa:
    """Rejects (400) everything for chat '-ruim' and accepts the rest."""

    def __init__(self):
        self.enviados = []

    def post(self, url, json):
        if json.get("chat_id") == "-ruim":
            return _RespRecusa(
                {"ok": False, "error_code": 400, "description": "Bad Request: not enough rights"}
            )
        self.enviados.append(json)
        return _RespRecusa({"ok": True, "result": {"message_id": 1}})


def test_mensagens_recusadas_desistem_e_nao_seguram_o_alerta_novo(sf):
    with sf() as s:
        set_setting(s, "telegram_token", "t")
        set_setting(s, "error_chat_id", "-ops")
        for _ in range(5):
            s.add(Notification(chat_id="-ruim", reason="new", text="x", status="pending", score=95))
        s.add(
            Notification(
                chat_id="-bom", reason="new", text="alerta novo", status="pending", score=80
            )
        )
        s.commit()
    sender = TelegramSender(sf, http=_HttpRecusa(), sleep=lambda s: None)
    for _ in range(10):
        sender.step()
    with sf() as s:
        assert s.query(Notification).filter_by(chat_id="-bom").one().status == "sent"
        ruins = s.query(Notification).filter_by(chat_id="-ruim").all()
        assert [n.status for n in ruins] == ["failed"] * 5
        assert all(n.attempts == 3 for n in ruins)
        assert s.query(Notification).filter_by(reason="ops", chat_id="-ops").count() >= 1


def test_aviso_de_ops_recusado_desiste_sem_gerar_outro_aviso(sf):
    with sf() as s:
        set_setting(s, "telegram_token", "tok")
        set_setting(s, "error_chat_id", "-9")
        s.add(Notification(chat_id="-9", reason="ops", text="x"))
        s.commit()
    recusa = {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}
    sender = TelegramSender(sf, http=FakeHttp([_R(recusa)] * 3), sleep=lambda _s: None)

    for _ in range(3):
        assert sender.step() == 0

    with sf() as s:
        row = s.query(Notification).one()
        assert (row.status, row.attempts) == ("failed", 3)


def test_sender_pula_aviso_que_saiu_da_fila_antes_da_reserva(sf, monkeypatch):
    _sender_setup(sf, photo=False)
    http = FakeHttp([])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)
    monkeypatch.setattr(sender, "_reserve", lambda _id: None)

    assert sender.step() == 0
    assert http.calls == []


def test_cortar_html_preserva_tags_e_entidades():
    from app.telegram import _cortar_html

    assert _cortar_html("<b>curto</b>", 50) == "<b>curto</b>"
    # Multi-line cuts on newline boundary when possible
    linhas = "<b>linha 1</b>\n<i>linha 2</i>\n<b>linha 3 muito longa</b>"
    assert _cortar_html(linhas, 30) == "<b>linha 1</b>\n<i>linha 2</i>"
    # Single long formatted line closes open tags without exceeding limit
    cortado = _cortar_html('<b><a href="https://ex.com">texto longo demais</a></b>', 38)
    assert len(cortado) <= 38
    assert cortado.endswith("</a></b>")
    assert "<a" not in cortado.split("</a>")[1]
    # Half-cut tag at boundary is stripped cleanly
    assert _cortar_html("abc<b>def</b>", 5) == "abc"
    # Early newline does not discard most of the body
    quebra_cedo = "a\n" + "<b>" + "x" * 100 + "</b>"
    resultado = _cortar_html(quebra_cedo, 40)
    assert len(resultado) <= 40
    assert len(resultado) > 25
    assert resultado.endswith("</b>")
