"""O alerta fala dentro de um tópico do fórum, e não só na raiz do grupo.

Uma classe por armadilha, porque cada uma delas custou um defeito em
produção no projeto irmão (scrapper-olx-ai, migração 041) e nenhuma é óbvia
lendo só o código.
"""
from app.models import Notification, Search
from tests.factories import make_listing, make_search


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
