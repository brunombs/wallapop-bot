"""Forum topics in the web panel: forms, routes and what archiving does."""

import httpx
import pytest

from app.models import Notification, Search
from app.settings_store import get_setting, set_setting
from app.telegram import (
    _com_topico,
    enqueue_alert,
    resolve_route,
)
from tests.factories import make_listing, make_search, make_unsaved_analysis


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

    @pytest.mark.parametrize(
        "chave_do_chat, chave_do_topico, topico_gravado, chat_da_busca, topico_da_busca",
        [
            # The global topic is shared and never closed.
            ("telegram_chat_id", "telegram_topic_id", "5", "", 5),
            ("error_chat_id", "error_topic_id", "2", "-100999", 2),
            # The routine topic is shared too and never closed.
            ("error_chat_id", "rotina_topic_id", "3", "-100999", 3),
        ],
        ids=[
            "o-topico-global-nunca-e-fechado",
            "o-topico-de-alarmes-nunca-e-fechado",
            "o-topico-de-rotina-nunca-e-fechado",
        ],
    )
    def test_topico_compartilhado_nunca_e_fechado(
        self, sf, chave_do_chat, chave_do_topico, topico_gravado, chat_da_busca, topico_da_busca
    ):
        from app.api import rotas_topicos

        with sf() as s:
            set_setting(s, chave_do_chat, "-100999")
            set_setting(s, chave_do_topico, topico_gravado)
            busca = make_search(s, chat_id=chat_da_busca, telegram_topic_id=topico_da_busca)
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
            enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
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

    @pytest.mark.parametrize(
        "escolha, apaga",
        [
            ("arquivar", False),
            # The route must really delete, not just archive.
            ("apagar", True),
        ],
        ids=["arquivar-fecha-preservando-o-historico", "apagar-apaga-de-verdade"],
    )
    def test_arquivar_ou_apagar_age_no_topico_conforme_a_escolha(
        self, web, monkeypatch, escolha, apaga
    ):
        client, app = web
        sid, chamadas = self._cenario(app, monkeypatch)
        client.post(f"/searches/{sid}/archive", data={"topico": escolha})
        assert chamadas == [("-100999", 12, apaga)]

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
        client, app = web
        with app.state.sf() as s:
            make_search(s)
            s.commit()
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

    @pytest.mark.parametrize(
        "digitado, gravado",
        [
            # The screen promises that 0 posts to the group root.
            ("0", 0),
            ("42", 42),
        ],
        ids=["zero-digitado-e-gravado-como-zero", "numero-e-gravado-como-numero"],
    )
    def test_numero_digitado_no_topico_e_gravado(self, web, digitado, gravado):
        client, app = web
        sid = self._busca(app)
        self._editar(client, sid, digitado)
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id == gravado

    def test_vazio_e_gravado_como_null(self, web):
        client, app = web
        sid = self._busca(app)
        self._editar(client, sid, "")
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id is None

    def test_lixo_nao_derruba_o_formulario(self, web):
        client, app = web
        sid = self._busca(app)
        resp = self._editar(client, sid, "abc")
        assert resp.status_code in (200, 303)
        with app.state.sf() as s:
            assert s.get(Search, sid).telegram_topic_id is None

    def test_zero_gravado_chega_na_raiz_e_nao_no_global(self, web):
        """End to end: 0 survives route, routing and payload."""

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
    """The route explains that price-only searches get no topic."""

    def test_post_topico_em_busca_sensor_menciona_sensor(self, web):
        client, app = web
        with app.state.sf() as s:
            busca = make_search(s, notify_enabled=False)
            s.commit()
            busca_id = busca.id
        resp = client.post(f"/searches/{busca_id}/topico", follow_redirects=True)
        # "sensor" also appears in the table, so check the flash message only.
        flash = resp.text.split('class="flash">')[1].split("</div>")[0]
        assert "coleta" in flash.lower()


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
