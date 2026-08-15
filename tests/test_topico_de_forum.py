"""O alerta fala dentro de um tópico do fórum, e não só na raiz do grupo.

Uma classe por armadilha, porque cada uma delas custou um defeito em
produção no projeto irmão (scrapper-olx-ai, migração 041) e nenhuma é óbvia
lendo só o código.
"""
import json

from app.models import Analysis, Notification, Search
from app.settings_store import set_setting
from app.telegram import resolve_route, _com_topico, enqueue_alert, notify_ops
from tests.factories import make_listing, make_search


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
