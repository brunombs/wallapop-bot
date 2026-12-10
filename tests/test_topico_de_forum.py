"""Alerts can go to a forum topic, not only to the group root.

One class per pitfall of Telegram forum routing.
"""

import json

import httpx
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
from app.telegram_topicos import (
    FALHOU,
    INEXISTENTE,
    REABERTO,
    chat_e_forum,
    criar_topico,
    fechar_topico,
    limpar_nome,
    reabrir_topico,
)
from tests.factories import make_listing, make_search
from tests.test_telegram import _R, FakeHttp


def _analise(anuncio):
    return Analysis(
        listing_id=anuncio.id,
        trigger="new",
        score=85,
        verdict="otimo preco",
        extracted=json.dumps({}),
        risk_flags="[]",
    )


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

    def test_topico_da_busca_vence_o_global_no_mesmo_chat(self, sf):
        """One forum with one topic per search."""
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            assert resolve_route(s, busca) == ("-100999", 12)

    def test_chat_proprio_nao_herda_o_topico_global(self, sf):
        """A topic id is not valid in another group.

        Inheriting it would give a permanent "message thread not found" failure.
        """
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="-100777")
            assert resolve_route(s, busca) == ("-100777", None)

    def test_chat_proprio_com_topico_proprio_usa_os_dois(self, sf):
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="-100777", telegram_topic_id=3)
            assert resolve_route(s, busca) == ("-100777", 3)

    def test_topico_global_ilegivel_vira_raiz_e_nao_excecao(self, sf):
        """A hand-typed invalid setting falls back to the root instead of raising."""
        with sf() as s:
            self._global(s, topico="tópico do iphone")
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)

    def test_zero_conta_como_raiz(self, sf):
        """`0` explicitly asks for the root."""
        with sf() as s:
            self._global(s, topico="0")
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)

    def test_sem_chat_global_configurado_o_destino_e_nulo(self, sf):
        with sf() as s:
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == (None, None)

    def test_topico_zero_na_propria_busca_conta_como_raiz(self, sf):
        """A `0` on the search must not be read as unset, which would inherit."""
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="", telegram_topic_id=0)
            assert resolve_route(s, busca) == ("-100999", None)

    def test_topico_zero_com_chat_proprio_tambem_e_raiz(self, sf):
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="-100777", telegram_topic_id=0)
            assert resolve_route(s, busca) == ("-100777", None)

    def test_topico_global_negativo_vira_raiz(self, sf):
        """A `message_thread_id` is always positive."""
        with sf() as s:
            self._global(s, topico="-1")
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)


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
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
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
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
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
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
            s.commit()

            busca.telegram_topic_id = 77
            enqueue_alert(s, anuncio, _analise(anuncio), "price_drop", busca)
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
        enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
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
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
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
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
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
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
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


class TestNomeDoTopico:
    def test_emoji_sai_do_nome(self):
        """Telegram draws its own topic icon, so an emoji would be duplicated."""
        assert limpar_nome("📱 iPhone 13 Pro") == "iPhone 13 Pro"
        assert limpar_nome("MacBook 💻 Air") == "MacBook Air"

    def test_nome_normal_passa_intacto(self):
        assert limpar_nome("iPhone 13 Pro") == "iPhone 13 Pro"

    def test_corta_em_128_que_e_o_limite_da_api(self):
        """128 is the API limit."""
        assert len(limpar_nome("a" * 300)) == 128

    def test_nome_so_de_emoji_vira_vazio(self):
        assert limpar_nome("📱") == ""


class TestApiDoForum:
    def test_chat_e_forum_le_o_is_forum(self):
        http = FakeHttp([_R({"ok": True, "result": {"is_forum": True}})])
        assert chat_e_forum("T", "-100999", http=http) is True

    def test_grupo_comum_nao_e_forum(self):
        http = FakeHttp([_R({"ok": True, "result": {"id": -100999}})])
        assert chat_e_forum("T", "-100999", http=http) is False

    def test_getchat_que_falha_nao_levanta(self):
        http = FakeHttp([_R({"ok": False, "description": "chat not found"})])
        assert chat_e_forum("T", "-100999", http=http) is False

    def test_criar_topico_devolve_o_thread_id(self):
        http = FakeHttp([_R({"ok": True, "result": {"message_thread_id": 42}})])
        assert criar_topico("T", "-100999", "iPhone 13 Pro", http=http) == 42
        assert http.calls[0]["json"]["name"] == "iPhone 13 Pro"
        assert "icon_custom_emoji_id" not in http.calls[0]["json"]

    def test_criar_topico_limpa_o_emoji_do_nome(self):
        http = FakeHttp([_R({"ok": True, "result": {"message_thread_id": 42}})])
        criar_topico("T", "-100999", "📱 iPhone", http=http)
        assert http.calls[0]["json"]["name"] == "iPhone"

    def test_bot_sem_direito_devolve_none_em_vez_de_levantar(self):
        """Without `can_manage_topics` Telegram answers 400; saving must not fail."""
        http = FakeHttp([_R({"ok": False, "description": "Bad Request: not enough rights"})])
        assert criar_topico("T", "-100999", "iPhone", http=http) is None

    def test_nome_vazio_nao_chega_a_chamar_a_api(self):
        http = FakeHttp([])
        assert criar_topico("T", "-100999", "📱", http=http) is None
        assert http.calls == []


class TestEncerrarTopico:
    """Closing is the default and keeps the history."""

    def test_o_padrao_arquiva(self):
        http = FakeHttp([_R({"ok": True, "result": True})])
        assert fechar_topico("T", "-100999", 12, http=http) is True
        assert http.calls[0]["url"].endswith("/closeForumTopic")

    def test_apagar_e_escolha_declarada(self):
        """`deleteForumTopic` also removes the alert history."""
        http = FakeHttp([_R({"ok": True, "result": True})])
        assert fechar_topico("T", "-100999", 12, apagar=True, http=http) is True
        assert http.calls[0]["url"].endswith("/deleteForumTopic")

    def test_o_topico_vai_no_payload_como_inteiro(self):
        http = FakeHttp([_R({"ok": True, "result": True})])
        fechar_topico("T", "-100999", 12, http=http)
        assert http.calls[0]["json"] == {"chat_id": "-100999", "message_thread_id": 12}

    def test_falha_devolve_false_sem_levantar(self):
        http = FakeHttp([_R({"ok": False, "description": "TOPIC_DELETED"})])
        assert fechar_topico("T", "-100999", 12, http=http) is False


class TestReabrirTopico:
    """Counterpart of `fechar_topico`: three outcomes, never raises."""

    def test_reabre_e_manda_o_topico_como_inteiro(self):
        http = FakeHttp([_R({"ok": True, "result": True})])
        assert reabrir_topico("T", "-100999", 12, http=http) == REABERTO
        assert http.calls[0]["url"].endswith("/reopenForumTopic")
        assert http.calls[0]["json"] == {"chat_id": "-100999", "message_thread_id": 12}

    def test_topico_ja_aberto_conta_como_reaberto(self):
        http = FakeHttp([_R({"ok": False, "description": "Bad Request: TOPIC_NOT_MODIFIED"})])
        assert reabrir_topico("T", "-100999", 12, http=http) == REABERTO

    @pytest.mark.parametrize(
        "descricao",
        [
            "Bad Request: message thread not found",
            "Bad Request: TOPIC_ID_INVALID",
            "Bad Request: TOPIC_DELETED",
        ],
    )
    def test_topico_que_nao_existe_mais(self, descricao):
        http = FakeHttp([_R({"ok": False, "description": descricao})])
        assert reabrir_topico("T", "-100999", 12, http=http) == INEXISTENTE

    def test_outra_recusa_e_falha(self):
        http = FakeHttp([_R({"ok": False, "description": "Bad Request: not enough rights"})])
        assert reabrir_topico("T", "-100999", 12, http=http) == FALHOU

    def test_rede_fora_nao_levanta(self):
        assert reabrir_topico("T", "-100999", 12, http=FakeHttpQueCai()) == FALHOU

    def test_sem_token_ou_topico_invalido(self):
        assert reabrir_topico("", "-1", 12, http=FakeHttp([])) == FALHOU
        assert reabrir_topico("T", "-1", "abc", http=FakeHttp([])) == FALHOU


class FakeHttpQueCai:
    """An `http` whose POST raises, like a real network failure."""

    def __init__(self):
        self.calls = []

    def post(self, url, json=None):
        self.calls.append({"url": url, "json": json})
        raise httpx.ConnectTimeout("sem rede")


class TestNuncaLevanta:
    """Failures become return values: these run while a search is being saved."""

    def test_chat_e_forum_com_rede_fora(self):
        assert chat_e_forum("T", "-100999", http=FakeHttpQueCai()) is False

    def test_criar_topico_com_rede_fora(self):
        assert criar_topico("T", "-100999", "iPhone", http=FakeHttpQueCai()) is None

    def test_fechar_topico_com_rede_fora(self):
        assert fechar_topico("T", "-100999", 12, http=FakeHttpQueCai()) is False

    def test_result_nao_dict_nao_levanta(self):
        assert chat_e_forum("T", "-1", http=FakeHttp([_R({"ok": True, "result": True})])) is False
        assert (
            criar_topico("T", "-1", "x", http=FakeHttp([_R({"ok": True, "result": [1, 2]})]))
            is None
        )

    def test_topico_nao_numerico_nao_levanta(self):
        assert fechar_topico("T", "-1", "abc", http=FakeHttp([])) is False


class TestCriacaoDoTopico:
    def test_a_busca_nasce_com_topico_quando_o_chat_e_forum(self, sf, monkeypatch):
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 42)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "telegram_chat_id", "-100999")
            busca = make_search(s, chat_id="", name="iPhone 13 Pro")
            s.commit()
            busca_id = busca.id
        assert rotas_topicos._abrir_topico_da_busca(sf, busca_id) == 42
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 42

    def test_grupo_comum_nao_ganha_topico(self, sf, monkeypatch):
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: False)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999")
            s.commit()
            busca_id = busca.id
        assert rotas_topicos._abrir_topico_da_busca(sf, busca_id) is None

    def test_falha_de_rede_nao_derruba_o_cadastro(self, sf, monkeypatch):
        """The search is created without a topic and posts to the root."""
        from app.api import rotas_topicos

        def explode(*a, **k):
            raise httpx.ConnectError("sem rede")

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", explode)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999")
            s.commit()
            busca_id = busca.id
        assert rotas_topicos._abrir_topico_da_busca(sf, busca_id) is None
        with sf() as s:
            assert s.get(Search, busca_id) is not None
            assert s.get(Search, busca_id).telegram_topic_id is None

    def test_busca_que_ja_tem_topico_nao_ganha_outro(self, sf, monkeypatch):
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 99)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=42)
            s.commit()
            busca_id = busca.id
        assert rotas_topicos._abrir_topico_da_busca(sf, busca_id) is None
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 42

    def test_busca_sensor_nao_ganha_topico(self, sf, monkeypatch):
        """Sensor searches never notify, so they get no topic."""
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 42)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", notify_enabled=False)
            s.commit()
            busca_id = busca.id
        assert rotas_topicos._abrir_topico_da_busca(sf, busca_id) is None

    def test_ativar_sensor_cria_o_topico_que_ele_nao_tinha(self, web, monkeypatch):
        """Switching to alerts creates the missing topic."""
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 42)
        client, app = web
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, name="iPhone", chat_id="-100999", notify_enabled=False)
            s.commit()
            busca_id = busca.id

        client.post(
            f"/searches/{busca_id}/update",
            data={
                "name": "iPhone",
                "chat_id": "-100999",
                "min_score": "70",
                "interval_minutes": "5",
                "price_drop_pct": "10",
                "profile_key": "generico",
                "telegram_topic_id": "",
            },
        )

        with app.state.sf() as s:
            busca = s.get(Search, busca_id)
            assert busca.notify_enabled is True
            assert busca.telegram_topic_id == 42

    def test_topico_zero_nao_ganha_topico_automatico(self, sf, monkeypatch):
        """`0` means root, so no topic is created; a truthiness check would miss it."""
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 99)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=0)
            s.commit()
            busca_id = busca.id
        assert rotas_topicos._abrir_topico_da_busca(sf, busca_id) is None
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 0

    def test_raiz_escolhida_durante_a_criacao_nao_e_sobrescrita(self, sf, monkeypatch):
        """Choosing the root during the network call must not be overwritten."""
        from app.api import rotas_topicos

        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999")
            s.commit()
            busca_id = busca.id

        def o_dono_escolhe_a_raiz_no_meio(*a, **k):
            with sf() as s:
                s.get(Search, busca_id).telegram_topic_id = 0
                s.commit()
            return 99

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", o_dono_escolhe_a_raiz_no_meio)
        rotas_topicos._abrir_topico_da_busca(sf, busca_id)
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 0


class TestNegativoNaoEhTopico:
    """`_topico_do_formulario` is the only barrier against a negative id."""

    def test_negativo_digitado_vira_nao_escolhi(self):
        from app.api import rotas_cadastro

        assert rotas_cadastro._topico_do_formulario("-5") is None

    def test_negativo_pela_rota_grava_null(self, web):
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            s.commit()
            sid = busca.id
        client.post(
            f"/searches/{sid}/update",
            data={
                "name": "iPhone",
                "chat_id": "",
                "min_score": "70",
                "interval_minutes": "5",
                "price_drop_pct": "10",
                "profile_key": "generico",
                "telegram_topic_id": "-5",
            },
        )
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id is None


class TestRotaDoTopicoDaBusca:
    """`POST /searches/{id}/topico`, success and failure."""

    def _busca(self, app, **kw):
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", **kw)
            s.commit()
            return busca.id

    def test_sucesso_grava_o_topico_e_diz_o_numero(self, web, monkeypatch):
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 42)
        client, app = web
        sid = self._busca(app)
        resp = client.post(f"/searches/{sid}/topico", follow_redirects=True)
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id == 42
        assert "42" in resp.text.split('class="flash">')[1].split("</div>")[0]

    def test_falha_deixa_a_busca_intacta_e_explica_o_que_conferir(self, web, monkeypatch):
        """A regular group is not a forum: the search keeps posting to the root."""
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: False)
        client, app = web
        sid = self._busca(app)
        resp = client.post(f"/searches/{sid}/topico", follow_redirects=True)
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id is None
        flash = resp.text.split('class="flash">')[1].split("</div>")[0]
        assert "forum" in flash.lower()


class TestRotaDoTopicoDeOps:
    """`POST /system/telegram/topico`."""

    def test_sucesso_grava_a_chave_de_setting_certa(self, web, monkeypatch):
        """Saving the routine topic as `error_topic_id` would mix routine and alarms."""
        from app.api import rotas_topicos

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 3)
        client, app = web
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "error_chat_id", "-100999")
            s.commit()
        client.post("/system/telegram/topico", data={"qual": "rotina_topic_id"})
        with app.state.sf() as s:
            assert get_setting(s, "rotina_topic_id") == "3"
            assert get_setting(s, "error_topic_id") in (None, "")

    def test_chave_desconhecida_nao_chega_a_chamar_o_telegram(self, web, monkeypatch):
        """`qual` comes from a select but arrives as free text."""
        from app.api import rotas_topicos

        def nao_devia(*a, **k):
            raise AssertionError("o Telegram nao podia ser chamado")

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", nao_devia)
        client, app = web
        resp = client.post(
            "/system/telegram/topico", data={"qual": "telegram_topic_id"}, follow_redirects=True
        )
        assert "desconhecido" in resp.text.lower()

    def test_sem_token_ou_chat_de_ops_a_rota_avisa_em_vez_de_tentar(self, web, monkeypatch):
        from app.api import rotas_topicos

        def nao_devia(*a, **k):
            raise AssertionError("o Telegram nao podia ser chamado")

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", nao_devia)
        client, _app = web
        resp = client.post(
            "/system/telegram/topico", data={"qual": "error_topic_id"}, follow_redirects=True
        )
        assert "configure" in resp.text.lower()

    def test_falha_de_rede_nao_grava_nada(self, web, monkeypatch):
        from app.api import rotas_topicos

        def explode(*a, **k):
            raise httpx.ConnectError("sem rede")

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", explode)
        client, app = web
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "error_chat_id", "-100999")
            s.commit()
        resp = client.post(
            "/system/telegram/topico", data={"qual": "error_topic_id"}, follow_redirects=True
        )
        with app.state.sf() as s:
            assert get_setting(s, "error_topic_id") in (None, "")
        assert "nao deu" in resp.text.lower()


class TestCadastroAbreOTopicoSozinho:
    """`create_search` actually calls `_abrir_topico_da_busca`."""

    def test_a_busca_criada_pelo_painel_ja_vem_com_topico(self, web, monkeypatch):
        from app.api import rotas_topicos
        from tests.fakes import FakeWallapopClient, item

        monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 42)
        client, app = web
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "telegram_chat_id", "-100999")
            s.commit()
        app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])
        client.post(
            "/searches",
            data={
                "name": "iPhone 13 Pro",
                "url": "https://es.wallapop.com/search?keywords=iphone+13+pro",
                "chat_id": "",
                "min_score": "70",
                "interval_minutes": "5",
                "price_drop_pct": "10",
                "profile_key": "generico",
            },
        )
        with app.state.sf() as s:
            assert s.query(Search).one().telegram_topic_id == 42


class TestEncerrarNoArquivamento:
    """Archiving a search closes only the topic that it owns."""

    def test_topico_exclusivo_e_devolvido_para_fechar(self, sf):
        from app.api import rotas_topicos

        with sf() as s:
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, busca) == ("-100999", 12)

    def test_busca_sem_topico_proprio_nao_fecha_nada(self, sf):
        from app.api import rotas_topicos

        with sf() as s:
            busca = make_search(s, chat_id="-100999")
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, busca) is None

    def test_o_topico_global_nunca_e_fechado(self, sf):
        """The global topic is shared and never closed."""
        from app.api import rotas_topicos

        with sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            set_setting(s, "telegram_topic_id", "5")
            busca = make_search(s, chat_id="", telegram_topic_id=5)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, busca) is None

    def test_o_topico_de_alarmes_nunca_e_fechado(self, sf):
        from app.api import rotas_topicos

        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            set_setting(s, "error_topic_id", "2")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=2)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, busca) is None

    def test_o_topico_de_rotina_nunca_e_fechado(self, sf):
        """The routine topic is shared too and never closed."""
        from app.api import rotas_topicos

        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            set_setting(s, "rotina_topic_id", "3")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=3)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, busca) is None

    def test_topico_compartilhado_com_outra_busca_viva_nao_fecha(self, sf):
        """Two searches may share one topic."""
        from app.api import rotas_topicos

        with sf() as s:
            uma = make_search(s, chat_id="-100999", telegram_topic_id=12)
            make_search(s, chat_id="-100999", telegram_topic_id=12)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, uma) is None

    def test_busca_ja_arquivada_nao_conta_como_compartilhamento(self, sf):
        from app.api import rotas_topicos

        with sf() as s:
            uma = make_search(s, chat_id="-100999", telegram_topic_id=12)
            make_search(s, chat_id="-100999", telegram_topic_id=12, archived=True)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, uma) == ("-100999", 12)

    def test_mesmo_numero_de_topico_noutro_chat_nao_conta(self, sf):
        """`message_thread_id` is sequential per group."""
        from app.api import rotas_topicos

        with sf() as s:
            uma = make_search(s, chat_id="-100999", telegram_topic_id=12)
            make_search(s, chat_id="-100888", telegram_topic_id=12)
            s.commit()
            assert rotas_topicos._topico_a_fechar(s, uma) == ("-100999", 12)

    def test_arquivar_cancela_a_fila_pendente_daquela_busca(self, web):
        """Otherwise queued alerts would fail against the closed topic."""
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
            s.commit()
            busca_id = busca.id
        client.post(f"/searches/{busca_id}/archive", data={"topico": "manter"})
        with app.state.sf() as s:
            n = s.query(Notification).filter(Notification.reason == "new").one()
            assert n.status == "failed"
            assert "arquivada" in (n.error or "")

    def test_apagar_nao_fura_a_guarda_pela_rota(self, web, monkeypatch):
        """`apagar` decides how to close, never whether; tested through the route."""
        from app.api import rotas_arquivo

        chamadas = []
        monkeypatch.setattr(
            rotas_arquivo, "fechar_topico", lambda *a, **k: chamadas.append(k) or True
        )
        client, app = web
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "telegram_chat_id", "-100999")
            set_setting(s, "telegram_topic_id", "5")
            busca = make_search(s, chat_id="", telegram_topic_id=5)
            s.commit()
            busca_id = busca.id
        client.post(f"/searches/{busca_id}/archive", data={"topico": "apagar"})
        assert chamadas == []  # the global topic was left alone
        with app.state.sf() as s:
            assert s.get(Search, busca_id).archived is True


class TestAsTresSaidasDoArquivamento:
    """The positive side of archiving: each select option reaches Telegram.

    Negative tests alone would pass if the call vanished, and deleting a topic is
    irreversible.
    """

    def _cenario(self, app, monkeypatch):
        """Search with its own exclusive topic, so no guard blocks the route."""
        from app.api import rotas_arquivo

        chamadas = []
        monkeypatch.setattr(
            rotas_arquivo,
            "fechar_topico",
            lambda token, chat, topico, **k: (
                chamadas.append((chat, topico, k.get("apagar"))) or True
            ),
        )
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            s.commit()
            return busca.id, chamadas

    def test_manter_nao_fecha_o_topico(self, web, monkeypatch):
        client, app = web
        sid, chamadas = self._cenario(app, monkeypatch)
        client.post(f"/searches/{sid}/archive", data={"topico": "manter"})
        assert chamadas == []

    def test_arquivar_fecha_preservando_o_historico(self, web, monkeypatch):
        client, app = web
        sid, chamadas = self._cenario(app, monkeypatch)
        client.post(f"/searches/{sid}/archive", data={"topico": "arquivar"})
        assert chamadas == [("-100999", 12, False)]

    def test_apagar_apaga_de_verdade(self, web, monkeypatch):
        """The route must really delete, not just archive."""
        client, app = web
        sid, chamadas = self._cenario(app, monkeypatch)
        client.post(f"/searches/{sid}/archive", data={"topico": "apagar"})
        assert chamadas == [("-100999", 12, True)]

    def test_o_recado_confirma_o_que_foi_feito_com_o_topico(self, web, monkeypatch):
        """The flash message reports what happened to the topic."""
        client, app = web
        sid, _chamadas = self._cenario(app, monkeypatch)
        resp = client.post(
            f"/searches/{sid}/archive", data={"topico": "apagar"}, follow_redirects=True
        )
        flash = resp.text.split('class="flash">')[1].split("</div>")[0]
        assert "apagado" in flash.lower()


class TestPainel:
    def test_salvar_o_forum_grava_as_quatro_chaves(self, web):
        client, app = web
        client.post(
            "/system/telegram",
            data={
                "telegram_token": "T",
                "error_chat_id": "-100999",
                "telegram_chat_id": "-1001234567890",
                "telegram_topic_id": "5",
                "error_topic_id": "2",
                "rotina_topic_id": "3",
            },
        )
        with app.state.sf() as s:
            assert get_setting(s, "telegram_chat_id") == "-1001234567890"
            assert get_setting(s, "telegram_topic_id") == "5"
            assert get_setting(s, "error_topic_id") == "2"
            assert get_setting(s, "rotina_topic_id") == "3"

    def test_chat_id_da_busca_deixa_de_ser_obrigatorio(self, web):
        """An empty chat_id means the global forum, so the form must not require it."""
        client, _app = web
        pagina = client.get("/searches").text
        campo = pagina.split('name="chat_id"')[1].split(">")[0]
        assert "required" not in campo

    def test_a_lista_mostra_o_topico_de_cada_busca(self, web):
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="iPhone 13 Pro", telegram_topic_id=42)
            s.commit()
        assert "42" in client.get("/searches").text


class TestOZeroSobreviveNoJinja:
    """`0` and `None` are both falsy in Jinja, and the template must tell them apart.

    Otherwise a root search shows as inherited, and saving the edit form turns 0
    into NULL.
    """

    def _linha(self, client, nome):
        """The whole `<li>` of the search (row plus editor)."""
        pagina = client.get("/searches").text
        return next(
            linha
            for linha in pagina.split('<li class="b"')
            if f'data-nome="{nome.lower()}"' in linha
        )

    def test_busca_na_raiz_nao_herda_o_global_nem_ganha_o_botao_criar(self, web):
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="Busca Na Raiz Z", telegram_topic_id=0)
            s.commit()
        linha = self._linha(client, "Busca Na Raiz Z")
        # `is none`, not `not ...`: root (0) must not offer to create a topic.
        assert "Criar tópico" not in linha
        assert 'name="telegram_topic_id" value="0"' in linha

    def test_o_campo_de_edicao_traz_o_zero_e_nao_vazio(self, web):
        """What the screen shows is what the next POST saves."""
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="Busca Na Raiz W", telegram_topic_id=0)
            s.commit()
        linha = self._linha(client, "Busca Na Raiz W")
        campo = linha.split('name="telegram_topic_id"')[1].split(">")[0]
        assert 'value="0"' in campo


class TestCampoDoTopicoNaRota:
    """Goes through the POST and checks what was stored."""

    def _busca(self, app):
        with app.state.sf() as s:
            busca = make_search(s, chat_id="", name="iPhone")
            s.commit()
            return busca.id

    def _editar(self, client, sid, topico):
        return client.post(
            f"/searches/{sid}/update",
            data={
                "name": "iPhone",
                "chat_id": "",
                "min_score": "70",
                "interval_minutes": "5",
                "price_drop_pct": "10",
                "profile_key": "generico",
                "telegram_topic_id": topico,
            },
        )

    def test_zero_digitado_e_gravado_como_zero(self, web):
        """The screen promises that 0 posts to the group root."""
        client, app = web
        sid = self._busca(app)
        self._editar(client, sid, "0")
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id == 0

    def test_vazio_e_gravado_como_null(self, web):
        client, app = web
        sid = self._busca(app)
        self._editar(client, sid, "")
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id is None

    def test_numero_e_gravado_como_numero(self, web):
        client, app = web
        sid = self._busca(app)
        self._editar(client, sid, "42")
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id == 42

    def test_lixo_nao_derruba_o_formulario(self, web):
        client, app = web
        sid = self._busca(app)
        resp = self._editar(client, sid, "abc")
        assert resp.status_code in (200, 303)
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id is None

    def test_zero_gravado_chega_na_raiz_e_nao_no_global(self, web):
        """End to end: 0 survives route, routing and payload."""
        from app.telegram import _com_topico, resolve_route

        client, app = web
        sid = self._busca(app)
        with app.state.sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            set_setting(s, "telegram_topic_id", "5")
            s.commit()
        self._editar(client, sid, "0")
        with app.state.sf() as s:
            chat, topico = resolve_route(s, s.get(Search, sid))
        assert chat == "-100999"
        assert "message_thread_id" not in _com_topico({"chat_id": chat}, topico)


class TestTrocarDeChatLimpaOTopico:
    """Changing the chat clears the topic, which belongs to the old group.

    Keeping it would permanently fail with "message thread not found".
    """

    def _editar(self, client, sid, chat, topico):
        return client.post(
            f"/searches/{sid}/update",
            data={
                "name": "iPhone",
                "chat_id": chat,
                "min_score": "70",
                "interval_minutes": "5",
                "price_drop_pct": "10",
                "profile_key": "generico",
                "telegram_topic_id": topico,
            },
        )

    def test_trocar_o_chat_zera_o_topico_digitado(self, web):
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            s.commit()
            sid = busca.id
        self._editar(client, sid, "-100888", "12")
        with app.state.sf() as s:
            gravada = s.get(Search, sid)
            assert gravada.chat_id == "-100888"
            assert gravada.telegram_topic_id is None

    def test_o_dono_e_avisado_da_limpeza(self, web):
        """The user is told that the topic was cleared."""
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            s.commit()
            sid = busca.id
        resp = client.post(
            f"/searches/{sid}/update",
            data={
                "name": "iPhone",
                "chat_id": "-100888",
                "min_score": "70",
                "interval_minutes": "5",
                "price_drop_pct": "10",
                "profile_key": "generico",
                "telegram_topic_id": "12",
            },
            follow_redirects=True,
        )
        flash = resp.text.split('class="flash">')[1].split("</div>")[0]
        assert "topico" in flash.lower() and "chat" in flash.lower()

    def test_sem_trocar_o_chat_o_topico_digitado_vale(self, web):
        """Without a chat change, the typed topic applies."""
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, chat_id="-100888", telegram_topic_id=12)
            s.commit()
            sid = busca.id
        self._editar(client, sid, "-100888", "77")
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id == 77


class TestBotaoCriarSomeParaSensor:
    """Sensor searches never notify, so they get no "create topic" button."""

    def test_lista_nao_mostra_criar_para_busca_sensor(self, web):
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="Busca Sensor X", notify_enabled=False)
            s.commit()
        pagina = client.get("/searches").text
        linha = pagina.split('data-nome="busca sensor x"')[1].split("</li>")[0]
        assert "Criar tópico" not in linha

    def test_lista_mostra_criar_para_busca_normal_sem_topico(self, web):
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="Busca Normal Y")
            s.commit()
        pagina = client.get("/searches").text
        linha = pagina.split('data-nome="busca normal y"')[1].split("</li>")[0]
        assert "Criar tópico" in linha


class TestRotaTopicoRecusaSensorComMensagemHonesta:
    """The route explains that sensor searches get no topic."""

    def test_post_topico_em_busca_sensor_menciona_sensor(self, web):
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, notify_enabled=False)
            s.commit()
            busca_id = busca.id
        resp = client.post(f"/searches/{busca_id}/topico", follow_redirects=True)
        # "sensor" also appears in the table, so check the flash message only.
        flash = resp.text.split('class="flash">')[1].split("</div>")[0]
        assert "sensor" in flash.lower()


class TestRotulosDoTelegramSaoVisiveis:
    """Topic fields need real `<label for>` elements, not only placeholders."""

    def test_cada_campo_do_telegram_tem_label_associado(self, web):
        client, _app = web
        pagina = client.get("/system").text
        campos = [
            "telegram_token",
            "telegram_chat_id",
            "telegram_topic_id",
            "error_chat_id",
            "error_topic_id",
            "rotina_topic_id",
        ]
        for campo in campos:
            assert f'id="{campo}"' in pagina, f"input sem id: {campo}"
            assert f'<label for="{campo}">' in pagina, f"sem label: {campo}"
