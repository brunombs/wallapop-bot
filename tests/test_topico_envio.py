"""Alerts can go to a forum topic, not only to the group root.

Routing, payload and failures of the send path, one class per pitfall.
"""

import pytest

from app.db import today_madrid
from app.models import Analysis, Notification, Search
from app.settings_store import get_setting, set_setting
from app.telegram import (
    CommandPoller,
    TelegramSender,
    _com_topico,
    _falha_e_do_topico,
    enqueue_alert,
    notify_ops,
    resolve_route,
)
from tests.factories import make_listing, make_search, make_unsaved_analysis
from tests.test_telegram import _R, FakeHttp


class TestColunas:
    def test_a_busca_guarda_o_topico_do_cadastro(self, sf):
        with sf() as s:
            busca = make_search(s, telegram_topic_id=42)
            s.commit()
            assert s.get(Search, busca.id).telegram_topic_id == 42

    def test_a_notificacao_guarda_o_topico_do_envio(self, sf):
        with sf() as s:
            busca = make_search(s)
            anuncio = make_listing(s, busca)
            n = Notification(
                listing_id=anuncio.id,
                search_id=busca.id,
                chat_id="-100200300",
                topic_id=7,
                reason="new",
                text="oi",
            )
            s.add(n)
            s.commit()
            assert s.get(Notification, n.id).topic_id == 7

    def test_sem_topico_as_duas_colunas_sao_nulas(self, sf):
        """NULL means not chosen and inherits the global topic; 0 means the root."""
        with sf() as s:
            busca = make_search(s)
            s.commit()
            assert busca.telegram_topic_id is None


class TestHeranca:
    """The topic falls back to the global one only when the chat does too."""

    def _global(self, s, chat="-100999", topico="5"):
        set_setting(s, "telegram_chat_id", chat)
        set_setting(s, "telegram_topic_id", topico)

    def test_busca_sem_chat_proprio_herda_chat_e_topico_globais(self, sf):
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", 5)

    @pytest.mark.parametrize(
        "chat_da_busca, topico_da_busca, chat, topico",
        [
            # One forum with one topic per search.
            ("", 12, "-100999", 12),
            ("-100777", 3, "-100777", 3),
            # A `0` on the search must not be read as unset, which would inherit.
            ("", 0, "-100999", None),
            ("-100777", 0, "-100777", None),
        ],
        ids=[
            "topico-da-busca-vence-o-global-no-mesmo-chat",
            "chat-proprio-com-topico-proprio-usa-os-dois",
            "topico-zero-na-propria-busca-conta-como-raiz",
            "topico-zero-com-chat-proprio-tambem-e-raiz",
        ],
    )
    def test_topico_da_propria_busca_vence_o_global(
        self, sf, chat_da_busca, topico_da_busca, chat, topico
    ):
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id=chat_da_busca, telegram_topic_id=topico_da_busca)
            assert resolve_route(s, busca) == (chat, topico)

    def test_chat_proprio_nao_herda_o_topico_global(self, sf):
        """A topic id is not valid in another group.

        Inheriting it would give a permanent "message thread not found" failure.
        """
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="-100777")
            assert resolve_route(s, busca) == ("-100777", None)

    @pytest.mark.parametrize(
        "topico_global",
        [
            # A hand-typed invalid setting falls back to the root instead of raising.
            "tópico do iphone",
            # `0` explicitly asks for the root.
            "0",
            # A `message_thread_id` is always positive.
            "-1",
        ],
        ids=[
            "topico-global-ilegivel-vira-raiz-e-nao-excecao",
            "zero-conta-como-raiz",
            "topico-global-negativo-vira-raiz",
        ],
    )
    def test_topico_global_invalido_ou_zero_vira_raiz(self, sf, topico_global):
        with sf() as s:
            self._global(s, topico=topico_global)
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)

    def test_sem_chat_global_configurado_o_destino_e_nulo(self, sf):
        with sf() as s:
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == (None, None)


class TestPayload:
    """`message_thread_id` is sent only when there is a topic."""

    def test_sem_topico_a_chave_nem_aparece(self):
        """Regular groups reject the message if the key is present, even null."""
        assert _com_topico({"chat_id": "-1"}, None) == {"chat_id": "-1"}
        assert "message_thread_id" not in _com_topico({"chat_id": "-1"}, None)

    def test_com_topico_a_chave_entra_como_inteiro(self):
        assert _com_topico({"chat_id": "-1"}, 7) == {"chat_id": "-1", "message_thread_id": 7}

    def test_texto_com_espaco_ainda_vale(self):
        """The value may be pasted by hand with surrounding spaces."""
        assert _com_topico({}, " 42 ") == {"message_thread_id": 42}

    def test_lixo_cai_para_a_raiz_sem_derrubar_o_envio(self):
        assert _com_topico({"chat_id": "-1"}, "abc") == {"chat_id": "-1"}

    def test_zero_e_vazio_contam_como_raiz(self):
        assert _com_topico({}, 0) == {}
        assert _com_topico({}, "") == {}
        assert _com_topico({}, "0") == {}

    def test_o_payload_original_nao_e_mutado(self):
        """`_send` builds both payloads from the same base, so it must copy."""
        base = {"chat_id": "-1"}
        _com_topico(base, 7)
        assert base == {"chat_id": "-1"}


class TestEnfileiramento:
    def test_o_enfileiramento_congela_o_topico_junto_com_o_chat(self, sf):
        """Chat and topic are frozen at enqueue time."""
        with sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
            s.commit()
            n = s.query(Notification).one()
            assert (n.chat_id, n.topic_id) == ("-100999", 12)

            busca.telegram_topic_id = 99
            s.commit()
            assert s.query(Notification).one().topic_id == 12

    def test_sem_chat_de_destino_nada_entra_na_fila(self, sf):
        """A row with no chat could never be delivered."""
        with sf() as s:
            busca = make_search(s, chat_id="")
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
            s.commit()
            assert s.query(Notification).count() == 0


class TestPortaoDoDestino:
    """The silence gate checks the resolved route, not the raw column.

    With forums an empty `chat_id` is the normal setup. These tests go through the
    gate, not through `enqueue_alert` directly.
    """

    def _cenario(self, s, **kw):
        busca = make_search(s, **kw)
        anuncio = make_listing(s, busca, price=250.0)
        analysis = Analysis(
            listing_id=anuncio.id, trigger="new", score=90, variant_key="iphone_13_pro_128"
        )
        s.add(analysis)
        s.flush()
        return busca, anuncio, analysis

    def test_busca_no_forum_global_notifica(self, sf):
        """Empty `chat_id` plus a global chat must notify."""
        from app.ai.analyze import motivo_do_silencio

        with sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            set_setting(s, "telegram_topic_id", "5")
            busca, anuncio, analysis = self._cenario(s, chat_id="", telegram_topic_id=12)
            assert motivo_do_silencio(s, anuncio, busca, analysis) is None

    def test_sem_chat_global_configurado_continua_barrando(self, sf):
        """With no destination at all, nothing is queued."""
        from app.ai.analyze import motivo_do_silencio

        with sf() as s:
            busca, anuncio, analysis = self._cenario(s, chat_id="", telegram_topic_id=12)
            assert motivo_do_silencio(s, anuncio, busca, analysis) is not None

    def test_busca_com_chat_proprio_nao_regrediu(self, sf):
        from app.ai.analyze import motivo_do_silencio

        with sf() as s:
            busca, anuncio, analysis = self._cenario(s, chat_id="-100777")
            assert motivo_do_silencio(s, anuncio, busca, analysis) is None


class TestDedup:
    """Alert dedup is per (listing, search), never per topic."""

    def test_a_chave_unica_nao_conhece_o_topico(self, sf):
        from sqlalchemy import inspect

        with sf() as s:
            indices = inspect(s.get_bind()).get_indexes("notifications")
        unico = next(i for i in indices if i["name"] == "ix_notifications_listing_search")
        assert unico["column_names"] == ["listing_id", "search_id"]
        # SQLite reflects `unique` as 0/1, so test truthiness, not identity.
        assert bool(unico["unique"]) is True

    def test_mudar_o_topico_nao_devolve_o_anuncio_para_a_fila(self, sf):
        """The same pair reuses its row with the new topic."""
        with sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
            s.commit()

            busca.telegram_topic_id = 77
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "price_drop", busca)
            s.commit()

            n = s.query(Notification).one()  # one row, not two
            assert n.topic_id == 77


class TestOps:
    def test_alarme_vai_para_o_topico_de_alarmes(self, sf):
        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            set_setting(s, "error_topic_id", "2")
            set_setting(s, "rotina_topic_id", "3")
            notify_ops(s, "bloqueado")
            s.commit()
            assert s.query(Notification).one().topic_id == 2

    def test_rotina_vai_para_o_topico_de_rotina(self, sf):
        """Routine messages go to their own topic, away from alarms."""
        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            set_setting(s, "error_topic_id", "2")
            set_setting(s, "rotina_topic_id", "3")
            notify_ops(s, "faxina feita", rotina=True)
            s.commit()
            assert s.query(Notification).one().topic_id == 3

    def test_sem_topico_configurado_ops_fala_na_raiz(self, sf):
        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            notify_ops(s, "bloqueado")
            s.commit()
            assert s.query(Notification).one().topic_id is None


class TestEscopoDaFalha:
    """A closed topic must not silence the other searches in the same chat."""

    @pytest.mark.parametrize(
        "erro",
        [
            "Bad Request: message thread not found",
            "Bad Request: TOPIC_CLOSED",
            "Bad Request: TOPIC_DELETED",
        ],
    )
    def test_os_tres_erros_sao_reconhecidos_como_do_topico(self, erro):
        assert _falha_e_do_topico(erro) is True

    @pytest.mark.parametrize(
        "erro",
        [
            "Forbidden: bot was kicked from the supergroup chat",
            "Bad Request: chat not found",
            "Forbidden: bot is not a member of the supergroup chat",
        ],
    )
    def test_falha_do_chat_nao_se_confunde_com_a_do_topico(self, erro):
        assert _falha_e_do_topico(erro) is False

    def test_queda_de_rede_continua_sendo_transitoria(self):
        assert _falha_e_do_topico("HTTP 502") is False
        assert _falha_e_do_topico(None) is False

    def _fila(self, s, topico=12):
        set_setting(s, "telegram_token", "T")
        set_setting(s, "error_chat_id", "-100999")
        set_setting(s, "error_topic_id", "2")
        busca = make_search(s, chat_id="-100999", telegram_topic_id=topico)
        anuncio = make_listing(s, busca)
        enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
        s.commit()
        return busca

    def test_topico_quebrado_falha_na_hora_sem_queimar_5_tentativas(self, sf):
        with sf() as s:
            self._fila(s)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        http = FakeHttp([recusa, recusa])  # sendPhoto and sendMessage
        TelegramSender(sf, http=http, sleep=lambda _s: None).step()
        with sf() as s:
            n = s.query(Notification).filter(Notification.reason == "new").one()
            assert n.status == "failed"
            assert n.attempts == 1  # not 5

    def test_topico_quebrado_avisa_ops_uma_vez_por_dia(self, sf):
        with sf() as s:
            self._fila(s)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]), sleep=lambda _s: None).step()
        with sf() as s:
            alarmes = s.query(Notification).filter(Notification.reason == "ops").all()
            assert len(alarmes) == 1
            assert "12" in alarmes[0].text
            assert get_setting(s, "alarme_topico:-100999:12") == today_madrid()

    def test_o_alarme_nao_se_repete_no_mesmo_dia(self, sf):
        """Once a day takes two cycles to test, or the dedup is never exercised."""
        with sf() as s:
            busca = self._fila(s)
            busca_id = busca.id
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        ok = _R({"ok": True})
        http = FakeHttp([recusa, recusa, recusa, ok, ok])
        enviador = TelegramSender(sf, http=http, sleep=lambda _s: None)
        enviador.step()
        with sf() as s:
            busca = s.get(Search, busca_id)
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
            s.commit()
        enviador.step()
        with sf() as s:
            alarmes = s.query(Notification).filter(Notification.reason == "ops").all()
            assert len(alarmes) == 1  # one alarm, not one per listing

    def test_a_chave_do_alarme_inclui_o_topico(self, sf):
        """Two topics in one chat are different destinations."""
        with sf() as s:
            set_setting(s, "alarme_topico:-100999:12", today_madrid())
            self._fila(s, topico=13)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]), sleep=lambda _s: None).step()
        with sf() as s:
            assert s.query(Notification).filter(Notification.reason == "ops").count() == 1

    def test_falha_permanente_do_chat_nao_reentra_na_fila(self, sf):
        """A removed chat is terminal and does not affect the topic alarm."""
        with sf() as s:
            self._fila(s)
        recusa = _R({"ok": False, "description": "Bad Request: chat not found"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]), sleep=lambda _s: None).step()
        with sf() as s:
            n = s.query(Notification).filter(Notification.reason == "new").one()
            assert n.status == "failed" and n.attempts == 1

    def test_erro_de_topico_em_linha_sem_topico_nao_e_falha_de_topico(self, sf):
        """Without a `topic_id` it is not a topic failure."""
        with sf() as s:
            self._fila(s, topico=None)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]), sleep=lambda _s: None).step()
        with sf() as s:
            n = s.query(Notification).filter(Notification.reason == "new").one()
            assert n.status == "pending"


class TestEnvio:
    def test_o_topico_entra_nos_dois_payloads(self, sf):
        """The text fallback must not drop the topic."""
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            anuncio = make_listing(s, busca, image_url="http://x/y.jpg")
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
            s.commit()
        http = FakeHttp([_R({"ok": False, "description": "photo invalid"}), _R({"ok": True})])
        TelegramSender(sf, http=http, sleep=lambda _s: None).step()
        assert http.calls[0]["json"]["message_thread_id"] == 12
        assert http.calls[1]["json"]["message_thread_id"] == 12

    def test_sem_topico_a_chave_nao_vai_em_nenhum_dos_dois(self, sf):
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999")
            anuncio = make_listing(s, busca, image_url="http://x/y.jpg")
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
            s.commit()
        http = FakeHttp([_R({"ok": True})])
        TelegramSender(sf, http=http, sleep=lambda _s: None).step()
        assert "message_thread_id" not in http.calls[0]["json"]


class TestComando:
    def _update(self, thread=None, update_id=1):
        msg = {"text": "/status", "chat": {"id": -100999}}
        if thread is not None:
            msg["message_thread_id"] = thread
            msg["is_topic_message"] = True
        return {"update_id": update_id, "message": msg}

    def test_status_no_topico_responde_no_mesmo_topico(self, sf):
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            s.commit()
        http = FakeHttp([_R({"ok": True, "result": [self._update(thread=8)]})])
        CommandPoller(sf, http=http).step()
        with sf() as s:
            assert s.query(Notification).one().topic_id == 8

    def test_status_na_raiz_responde_na_raiz(self, sf):
        """In a forum, General topic messages arrive without `message_thread_id`."""
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            s.commit()
        http = FakeHttp([_R({"ok": True, "result": [self._update()]})])
        CommandPoller(sf, http=http).step()
        with sf() as s:
            assert s.query(Notification).one().topic_id is None
