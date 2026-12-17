"""Restoring archived searches and creating the local twin search."""

from urllib.parse import unquote_plus

from app.models import Search
from app.settings_store import set_setting
from app.telegram_topicos import FALHOU, INEXISTENTE, REABERTO
from app.wallapop.client import WallapopError
from tests.fakes import FakeWallapopClient, item
from tests.test_api_searches import URL, _busca, _create

# ---------------------------------------------------------------- restore


def _arquivada(app, **kw):
    return _busca(app, archived=True, active=False, **kw)


def _com_token(app):
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "T")
        s.commit()


def test_busca_restaurada_volta_pausada(web):
    client, app = web
    sid = _arquivada(app, name="velha")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert resp.status_code == 303
    assert "restaurada" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.archived is False and busca.active is False


def test_restaurar_reabre_o_topico_proprio(web, monkeypatch):
    from app.api import rotas_arquivo

    chamadas = []
    monkeypatch.setattr(
        rotas_arquivo, "reabrir_topico", lambda *a, **k: chamadas.append(a) or REABERTO
    )
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert chamadas == [("T", "-100500", 42)]
    assert "Topico reaberto" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.get(Search, sid).telegram_topic_id == 42


def test_restaurar_com_topico_que_nao_existe_mais_cria_um_novo(web, monkeypatch):
    from app.api import rotas_arquivo, rotas_topicos

    monkeypatch.setattr(rotas_arquivo, "reabrir_topico", lambda *a, **k: INEXISTENTE)
    monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
    monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: 77)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert "um novo foi criado" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.telegram_topic_id == 77
        assert busca.archived is False and busca.active is False


def test_restaurar_com_topico_inexistente_e_criacao_falha_mantem_a_restauracao(web, monkeypatch):
    from app.api import rotas_arquivo, rotas_topicos

    monkeypatch.setattr(rotas_arquivo, "reabrir_topico", lambda *a, **k: INEXISTENTE)
    monkeypatch.setattr(rotas_topicos, "chat_e_forum", lambda *a, **k: True)
    monkeypatch.setattr(rotas_topicos, "criar_topico", lambda *a, **k: None)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert "Criar topico" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.telegram_topic_id is None
        assert busca.archived is False and busca.active is False


def test_restaurar_com_falha_de_rede_restaura_mesmo_assim(web, monkeypatch):
    from app.api import rotas_arquivo

    monkeypatch.setattr(rotas_arquivo, "reabrir_topico", lambda *a, **k: FALHOU)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert "Nao deu para reabrir" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.archived is False
        assert busca.telegram_topic_id == 42  # nothing is lost


def test_restaurar_com_excecao_na_rede_restaura_mesmo_assim(web, monkeypatch):
    from app.api import rotas_arquivo

    def explode(*a, **k):
        raise RuntimeError("rede caiu")

    monkeypatch.setattr(rotas_arquivo, "reabrir_topico", explode)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.get(Search, sid).archived is False


def test_restaurar_sem_topico_nao_chama_o_telegram(web, monkeypatch):
    from app.api import rotas_arquivo

    def nao_deve(*a, **k):
        raise AssertionError("nao ha topico para reabrir")

    monkeypatch.setattr(rotas_arquivo, "reabrir_topico", nao_deve)
    client, app = web
    sid = _arquivada(app)
    client.post(f"/searches/{sid}/restaurar")
    with app.state.sf() as s:
        assert s.get(Search, sid).archived is False


def test_restaurar_busca_que_nao_esta_arquivada_ou_nao_existe(web):
    client, app = web
    viva = _busca(app, name="viva")
    for sid in (viva, 9999):
        resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
        assert resp.status_code == 303
        assert "nao encontrada" in unquote_plus(resp.headers["location"])


def test_restaurar_local_com_origem_arquivada_e_recusado(web):
    """A family alerts a listing only once: a live local search without a live
    origin would break that. Refused with the reason in the message."""
    client, app = web
    origem = _arquivada(app, name="origem")
    local = _arquivada(app, name="local", origem_id=origem, api_params='{"distance_in_km": "25"}')
    resp = client.post(f"/searches/{local}/restaurar", follow_redirects=False)
    assert "origem esta arquivada" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.get(Search, local).archived is True
    # restoring the origin first, the local search goes through
    client.post(f"/searches/{origem}/restaurar")
    client.post(f"/searches/{local}/restaurar")
    with app.state.sf() as s:
        assert s.get(Search, local).archived is False


def test_restaurar_local_quando_a_origem_ja_tem_outra_local_viva(web):
    client, app = web
    origem = _busca(app, name="origem")
    _busca(app, name="local nova", origem_id=origem, api_params='{"distance_in_km": "25"}')
    antiga = _arquivada(
        app, name="local antiga", origem_id=origem, api_params='{"distance_in_km": "25"}'
    )
    resp = client.post(f"/searches/{antiga}/restaurar", follow_redirects=False)
    assert "outra busca perto de mim" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.get(Search, antiga).archived is True


# ------------------------------------------------- New search + local version


def test_criar_com_criar_local_cria_as_duas(web):
    client, app = web
    resp = _create(client, app, criar_local="on", raio_km="40", teto_eur="300")
    assert resp.status_code == 303
    with app.state.sf() as s:
        buscas = s.query(Search).order_by(Search.id).all()
        assert len(buscas) == 2
        principal, local = buscas
        assert local.origem_id == principal.id
        assert local.name == "iphone 13 pro · Madrid"
        assert local.teto_eur == 300 == principal.teto_eur
        assert local.interval_minutes == 30
        assert '"distance_in_km": "40"' in local.api_params
        assert principal.origem_id is None
    msg = unquote_plus(resp.headers["location"])
    assert "Busca criada" in msg and "Busca perto de mim criada (40 km)" in msg


def test_criar_sem_criar_local_nao_cria_a_local(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        assert s.query(Search).count() == 1


def test_criar_local_usa_o_raio_padrao_quando_o_campo_nao_vem(web):
    client, app = web
    _create(client, app, criar_local="on")
    with app.state.sf() as s:
        local = s.query(Search).filter(Search.origem_id.is_not(None)).one()
        assert '"distance_in_km": "25"' in local.api_params


def test_falha_da_local_mantem_a_principal_e_diz_o_que_faltou(web):
    class _QuebraNaLocal(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            if "distance_in_km" in params:
                raise WallapopError("a API recusou")
            return super().search_page(params, next_page)

    client, app = web
    app.state.client_factory = lambda: _QuebraNaLocal(pages=[[item("x1"), item("x2")]])
    resp = client.post(
        "/searches",
        data={
            "name": "iphone",
            "url": URL,
            "chat_id": "",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "iphone",
            "criar_local": "on",
            "raio_km": "30",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    msg = unquote_plus(resp.headers["location"])
    assert "Busca criada" in msg
    assert "busca perto de mim nao foi criada" in msg and "a API recusou" in msg
    with app.state.sf() as s:
        [unica] = s.query(Search).all()
        assert unica.origem_id is None


def test_raio_invalido_com_criar_local_recusa_antes_de_gravar(web):
    client, app = web
    resp = _create(client, app, criar_local="on", raio_km="0")
    assert "Raio invalido" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.query(Search).count() == 0
