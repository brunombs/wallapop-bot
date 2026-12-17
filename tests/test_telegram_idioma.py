"""Telegram messages follow the language chosen in the panel."""

import json
import threading
from datetime import timedelta

import pytest

from app import i18n
from app.avisos_coleta import verificar_coleta_parada
from app.db import utcnow
from app.fila_vendedores import processar_fila_vendedores
from app.models import Analysis, Notification, PricePoint, Seller
from app.settings_store import set_settings
from app.telegram import TelegramSender, build_status_text, enqueue_alert, send_test
from tests.factories import make_listing, make_search
from tests.fakes import FakeWallapopClient
from tests.test_telegram import _R, FakeHttp

URL = "https://es.wallapop.com/item/seat-ibiza"

ESPERADOS = {
    "pt-BR": (
        "🔻 PRECO CAIU\n"
        f'✨ <b>78/100</b> <a href="{URL}">Seat Ibiza</a>\n'
        "<b>2500€</b> · 45% abaixo do preço de comparação (4545€)\n"
        "como novo\n"
        "Baixou de 3000€ para 2500€\n"
        "⚠️ Muito abaixo do mercado: confira defeito escondido ou golpe antes de pagar\n"
        "Defeitos: rayón en la puerta\n"
        "preço 60 · suas regras +18: embreagem trocada +8, mais de 200 mil km -5, "
        "10 km de Madrid +15\n"
        "210.000 km rodados · a 10 km de você\n"
        "⚠️ Vendedor: conta criada ha 3 dias ({data}), nenhuma venda"
    ),
    "es": (
        "🔻 PRECIO REBAJADO\n"
        f'✨ <b>78/100</b> <a href="{URL}">Seat Ibiza</a>\n'
        "<b>2500 €</b> · 45 % por debajo del precio de comparación (4545 €)\n"
        "como nuevo\n"
        "Rebajado de 3000 € a 2500 €\n"
        "⚠️ Muy por debajo del mercado: comprueba que no haya un defecto oculto "
        "o una estafa antes de pagar\n"
        "Defectos: rayón en la puerta\n"
        "precio 60 · tus reglas +18: embrague cambiado +8, más de 200 mil km -5, "
        "a 10 km de Madrid +15\n"
        "210.000 km recorridos · a 10 km de ti\n"
        "⚠️ Vendedor: cuenta creada hace 3 días ({data}), ninguna venta"
    ),
    "en": (
        "🔻 PRICE DROP\n"
        f'✨ <b>78/100</b> <a href="{URL}">Seat Ibiza</a>\n'
        "<b>€2500</b> · 45% below the comparison price (€4545)\n"
        "like new\n"
        "Down from €3000 to €2500\n"
        "⚠️ Far below market price: check for hidden defects or a scam before paying\n"
        "Defects: rayón en la puerta\n"
        "price 60 · your rules +18: clutch replaced +8, over 200k km -5, "
        "10 km from Madrid +15\n"
        "210,000 km driven · 10 km from you\n"
        "⚠️ Seller: account created 3 days ago ({data}), no sales"
    ),
}
FORMATO_DA_DATA = {"pt-BR": "%d/%m/%Y", "es": "%d/%m/%Y", "en": "%d %b %Y"}


def _idioma(sf, valor: str) -> None:
    with sf() as s:
        set_settings(s, {"idioma": valor})


def _alerta_completo(sf, vendedor_pronto: bool = True):
    """A price drop on a car with search rules and a new seller; returns its creation date."""
    criado_em = utcnow() - timedelta(days=3, hours=1)
    with sf() as s:
        busca = make_search(
            s,
            name="Carro",
            profile_key="generico",
            regras="carro_proprio",
            teto_eur=6000,
            centro_nome="Madrid",
            centro_lat=40.4168,
            centro_lon=-3.7038,
        )
        anuncio = make_listing(
            s,
            busca,
            title="Seat Ibiza",
            description="embrague nuevo",
            price=2500.0,
            web_url=URL,
            seller_id="v1",
            posted_at=utcnow(),
            attrs=json.dumps({"lat": 40.5067, "lon": -3.7038, "km": 210000}),
        )
        for preco, horas in ((3000.0, 2), (2500.0, 0)):
            s.add(
                PricePoint(
                    listing_id=anuncio.id,
                    price=preco,
                    observed_at=utcnow() - timedelta(hours=horas),
                )
            )
        analise = Analysis(
            listing_id=anuncio.id,
            trigger="price_drop",
            status="done",
            score=60,
            profile_key="generico",
            condition="excelente",
            ref_price=4545.0,
            discount_pct=0.45,
            extracted=json.dumps({"defects": ["rayón en la puerta"]}),
        )
        s.add(analise)
        if vendedor_pronto:
            s.add(Seller(id="v1", registrado_em=criado_em, vendas=0, visto_em=utcnow()))
        s.flush()
        enqueue_alert(s, anuncio, analise, "price_drop", busca, realert=True)
        s.commit()
    return criado_em


def _texto_do_alerta(sf) -> str:
    with sf() as s:
        return s.query(Notification).filter(Notification.reason == "price_drop").one().text


@pytest.mark.parametrize("idioma", ["pt-BR", "es", "en"])
def test_alerta_completo_no_idioma_escolhido(sf, idioma):
    _idioma(sf, idioma)
    criado_em = _alerta_completo(sf)
    esperado = ESPERADOS[idioma].format(data=criado_em.strftime(FORMATO_DA_DATA[idioma]))
    assert _texto_do_alerta(sf) == esperado


def test_thread_do_bot_le_o_idioma_do_banco_sem_vazar(sf):
    _idioma(sf, "es")
    thread = threading.Thread(target=_alerta_completo, args=(sf,))
    thread.start()
    thread.join()
    assert _texto_do_alerta(sf).startswith("🔻 PRECIO REBAJADO")
    assert i18n.idioma_atual() == "pt-BR"


def test_instancia_sem_idioma_escolhido_usa_o_padrao(sf, monkeypatch):
    monkeypatch.setattr(i18n, "PADRAO", "es")
    _alerta_completo(sf)
    assert _texto_do_alerta(sf).startswith("🔻 PRECIO REBAJADO")


def test_alerta_refeito_pela_fila_do_vendedor_continua_em_espanhol(sf):
    _idioma(sf, "es")
    _alerta_completo(sf, vendedor_pronto=False)
    with sf() as s:
        aviso = s.query(Notification).one()
        assert aviso.status == "waiting_seller"
        prazo = aviso.seller_deadline_at
    processar_fila_vendedores(sf, FakeWallapopClient(pages=[[]]), agora=prazo)
    texto = _texto_do_alerta(sf)
    assert texto.startswith("🔻 PRECIO REBAJADO")
    assert "Rebajado de 3000 € a 2500 €" in texto


def test_idioma_sem_catalogo_cai_no_portugues(sf):
    _idioma(sf, "xx")
    _alerta_completo(sf)
    assert "Baixou de 3000€ para 2500€" in _texto_do_alerta(sf)


def test_aviso_de_operacao_em_espanhol(sf):
    with sf() as s:
        set_settings(s, {"idioma": "es", "error_chat_id": "-1"})
        agora = utcnow()
        set_settings(s, {"coleta_ultima_varredura_ok": (agora - timedelta(hours=4)).isoformat()})
        verificar_coleta_parada(s, agora, ha_buscas=True)
        s.commit()
        texto = s.query(Notification).one().text
    assert texto == (
        "No se ha hecho ningún rastreo desde hace 4h. Revisa el estado en el panel "
        "(bloqueo, cuota o error de red)."
    )


def test_status_em_espanhol(sf):
    with sf() as s:
        set_settings(s, {"idioma": "es"})
        make_search(s, name="iPhone 13", active=False)
        texto = build_status_text(s, [{"model": "gemini", "used": 1, "rpd": 20}])
    assert texto == (
        "<b>Estado del bot de Wallapop</b>\n"
        "- iPhone 13: en pausa, último rastreo nunca UTC\n"
        "Cola de IA: 0 pendientes\n"
        "- gemini: 1/20 hoy\n"
        "Autofreno: 100%\n"
        "Rechazos de la IA: 0"
    )


def test_mensagem_de_teste_segue_o_idioma_da_requisicao():
    http = FakeHttp([_R({"ok": True})])
    with i18n.usando("es"):
        ok, detalhe = send_test("t", "1", http=http)
    assert (ok, detalhe) == (True, "mensaje enviado")
    assert http.calls[0]["json"]["text"] == "Prueba del bot de Wallapop: funciona."


def test_alarme_de_topico_do_remetente_em_espanhol(sf):
    with sf() as s:
        set_settings(s, {"idioma": "es", "error_chat_id": "-1", "telegram_token": "t"})
        s.add(Notification(chat_id="-2", topic_id=7, reason="new", text="x"))
        s.commit()
    recusa = {"ok": False, "error_code": 400, "description": "Bad Request: TOPIC_CLOSED"}
    TelegramSender(sf, http=FakeHttp([_R(recusa)]), sleep=lambda _s: None).step()
    with sf() as s:
        texto = s.query(Notification).filter(Notification.reason == "ops").one().text
    assert texto.startswith("El tema 7 del chat -2 no acepta mensajes (cerrado o borrado)")
