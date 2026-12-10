"""Creating, naming, closing and reopening forum topics (app/telegram_topicos.py)."""

import httpx
import pytest

from app.models import Search
from app.settings_store import set_setting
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
from tests.factories import make_search
from tests.test_telegram import _R, FakeHttp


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

    def test_sem_escolher_a_acao_o_topico_e_fechado(self):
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
