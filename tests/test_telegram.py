import json
from contextlib import contextmanager

import pytest

from app.ai.confirm import AVISO_SEM_JUIZ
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


def _analysis(listing, score=85, confirmed=True, defects=None, flags=None,
              **kw):
    # Os defeitos vem do payload da extracao (`extracted`), nao de coluna
    # propria: e o que o LLM disse, e o bruto e o unico lugar onde isso nao se
    # mistura com o que o codigo derivou depois.
    #
    # A regua de preco (mediana, desconto, tamanho da amostra) vem da propria
    # analise: e o numero que produziu a nota, e nao uma segunda estatistica
    # calculada na hora do envio.
    dados = dict(ref_price=285.0, discount_pct=0.2982, ref_count=41,
                 ref_kind="exact", variant_key="iphone_13_pro_128",
                 profile_key="iphone")
    dados.update(kw)
    return Analysis(listing_id=listing.id, trigger="new", score=score,
                    deal_confirmed=confirmed, verdict="otimo preco",
                    condition="Bom estado",
                    extracted=json.dumps({"defects": defects or []}),
                    risk_flags=json.dumps(flags or []), **dados)


def test_render_alert_completo(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, title="iPhone <13> Pro", price=200.0)
        text = render_alert(listing, _analysis(listing, defects=["bateria 84%"]),
                            "new", search)
    assert "85/100" in text
    assert "iPhone &lt;13&gt; Pro" in text
    assert "200€" in text and "mediana 285€" in text and "30% abaixo" in text
    assert "iPhone 13 Pro 128GB" in text and "amostra 41" in text
    assert "bateria 84%" in text
    assert AVISO_SEM_JUIZ not in text


def test_render_alert_sem_mediana_so_mostra_o_preco(sf):
    # `ref_kind` none/carona/ambiguous: sem regua, o alerta nao inventa uma.
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0)
        text = render_alert(listing, _analysis(listing, ref_price=None,
                                               discount_pct=None,
                                               ref_kind="none"), "new", search)
    assert "200€" in text and "mediana" not in text


def test_render_alert_acima_da_mediana_nao_diz_abaixo(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=320.0)
        text = render_alert(listing, _analysis(listing, ref_price=285.0,
                                               discount_pct=-0.1228), "new", search)
    assert "12% acima" in text


def test_render_alert_usa_a_chave_grossa_quando_a_mediana_veio_dela(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=200.0)
        text = render_alert(listing, _analysis(listing, ref_kind="fallback",
                                               fallback_key="iphone_13_pro"),
                            "new", search)
    assert "iPhone 13 Pro," in text  # o rotulo da grossa, sem a capacidade


def test_render_alert_omite_envio_quando_desconhecido(sf):
    with sf() as s:
        search = make_search(s)
        com_envio = make_listing(s, search, shipping=True)
        desconhecido = make_listing(s, search, shipping=None)
        sem_envio = make_listing(s, search, shipping=False)
        textos = [render_alert(lst, _analysis(lst), "new", search)
                  for lst in (com_envio, desconhecido, sem_envio)]
    assert "envio disponivel" in textos[0]
    assert "envio disponivel" not in textos[1]
    assert "envio disponivel" not in textos[2]


def test_render_alert_queda_e_sem_juiz_mostra_aviso(sf):
    """`confirmed=None` (T1.14): a confirmacao premium nunca decidiu (fail-open,
    cota esgotada ou similar). `False` seria VETO, que nem chega a `render_alert`
    porque `analyze.py` tira o anuncio da fila antes de enfileirar."""
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=240.0)
        text = render_alert(listing, _analysis(listing, confirmed=None),
                            "price_drop", search, prev_price=300.0)
    assert "300€ para 240€" in text
    assert AVISO_SEM_JUIZ in text


def test_render_alert_vetado_nao_mostra_aviso_de_sem_juiz(sf):
    """Veto explicito (`deal_confirmed=False`) nao e "sem juiz": o juiz rodou e
    decidiu. `saiu_sem_juiz` so vale para `None` (T1.14)."""
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=240.0)
        text = render_alert(listing, _analysis(listing, confirmed=False), "new",
                            search)
    assert AVISO_SEM_JUIZ not in text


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
        notify_ops(s, "erro X")
        s.commit()
        assert s.query(Notification).count() == 0
        set_setting(s, "error_chat_id", "-100999")
        notify_ops(s, "erro X")
        s.commit()
        n = s.query(Notification).one()
        assert (n.chat_id, n.reason) == ("-100999", "ops")


def test_send_test():
    ok, _msg = send_test("t", "c", http=FakeHttp([_R({"ok": True})]))
    assert ok is True
    ok, msg = send_test("t", "c", http=FakeHttp([_R({"ok": False,
                                                     "description": "chat not found"})]))
    assert ok is False and "chat not found" in msg


def _sender_setup(sf, notifications=1, photo=True):
    with sf() as s:
        set_setting(s, "telegram_token", "tok")
        search = make_search(s)
        for i in range(notifications):
            listing = make_listing(s, search,
                                   image_url="https://cdn/x.jpg" if photo else None)
            s.add(Notification(listing_id=listing.id, chat_id="-100", reason="new",
                               text="alerta", photo_url=listing.image_url, score=80))
        s.commit()


def test_sender_envia_foto_e_marca_sent(sf):
    _sender_setup(sf)
    sender = TelegramSender(sf, http=FakeHttp([_R({"ok": True})]),
                            sleep=lambda _s: None)
    assert sender.step() == 1
    with sf() as s:
        n = s.query(Notification).one()
        assert n.status == "sent" and n.sent_at is not None
    assert "sendPhoto" in sender._http.calls[0]["url"]


def test_sender_fallback_para_texto_quando_foto_falha(sf):
    _sender_setup(sf)
    http = FakeHttp([_R({"ok": False, "description": "PHOTO_INVALID"}),
                     _R({"ok": True})])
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


def test_sender_commit_falha_apos_http_registra_unknown_e_reenvia(sf):
    """Sem confirmação do commit, reenviar pode duplicar, mas não perde alerta."""
    _sender_setup(sf, photo=False)
    http = FakeHttp([_R({"ok": True}), _R({"ok": True})])

    @contextmanager
    def sf_com_falha_no_commit_final():
        with sf() as s:
            commit_real = s.commit

            def commit():
                # O primeiro commit após uma chamada HTTP é o que confirmaria
                # o envio. Simula o processo falhando exatamente nessa janela.
                if http.calls:
                    raise RuntimeError("falha depois do HTTP")
                commit_real()

            s.commit = commit
            yield s

    sender = TelegramSender(sf_com_falha_no_commit_final, http=http,
                            sleep=lambda _s: None)
    with pytest.raises(RuntimeError, match="falha depois do HTTP"):
        sender.step()

    assert len(http.calls) == 1
    with sf() as s:
        assert s.query(Notification).one().status == "delivery_unknown"

    # PROD-002: na dúvida, envia outra vez; a duplicação é deliberada.
    assert TelegramSender(sf, http=http, sleep=lambda _s: None).step() == 1
    with sf() as s:
        assert s.query(Notification).one().status == "sent"
    assert len(http.calls) == 2


def test_sender_erro_temporario_apos_limite_continua_na_fila(sf):
    _sender_setup(sf, photo=False)
    with sf() as s:
        s.query(Notification).one().attempts = 4
        s.commit()

    http = FakeHttp([
        _R({"ok": False, "description": "HTTP 503 temporario"}),
        _R({"ok": True}),
    ])
    sender = TelegramSender(sf, http=http, sleep=lambda _s: None)

    sender.step()
    with sf() as s:
        notification = s.query(Notification).one()
        assert notification.status == "pending"
        assert notification.attempts == 5

    assert sender.step() == 1
    with sf() as s:
        assert s.query(Notification).one().status == "sent"


def test_sender_sem_token_nao_faz_nada(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search)
        s.add(Notification(listing_id=listing.id, chat_id="-1", reason="new",
                           text="x"))
        s.commit()
    sender = TelegramSender(sf, http=FakeHttp([]), sleep=lambda _s: None)
    assert sender.step() == 0


def test_status_e_command_poller(sf):
    with sf() as s:
        set_setting(s, "telegram_token", "tok")
        make_search(s, name="iphone 13 pro")
        s.commit()
        status = build_status_text(s, [{"model": "m1", "used": 3, "rpd": 500}])
    assert "iphone 13 pro" in status
    assert "m1: 3/500" in status

    updates = {"ok": True, "result": [
        {"update_id": 7, "message": {"text": "/status", "chat": {"id": -42}}}]}
    poller = CommandPoller(sf, quotas_fn=lambda: [], http=FakeHttp([_R(updates)]))
    poller.step()
    with sf() as s:
        n = s.query(Notification).filter_by(reason="ops").one()
        assert n.chat_id == "-42"
        assert "Status do bot" in n.text
        assert get_setting(s, "tg_offset") == "7"


def test_status_do_telegram_resume_freio_e_silencio_contavel(sf):
    """T1.19: o /status do Telegram ganha um resumo curto das mesmas fontes da
    aba web (autofreio, recusas da IA, vetos premium), sem virar tabela."""
    with sf() as s:
        search = make_search(s)
        recusado = make_listing(s, search, id="recusado-tg")
        s.add(Analysis(listing_id=recusado.id, trigger="new", status="skipped",
                       is_product=False,
                       extracted=json.dumps({"refused_reason": "sem motivo declarado"})))
        vetado = make_listing(s, search, id="vetado-tg")
        s.add(Analysis(listing_id=vetado.id, trigger="new", status="done",
                       is_product=True, score=90, deal_confirmed=False,
                       confirm_reason="texto contradiz o modelo"))
        s.commit()
        status = build_status_text(s, [])
    assert "Autofreio: 100%" in status
    assert "Recusas da IA: 1" in status
    assert "Vetos premium: 1" in status


def test_render_alert_escapa_url_com_ampersand(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search,
                               web_url="https://es.wallapop.com/item/x?a=1&b=2")
        text = render_alert(listing, _analysis(listing), "new", search)
    assert 'href="https://es.wallapop.com/item/x?a=1&amp;b=2"' in text


def test_notify_ops_escapa_html(sf):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        notify_ops(s, "erro <class 'ConnectionError'> & timeout")
        s.commit()
        n = s.query(Notification).one()
        assert "&lt;class" in n.text and "&amp;" in n.text
