"""O alerta fala dentro de um tópico do fórum, e não só na raiz do grupo.

Uma classe por armadilha, porque cada uma delas custou um defeito em
produção no projeto irmão (scrapper-olx-ai, migração 041) e nenhuma é óbvia
lendo só o código.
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
    chat_e_forum,
    criar_topico,
    fechar_topico,
    limpar_nome,
)
from tests.factories import make_listing, make_search
from tests.test_telegram import FakeHttp, _R


def _analise(anuncio):
    return Analysis(listing_id=anuncio.id, trigger="new", score=85,
                    deal_confirmed=True, verdict="otimo preco",
                    extracted=json.dumps({}), risk_flags="[]")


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
            n = Notification(listing_id=anuncio.id, search_id=busca.id,
                             chat_id="-100200300", topic_id=7,
                             reason="new", text="oi")
            s.add(n)
            s.commit()
            assert s.get(Notification, n.id).topic_id == 7

    def test_sem_topico_as_duas_colunas_sao_nulas(self, sf):
        """NULL é "fala na raiz do grupo", que é o que toda linha de hoje faz."""
        with sf() as s:
            busca = make_search(s)
            s.commit()
            assert busca.telegram_topic_id is None


class TestHeranca:
    """O tópico só cai para o global quando o CHAT também cai."""

    def _global(self, s, chat="-100999", topico="5"):
        set_setting(s, "telegram_chat_id", chat)
        set_setting(s, "telegram_topic_id", topico)

    def test_busca_sem_chat_proprio_herda_chat_e_topico_globais(self, sf):
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", 5)

    def test_topico_da_busca_vence_o_global_no_mesmo_chat(self, sf):
        """O caso de uso central: um fórum só, um tópico por busca."""
        with sf() as s:
            self._global(s)
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            assert resolve_route(s, busca) == ("-100999", 12)

    def test_chat_proprio_nao_herda_o_topico_global(self, sf):
        """A borda que mais importa: o id de um tópico não vale noutro grupo.

        Herdar mandaria o `message_thread_id` de um grupo para dentro de
        outro. O Telegram responde "message thread not found", que é falha
        PERMANENTE de destino — a busca ficaria muda para sempre.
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
        """`settings` guarda texto e o campo é digitado à mão no painel.

        Levantar aqui derrubaria o enfileiramento da varredura inteira; cair
        para a raiz é visível e inofensivo.
        """
        with sf() as s:
            self._global(s, topico="tópico do iphone")
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)

    def test_zero_conta_como_raiz(self, sf):
        """`0` não é um tópico: é o pedido explícito de falar na raiz."""
        with sf() as s:
            self._global(s, topico="0")
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)

    def test_sem_chat_global_configurado_o_destino_e_nulo(self, sf):
        with sf() as s:
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == (None, None)

    def test_topico_zero_na_propria_busca_conta_como_raiz(self, sf):
        """`0` na coluna é o pedido explícito de falar na raiz — e não pode
        ser confundido com "não configurado", que é o que herdaria o global."""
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
        """Um `message_thread_id` é sempre positivo; negativo é lixo digitado."""
        with sf() as s:
            self._global(s, topico="-1")
            busca = make_search(s, chat_id="")
            assert resolve_route(s, busca) == ("-100999", None)


class TestPayload:
    """`message_thread_id` entra quando há tópico, e some quando não há."""

    def test_sem_topico_a_chave_nem_aparece(self):
        """Em grupo comum, mandar a chave (mesmo nula) recusa a mensagem."""
        assert _com_topico({"chat_id": "-1"}, None) == {"chat_id": "-1"}
        assert "message_thread_id" not in _com_topico({"chat_id": "-1"}, None)

    def test_com_topico_a_chave_entra_como_inteiro(self):
        assert _com_topico({"chat_id": "-1"}, 7) == {
            "chat_id": "-1", "message_thread_id": 7}

    def test_texto_com_espaco_ainda_vale(self):
        """O valor vem de três origens (coluna do banco, `settings` e campo
        colado à mão no painel), e uma delas chega com espaço."""
        assert _com_topico({}, " 42 ") == {"message_thread_id": 42}

    def test_lixo_cai_para_a_raiz_sem_derrubar_o_envio(self):
        assert _com_topico({"chat_id": "-1"}, "abc") == {"chat_id": "-1"}

    def test_zero_e_vazio_contam_como_raiz(self):
        assert _com_topico({}, 0) == {}
        assert _com_topico({}, "") == {}
        assert _com_topico({}, "0") == {}

    def test_o_payload_original_nao_e_mutado(self):
        """`_send` monta o payload da foto e o do texto a partir da mesma
        base; mutar em vez de copiar contaminaria a segunda tentativa."""
        base = {"chat_id": "-1"}
        _com_topico(base, 7)
        assert base == {"chat_id": "-1"}


class TestEnfileiramento:
    def test_o_enfileiramento_congela_o_topico_junto_com_o_chat(self, sf):
        """Snapshot, igual ao `search_id` ao lado: mudar o cadastro depois não
        pode reescrever o destino do que já está na fila."""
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
        """Linha sem chat não tem como ser entregue: ela só entupiria a fila
        e queimaria 5 tentativas por anúncio."""
        with sf() as s:
            busca = make_search(s, chat_id="")
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
            s.commit()
            assert s.query(Notification).count() == 0


class TestDedup:
    """A memória de "já avisei este anúncio" é por (anúncio, busca), NUNCA
    por tópico. Pôr o tópico na chave faria qualquer reorganização do fórum
    devolver o acervo inteiro para a fila."""

    def test_a_chave_unica_nao_conhece_o_topico(self, sf):
        from sqlalchemy import inspect
        with sf() as s:
            indices = inspect(s.get_bind()).get_indexes("notifications")
        unico = next(i for i in indices
                     if i["name"] == "ix_notifications_listing_search")
        assert unico["column_names"] == ["listing_id", "search_id"]
        # `is True` falharia aqui: o dialeto SQLite do SQLAlchemy reflete
        # `unique` como inteiro (0/1), não como bool — checagem por
        # veracidade, não por identidade.
        assert bool(unico["unique"]) is True

    def test_mudar_o_topico_nao_devolve_o_anuncio_para_a_fila(self, sf):
        """O mesmo par (anúncio, busca) reaproveita a linha existente, com o
        tópico novo — e não cria uma segunda notificação."""
        with sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            busca = make_search(s, chat_id="", telegram_topic_id=12)
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
            s.commit()

            busca.telegram_topic_id = 77
            enqueue_alert(s, anuncio, _analise(anuncio), "price_drop", busca)
            s.commit()

            n = s.query(Notification).one()   # UMA linha, não duas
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
        """Rotina diária num canal de alarme é como o alarme deixa de ser lido."""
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
    """Tópico fechado não pode calar as outras buscas do mesmo grupo.

    Um fórum concentra num chat só o que antes eram N grupos: tratar tópico
    fechado como chat morto calaria TODAS as buscas do grupo.
    """

    @pytest.mark.parametrize("erro", [
        "Bad Request: message thread not found",
        "Bad Request: TOPIC_CLOSED",
        "Bad Request: TOPIC_DELETED",
    ])
    def test_os_tres_erros_sao_reconhecidos_como_do_topico(self, erro):
        assert _falha_e_do_topico(erro) is True

    @pytest.mark.parametrize("erro", [
        "Forbidden: bot was kicked from the supergroup chat",
        "Bad Request: chat not found",
        "Forbidden: bot is not a member of the supergroup chat",
    ])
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
        http = FakeHttp([recusa, recusa])   # sendPhoto e sendMessage
        TelegramSender(sf, http=http, sleep=lambda _s: None).step()
        with sf() as s:
            n = s.query(Notification).filter(
                Notification.reason == "new").one()
            assert n.status == "failed"
            assert n.attempts == 1          # e não 5

    def test_topico_quebrado_avisa_ops_uma_vez_por_dia(self, sf):
        with sf() as s:
            self._fila(s)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]),
                       sleep=lambda _s: None).step()
        with sf() as s:
            alarmes = s.query(Notification).filter(
                Notification.reason == "ops").all()
            assert len(alarmes) == 1
            assert "12" in alarmes[0].text
            assert get_setting(s, "alarme_topico:-100999:12") == today_madrid()

    def test_a_chave_do_alarme_inclui_o_topico(self, sf):
        """Com fórum, dois tópicos do mesmo chat são destinos diferentes: uma
        chave só por chat calaria o aviso do segundo."""
        with sf() as s:
            set_setting(s, "alarme_topico:-100999:12", today_madrid())
            self._fila(s, topico=13)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]),
                       sleep=lambda _s: None).step()
        with sf() as s:
            assert s.query(Notification).filter(
                Notification.reason == "ops").count() == 1

    def test_falha_do_chat_continua_com_as_5_tentativas(self, sf):
        """Chat quebrado não é tópico quebrado: o caminho antigo continua."""
        with sf() as s:
            self._fila(s)
        recusa = _R({"ok": False, "description": "Bad Request: chat not found"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]),
                       sleep=lambda _s: None).step()
        with sf() as s:
            n = s.query(Notification).filter(
                Notification.reason == "new").one()
            assert n.status == "pending" and n.attempts == 1

    def test_erro_de_topico_em_linha_sem_topico_nao_e_falha_de_topico(self, sf):
        """Sem `topic_id`, o problema é outro e o diagnóstico erraria."""
        with sf() as s:
            self._fila(s, topico=None)
        recusa = _R({"ok": False, "description": "Bad Request: TOPIC_CLOSED"})
        TelegramSender(sf, http=FakeHttp([recusa, recusa]),
                       sleep=lambda _s: None).step()
        with sf() as s:
            n = s.query(Notification).filter(
                Notification.reason == "new").one()
            assert n.status == "pending"


class TestEnvio:
    def test_o_topico_entra_nos_dois_payloads(self, sf):
        """sendPhoto e sendMessage: o fallback de texto não pode perder o
        tópico e cair na raiz."""
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            anuncio = make_listing(s, busca, image_url="http://x/y.jpg")
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
            s.commit()
        http = FakeHttp([_R({"ok": False, "description": "photo invalid"}),
                         _R({"ok": True})])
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
        """No fórum, a mensagem do tópico General chega SEM
        `message_thread_id`."""
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            s.commit()
        http = FakeHttp([_R({"ok": True, "result": [self._update()]})])
        CommandPoller(sf, http=http).step()
        with sf() as s:
            assert s.query(Notification).one().topic_id is None


class TestNomeDoTopico:
    def test_emoji_sai_do_nome(self):
        """O Telegram desenha um ícone PRÓPRIO ao lado do nome; emoji no
        texto fica duplicado."""
        assert limpar_nome("📱 iPhone 13 Pro") == "iPhone 13 Pro"
        assert limpar_nome("MacBook 💻 Air") == "MacBook Air"

    def test_nome_normal_passa_intacto(self):
        assert limpar_nome("iPhone 13 Pro") == "iPhone 13 Pro"

    def test_corta_em_128_que_e_o_limite_da_api(self):
        """Cortar é melhor do que ver o cadastro falhar por um apelido longo."""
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
        http = FakeHttp([_R({"ok": True,
                             "result": {"message_thread_id": 42}})])
        assert criar_topico("T", "-100999", "iPhone 13 Pro", http=http) == 42
        assert http.calls[0]["json"]["name"] == "iPhone 13 Pro"
        assert "icon_custom_emoji_id" not in http.calls[0]["json"]

    def test_criar_topico_limpa_o_emoji_do_nome(self):
        http = FakeHttp([_R({"ok": True,
                             "result": {"message_thread_id": 42}})])
        criar_topico("T", "-100999", "📱 iPhone", http=http)
        assert http.calls[0]["json"]["name"] == "iPhone"

    def test_bot_sem_direito_devolve_none_em_vez_de_levantar(self):
        """Sem `can_manage_topics` o Telegram responde 400; o cadastro da
        busca não pode cair por isso."""
        http = FakeHttp([_R({"ok": False,
                             "description": "Bad Request: not enough rights"})])
        assert criar_topico("T", "-100999", "iPhone", http=http) is None

    def test_nome_vazio_nao_chega_a_chamar_a_api(self):
        http = FakeHttp([])
        assert criar_topico("T", "-100999", "📱", http=http) is None
        assert http.calls == []


class TestEncerrarTopico:
    """Encerrar o tópico tem dois modos, e o padrão preserva o histórico."""

    def test_o_padrao_arquiva(self):
        http = FakeHttp([_R({"ok": True, "result": True})])
        assert fechar_topico("T", "-100999", 12, http=http) is True
        assert http.calls[0]["url"].endswith("/closeForumTopic")

    def test_apagar_e_escolha_declarada(self):
        """`deleteForumTopic` leva o histórico de alertas junto, que é a prova
        de "o bot me avisou deste anúncio, nesta hora, por este preço"."""
        http = FakeHttp([_R({"ok": True, "result": True})])
        assert fechar_topico("T", "-100999", 12, apagar=True, http=http) is True
        assert http.calls[0]["url"].endswith("/deleteForumTopic")

    def test_o_topico_vai_no_payload_como_inteiro(self):
        http = FakeHttp([_R({"ok": True, "result": True})])
        fechar_topico("T", "-100999", 12, http=http)
        assert http.calls[0]["json"] == {"chat_id": "-100999",
                                         "message_thread_id": 12}

    def test_falha_devolve_false_sem_levantar(self):
        http = FakeHttp([_R({"ok": False,
                             "description": "TOPIC_DELETED"})])
        assert fechar_topico("T", "-100999", 12, http=http) is False


class FakeHttpQueCai:
    """Um `http` cujo POST estoura, como rede fora de verdade.

    O `FakeHttp` dos outros testes sempre devolve resposta, entao nenhum deles
    exercita a promessa de "nunca levanta" — a suite passava com ela quebrada.
    """

    def __init__(self):
        self.calls = []

    def post(self, url, json=None):
        self.calls.append({"url": url, "json": json})
        raise httpx.ConnectTimeout("sem rede")


class TestNuncaLevanta:
    """Falha vira valor de retorno, nunca excecao: estas funcoes rodam no
    caminho do cadastro de uma busca."""

    def test_chat_e_forum_com_rede_fora(self):
        assert chat_e_forum("T", "-100999", http=FakeHttpQueCai()) is False

    def test_criar_topico_com_rede_fora(self):
        assert criar_topico("T", "-100999", "iPhone", http=FakeHttpQueCai()) is None

    def test_fechar_topico_com_rede_fora(self):
        assert fechar_topico("T", "-100999", 12, http=FakeHttpQueCai()) is False

    def test_result_nao_dict_nao_levanta(self):
        assert chat_e_forum("T", "-1", http=FakeHttp([_R({"ok": True, "result": True})])) is False
        assert criar_topico("T", "-1", "x", http=FakeHttp([_R({"ok": True, "result": [1, 2]})])) is None

    def test_topico_nao_numerico_nao_levanta(self):
        assert fechar_topico("T", "-1", "abc", http=FakeHttp([])) is False


class TestCriacaoDoTopico:
    def test_a_busca_nasce_com_topico_quando_o_chat_e_forum(self, sf, monkeypatch):
        import app.api.routes as rotas
        monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas, "criar_topico", lambda *a, **k: 42)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "telegram_chat_id", "-100999")
            busca = make_search(s, chat_id="", name="iPhone 13 Pro")
            s.commit()
            busca_id = busca.id
        assert rotas._abrir_topico_da_busca(sf, busca_id) == 42
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 42

    def test_grupo_comum_nao_ganha_topico(self, sf, monkeypatch):
        import app.api.routes as rotas
        monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: False)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999")
            s.commit()
            busca_id = busca.id
        assert rotas._abrir_topico_da_busca(sf, busca_id) is None

    def test_falha_de_rede_nao_derruba_o_cadastro(self, sf, monkeypatch):
        """A busca nasce SEM tópico e fala na raiz do grupo — nunca some."""
        import app.api.routes as rotas

        def explode(*a, **k):
            raise httpx.ConnectError("sem rede")

        monkeypatch.setattr(rotas, "chat_e_forum", explode)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999")
            s.commit()
            busca_id = busca.id
        assert rotas._abrir_topico_da_busca(sf, busca_id) is None
        with sf() as s:
            assert s.get(Search, busca_id) is not None       # a busca ficou
            assert s.get(Search, busca_id).telegram_topic_id is None

    def test_busca_que_ja_tem_topico_nao_ganha_outro(self, sf, monkeypatch):
        import app.api.routes as rotas
        monkeypatch.setattr(rotas, "criar_topico", lambda *a, **k: 99)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=42)
            s.commit()
            busca_id = busca.id
        assert rotas._abrir_topico_da_busca(sf, busca_id) is None
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 42

    def test_busca_sensor_nao_ganha_topico(self, sf, monkeypatch):
        """Sensor nunca notifica: um tópico dele seria um tópico eternamente
        vazio no fórum."""
        import app.api.routes as rotas
        monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas, "criar_topico", lambda *a, **k: 42)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", notify_enabled=False)
            s.commit()
            busca_id = busca.id
        assert rotas._abrir_topico_da_busca(sf, busca_id) is None

    def test_topico_zero_nao_ganha_topico_automatico(self, sf, monkeypatch):
        """A guarda de ENTRADA. `0` e "raiz do grupo", dito de proposito:
        criar um topico aqui desfaria em silencio a escolha do dono. Por
        truthiness o 0 cairia junto com o NULL, e e assim que o defeito
        nasceu no projeto irmao."""
        import app.api.routes as rotas
        monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas, "criar_topico", lambda *a, **k: 99)
        with sf() as s:
            set_setting(s, "telegram_token", "T")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=0)
            s.commit()
            busca_id = busca.id
        assert rotas._abrir_topico_da_busca(sf, busca_id) is None
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 0

    def test_raiz_escolhida_durante_a_criacao_nao_e_sobrescrita(self, sf, monkeypatch):
        """A guarda da GRAVACAO de volta. Entre a leitura e a escrita corre uma
        chamada de rede, e nela cabe o dono escolhendo a raiz pelo painel —
        truthiness sobrescreveria a escolha com o topico recem-criado."""
        import app.api.routes as rotas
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

        monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: True)
        monkeypatch.setattr(rotas, "criar_topico", o_dono_escolhe_a_raiz_no_meio)
        rotas._abrir_topico_da_busca(sf, busca_id)
        with sf() as s:
            assert s.get(Search, busca_id).telegram_topic_id == 0


class TestEncerrarNoArquivamento:
    """Arquivar a busca encerra o tópico que ela abriu — e só esse."""

    def test_topico_exclusivo_e_devolvido_para_fechar(self, sf):
        import app.api.routes as rotas
        with sf() as s:
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            s.commit()
            assert rotas._topico_a_fechar(s, busca) == ("-100999", 12)

    def test_busca_sem_topico_proprio_nao_fecha_nada(self, sf):
        import app.api.routes as rotas
        with sf() as s:
            busca = make_search(s, chat_id="-100999")
            s.commit()
            assert rotas._topico_a_fechar(s, busca) is None

    def test_o_topico_global_nunca_e_fechado(self, sf):
        """Ele é de todo mundo: fechá-lo calaria o painel inteiro."""
        import app.api.routes as rotas
        with sf() as s:
            set_setting(s, "telegram_chat_id", "-100999")
            set_setting(s, "telegram_topic_id", "5")
            busca = make_search(s, chat_id="", telegram_topic_id=5)
            s.commit()
            assert rotas._topico_a_fechar(s, busca) is None

    def test_o_topico_de_alarmes_nunca_e_fechado(self, sf):
        import app.api.routes as rotas
        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            set_setting(s, "error_topic_id", "2")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=2)
            s.commit()
            assert rotas._topico_a_fechar(s, busca) is None

    def test_o_topico_de_rotina_nunca_e_fechado(self, sf):
        """Gemeo do de alarmes. Os dois topicos de ops vivem no mesmo chat e
        sao de todo mundo: fechar qualquer um deles calaria o painel."""
        import app.api.routes as rotas
        with sf() as s:
            set_setting(s, "error_chat_id", "-100999")
            set_setting(s, "rotina_topic_id", "3")
            busca = make_search(s, chat_id="-100999", telegram_topic_id=3)
            s.commit()
            assert rotas._topico_a_fechar(s, busca) is None

    def test_topico_compartilhado_com_outra_busca_viva_nao_fecha(self, sf):
        """Duas buscas no mesmo tópico é configuração legítima (ex.: "iPhone
        13" e "iPhone 14" no tópico "iPhone")."""
        import app.api.routes as rotas
        with sf() as s:
            uma = make_search(s, chat_id="-100999", telegram_topic_id=12)
            make_search(s, chat_id="-100999", telegram_topic_id=12)
            s.commit()
            assert rotas._topico_a_fechar(s, uma) is None

    def test_busca_ja_arquivada_nao_conta_como_compartilhamento(self, sf):
        import app.api.routes as rotas
        with sf() as s:
            uma = make_search(s, chat_id="-100999", telegram_topic_id=12)
            make_search(s, chat_id="-100999", telegram_topic_id=12,
                        archived=True)
            s.commit()
            assert rotas._topico_a_fechar(s, uma) == ("-100999", 12)

    def test_mesmo_numero_de_topico_noutro_chat_nao_conta(self, sf):
        """O `message_thread_id` é sequencial POR GRUPO: o tópico 12 de um
        fórum não tem relação nenhuma com o tópico 12 de outro."""
        import app.api.routes as rotas
        with sf() as s:
            uma = make_search(s, chat_id="-100999", telegram_topic_id=12)
            make_search(s, chat_id="-100888", telegram_topic_id=12)
            s.commit()
            assert rotas._topico_a_fechar(s, uma) == ("-100999", 12)

    def test_arquivar_cancela_a_fila_pendente_daquela_busca(self, web):
        """Sem isto, a fila da busca arquivada continuaria sendo enviada — e,
        com o tópico agora fechado, cada linha viraria falha."""
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, chat_id="-100999", telegram_topic_id=12)
            anuncio = make_listing(s, busca)
            enqueue_alert(s, anuncio, _analise(anuncio), "new", busca)
            s.commit()
            busca_id = busca.id
        client.post(f"/searches/{busca_id}/archive", data={"topico": "manter"})
        with app.state.sf() as s:
            n = s.query(Notification).filter(
                Notification.reason == "new").one()
            assert n.status == "failed"
            assert "arquivada" in (n.error or "")

    def test_apagar_nao_fura_a_guarda_pela_rota(self, web, monkeypatch):
        """`apagar` decide COMO encerrar, nunca SE encerrar. Pela rota real,
        e nao chamando `_topico_a_fechar` direto: e na rota que a bandeira
        existe, entao e la que ela poderia furar a guarda."""
        import app.api.routes as rotas
        chamadas = []
        monkeypatch.setattr(rotas, "fechar_topico",
                            lambda *a, **k: chamadas.append(k) or True)
        client, app = web
        with app.state.sf() as s:
            set_setting(s, "telegram_token", "T")
            set_setting(s, "telegram_chat_id", "-100999")
            set_setting(s, "telegram_topic_id", "5")
            busca = make_search(s, chat_id="", telegram_topic_id=5)
            s.commit()
            busca_id = busca.id
        client.post(f"/searches/{busca_id}/archive", data={"topico": "apagar"})
        assert chamadas == []          # o topico global nao foi tocado
        with app.state.sf() as s:
            assert s.get(Search, busca_id).archived is True   # mas arquivou


class TestPainel:
    def test_salvar_o_forum_grava_as_quatro_chaves(self, web):
        client, app = web
        client.post("/system/telegram", data={
            "telegram_token": "T", "error_chat_id": "-100999",
            "telegram_chat_id": "-1001234567890", "telegram_topic_id": "5",
            "error_topic_id": "2", "rotina_topic_id": "3"})
        with app.state.sf() as s:
            assert get_setting(s, "telegram_chat_id") == "-1001234567890"
            assert get_setting(s, "telegram_topic_id") == "5"
            assert get_setting(s, "error_topic_id") == "2"
            assert get_setting(s, "rotina_topic_id") == "3"

    def test_chat_id_da_busca_deixa_de_ser_obrigatorio(self, web):
        """Vazio = fala no forum global. O formulario nao pode mais exigi-lo."""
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


class TestCampoDoTopicoNaRota:
    """Passa pelo POST e confere o que foi GRAVADO no banco.

    No projeto irmao o defeito atravessou 27 testes de unidade verdes: eles
    testavam o roteamento com valores que a rota nunca chegava a gravar. O
    teste que morde e o que percorre a rota inteira.
    """

    def _busca(self, app):
        with app.state.sf() as s:
            busca = make_search(s, chat_id="", name="iPhone")
            s.commit()
            return busca.id

    def _editar(self, client, sid, topico):
        return client.post(f"/searches/{sid}/update", data={
            "name": "iPhone", "chat_id": "", "min_score": "70",
            "interval_minutes": "5", "price_drop_pct": "10",
            "profile_key": "generico", "telegram_topic_id": topico})

    def test_zero_digitado_e_gravado_como_zero(self, web):
        """A tela promete "0 = fala na raiz do grupo". Se a rota gravar NULL,
        a promessa vira mentira e o alerta sai no topico global."""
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
        """A ponta a ponta: o 0 atravessa rota, roteamento e payload."""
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


class TestBotaoCriarSomeParaSensor:
    """Sensor (`notify_enabled=False`) nunca notifica, entao um topico dele
    seria um topico eternamente vazio no forum. O botao "criar" so pode
    aparecer para quem de fato pode ganhar um."""

    def test_lista_nao_mostra_criar_para_busca_sensor(self, web):
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="Busca Sensor X", notify_enabled=False)
            s.commit()
        pagina = client.get("/searches").text
        linha = pagina.split("Busca Sensor X")[1].split("</tr>")[0]
        assert "criar" not in linha

    def test_lista_mostra_criar_para_busca_normal_sem_topico(self, web):
        client, app = web
        with app.state.sf() as s:
            make_search(s, name="Busca Normal Y")
            s.commit()
        pagina = client.get("/searches").text
        linha = pagina.split("Busca Normal Y")[1].split("</tr>")[0]
        assert "criar" in linha


class TestRotaTopicoRecusaSensorComMensagemHonesta:
    """A guarda de verdade mora em `_abrir_topico_da_busca` (nao mexida
    aqui). O que a rota ganha e uma mensagem que diz o motivo real, em vez
    da generica de "confira o chat/token/permissao" quando o motivo nem
    tem a ver com nada disso."""

    def test_post_topico_em_busca_sensor_menciona_sensor(self, web):
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, notify_enabled=False)
            s.commit()
            busca_id = busca.id
        resp = client.post(f"/searches/{busca_id}/topico",
                           follow_redirects=True)
        # A busca sensor tambem aparece com "sensor" na coluna Papel da
        # tabela, entao procurar o texto solto na pagina inteira passaria
        # mesmo sem a mensagem certa. O que importa e o flash de aviso.
        flash = resp.text.split('class="flash">')[1].split("</div>")[0]
        assert "sensor" in flash.lower()


class TestRotulosDoTelegramSaoVisiveis:
    """Placeholder some quando o campo tem valor - com dois campos de
    topico preenchidos lado a lado, ninguem sabe qual e qual. O rotulo tem
    que ser um <label for="..."> de verdade, e nao so texto solto (que
    passaria mesmo se o "rotulo" estivesse escondido dentro de um
    placeholder)."""

    def test_cada_campo_do_telegram_tem_label_associado(self, web):
        client, _app = web
        pagina = client.get("/system").text
        campos = ["telegram_token", "telegram_chat_id", "telegram_topic_id",
                  "error_chat_id", "error_topic_id", "rotina_topic_id"]
        for campo in campos:
            assert f'id="{campo}"' in pagina, f"input sem id: {campo}"
            assert f'<label for="{campo}">' in pagina, f"sem label: {campo}"
