"""Edge paths of the search routes: refusals, missing rows and Telegram failures."""

from urllib.parse import unquote_plus

import pytest

from app.api import rotas_arquivo
from app.models import Search
from app.settings_store import set_setting
from app.telegram_topicos import INEXISTENTE
from tests.factories import make_search


def _busca(app, **kw):
    kw.setdefault("chat_id", "-100500")
    with app.state.sf() as s:
        busca = make_search(s, **kw)
        s.commit()
        return busca.id


def _com_token(app):
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "T")
        s.commit()


def _msg(client, url, data=None):
    resp = client.post(url, data=data or {}, follow_redirects=False)
    assert resp.status_code == 303
    return unquote_plus(resp.headers["location"])


def _explode(*a, **k):
    raise RuntimeError("rede caiu")


def _edicao(**extra):
    dados = {
        "name": "iphone",
        "chat_id": "-100500",
        "min_score": "70",
        "interval_minutes": "5",
        "price_drop_pct": "10",
        "profile_key": "iphone",
    }
    dados.update(extra)
    return dados


@pytest.mark.parametrize(
    ("campo", "valor", "recado"),
    [
        ("profile_key", "nao-existe", "Tipo de produto desconhecido: nao-existe"),
        ("regras", "nao-existe", "Conjunto de regras desconhecido: nao-existe"),
        ("margem_pct", "101", "Margem invalida: 101 (use 0 a 100)"),
        ("teto_eur", "abc", "Teto invalido: abc"),
        ("raio_km", "abc", "Raio invalido: abc (km)"),
    ],
)
def test_edicao_recusada_nao_grava_nada(web, campo, valor, recado):
    client, app = web
    sid = _busca(app, name="antes")
    msg = _msg(client, f"/searches/{sid}/update", _edicao(**{campo: valor}))
    assert recado in msg
    with app.state.sf() as s:
        assert s.get(Search, sid).name == "antes"


@pytest.mark.parametrize(
    ("campo", "valor", "recado"),
    [
        ("interval_minutes", "525601", "o intervalo máximo é 525600 minutos (1 ano)"),
        ("margem_pct", "-1", "a margem vai de 0 a 100"),
        ("teto_eur", "abc", "Teto invalido: abc"),
    ],
)
def test_edicao_em_json_recusa_o_campo(web, campo, valor, recado):
    client, app = web
    sid = _busca(app)
    resp = client.post(
        f"/searches/{sid}/update",
        data=_edicao(**{campo: valor}),
        headers={"accept": "application/json"},
    )
    assert resp.status_code == 400
    assert resp.json()["msg"] == recado


def test_edicao_grava_os_campos_opcionais_enviados_e_preserva_os_ausentes(web):
    client, app = web
    sid = _busca(app, teto_eur=100, margem_pct=30, variantes_permitidas="x")
    _msg(client, f"/searches/{sid}/update", _edicao())
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert (busca.teto_eur, busca.margem_pct, busca.variantes_permitidas) == (100, 30, "x")
    _msg(
        client,
        f"/searches/{sid}/update",
        _edicao(teto_eur="80", margem_pct="10", variantes_permitidas=" y ", regras=""),
    )
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert (busca.teto_eur, busca.margem_pct, busca.variantes_permitidas) == (80, 10, "y")


@pytest.mark.parametrize("acao", ["rebaseline", "archive", "apagar"])
def test_acao_em_busca_inexistente(web, acao):
    client, _app = web
    assert "Busca nao encontrada." in _msg(client, f"/searches/9999/{acao}")


def test_local_de_busca_inexistente_ou_com_dados_ruins(web):
    client, app = web
    assert "Busca nao encontrada." in _msg(client, "/searches/9999/local", {"name": "x"})
    sid = _busca(app, api_params="ilegivel")
    assert "estao ilegiveis" in _msg(client, f"/searches/{sid}/local", {"name": "x"})
    msg = _msg(client, f"/searches/{sid}/local", {"name": "x", "teto_eur": "abc"})
    assert "Teto invalido: abc" in msg


def test_arquivar_com_falha_ao_encerrar_o_topico(web, monkeypatch):
    monkeypatch.setattr(rotas_arquivo, "fechar_topico", _explode)
    client, app = web
    _com_token(app)
    sid = _busca(app, telegram_topic_id=42)
    msg = _msg(client, f"/searches/{sid}/archive")
    assert msg.endswith(
        "Busca arquivada (0 alertas pendentes cancelados). "
        "O topico nao pode ser encerrado (veja o log)."
    )
    with app.state.sf() as s:
        assert s.get(Search, sid).archived is True


@pytest.mark.parametrize(
    ("opcao", "recado"), [("apagar", "Topico apagado."), ("arquivar", "Topico arquivado no forum.")]
)
def test_apagar_confirma_o_destino_do_topico(web, monkeypatch, opcao, recado):
    monkeypatch.setattr(rotas_arquivo, "fechar_topico", lambda *a, **k: True)
    client, app = web
    _com_token(app)
    sid = _busca(app, telegram_topic_id=42)
    assert _msg(client, f"/searches/{sid}/apagar", {"topico": opcao}).endswith(recado)


@pytest.mark.parametrize("com_token", [True, False])
def test_apagar_avisa_quando_o_topico_fica(web, monkeypatch, com_token):
    monkeypatch.setattr(rotas_arquivo, "fechar_topico", _explode)
    client, app = web
    if com_token:
        _com_token(app)
    sid = _busca(app, telegram_topic_id=42)
    msg = _msg(client, f"/searches/{sid}/apagar")
    assert msg.endswith("O topico nao pode ser encerrado (veja o log).")
    with app.state.sf() as s:
        assert s.get(Search, sid) is None


def test_restaurar_com_excecao_ao_recriar_o_topico(web, monkeypatch):
    monkeypatch.setattr(rotas_arquivo, "reabrir_topico", lambda *a, **k: INEXISTENTE)
    monkeypatch.setattr(rotas_arquivo, "_abrir_topico_da_busca", _explode)
    client, app = web
    _com_token(app)
    sid = _busca(app, archived=True, active=False, telegram_topic_id=42)
    assert "Criar topico" in _msg(client, f"/searches/{sid}/restaurar")
    with app.state.sf() as s:
        assert s.get(Search, sid).telegram_topic_id is None
