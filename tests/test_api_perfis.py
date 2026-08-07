"""Testes das rotas de perfil (`app/api/routes.py`, T1.20).

Cobre os dois caminhos de geracao assistida (pedir a IA / colar resposta de
outra IA), a criacao do perfil (que so entao grava `custom_profiles`) e a
prova de que o resultado roda de verdade no motor declarativo.
"""
import json

from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.models import CustomProfile
from app.products import declarativo
from tests.fakes import FakePool


def test_pedido_de_sugestao_devolve_texto_sem_chamar_pool(web):
    client, _app = web
    resp = client.get("/profiles/sugestao/pedido", params={"produto": "air fryer"})
    assert resp.status_code == 200
    corpo = resp.json()
    assert "air fryer" in corpo["pedido"]
    assert "Wallapop" in corpo["pedido"]
    assert "display_name" in corpo["pedido"]


def test_pedido_de_sugestao_sem_produto_usa_texto_padrao(web):
    client, _app = web
    resp = client.get("/profiles/sugestao/pedido")
    assert resp.status_code == 200
    assert "ESCREVA AQUI O PRODUTO" in resp.json()["pedido"]


# ------------------------------------------------------------ caminho 1: IA

def test_sugestao_gasta_uma_chamada_bulk_e_respeita_cooldown(web):
    client, app = web
    pool = FakePool([{
        "display_name": "Air Fryer", "display_name_plural": "Air Fryers",
        "noun": "air fryer", "prompt_rules": "regras da air fryer",
        "ruido": ["premium"], "acompanha": ["cesta"],
        "sinonimos": [{"de": "freidora de aire", "para": "air fryer"}],
    }])
    app.state.pool = pool

    resp = client.post("/profiles/sugestao", json={"produto": "air fryer"})

    assert resp.status_code == 200
    corpo = resp.json()
    assert corpo["display_name"] == "Air Fryer"
    assert corpo["ruido"] == ["premium"]
    assert corpo["sinonimos"] == {"freidora_de_aire": "air_fryer"}
    # UMA chamada, na cadeia de VOLUME (chain_analyze), nunca a de confirmacao
    assert len(pool.calls) == 1
    assert pool.calls[0]["chain"] == pool.chain_analyze

    # segunda tentativa, ainda dentro do cooldown de 20s: recusada, sem gastar
    # uma segunda chamada do pool
    pool.responses.append({"display_name": "outra", "prompt_rules": "x"})
    resp2 = client.post("/profiles/sugestao", json={"produto": "air fryer"})
    assert resp2.status_code == 429
    assert len(pool.calls) == 1

    # cooldown vencido (mesmo padrao de app.state.ia_test_last em test_api_system.py)
    app.state.sugestao_last = 0.0
    resp3 = client.post("/profiles/sugestao", json={"produto": "air fryer"})
    assert resp3.status_code == 200
    assert len(pool.calls) == 2


def test_sugestao_sem_ia_configurada_da_503(web):
    client, app = web
    app.state.pool = FakePool([])
    app.state.pool.chain_analyze = []
    resp = client.post("/profiles/sugestao", json={"produto": "air fryer"})
    assert resp.status_code == 503


def test_sugestao_produto_curto_da_400(web):
    client, _app = web
    resp = client.post("/profiles/sugestao", json={"produto": "ab"})
    assert resp.status_code == 400


def test_sugestao_cota_esgotada_da_429(web):
    client, app = web
    app.state.pool = FakePool([AllProvidersExhausted("sem cota")])
    resp = client.post("/profiles/sugestao", json={"produto": "air fryer"})
    assert resp.status_code == 429


def test_sugestao_resposta_malformada_da_503(web):
    client, app = web
    app.state.pool = FakePool([MalformedResponse("modelo-x")])
    resp = client.post("/profiles/sugestao", json={"produto": "air fryer"})
    assert resp.status_code == 503


# --------------------------------------------------------- caminho 2: colar

def test_colar_json_cercado_de_crases_funciona(web):
    client, _app = web
    texto = (
        "Aqui esta o perfil:\n```json\n"
        '{"display_name": "Air Fryer", "prompt_rules": "regras", '
        '"ruido": ["premium"]}\n```\nEspero que ajude!'
    )
    resp = client.post("/profiles/sugestao/colar", json={"texto": texto})
    assert resp.status_code == 200
    corpo = resp.json()
    assert corpo["display_name"] == "Air Fryer"
    assert corpo["ruido"] == ["premium"]


def test_colar_o_proprio_pedido_da_erro_claro(web):
    client, _app = web
    pedido = client.get("/profiles/sugestao/pedido",
                        params={"produto": "air fryer"}).json()["pedido"]
    resp = client.post("/profiles/sugestao/colar", json={"texto": pedido})
    assert resp.status_code == 400
    assert "resposta" in resp.json()["detail"].lower()


def test_colar_sem_display_name_nem_prompt_rules_da_erro_claro(web):
    client, _app = web
    resp = client.post("/profiles/sugestao/colar",
                       json={"texto": '{"ruido": ["premium"]}'})
    assert resp.status_code == 400
    assert "display_name" in resp.json()["detail"]
    assert "prompt_rules" in resp.json()["detail"]


def test_colar_texto_vazio_da_erro_claro(web):
    client, _app = web
    resp = client.post("/profiles/sugestao/colar", json={"texto": "  "})
    assert resp.status_code == 400


def test_colar_sem_chave_nenhuma_da_erro_claro(web):
    client, _app = web
    resp = client.post("/profiles/sugestao/colar", json={"texto": "so um texto solto"})
    assert resp.status_code == 400


def test_colar_json_quebrado_da_erro_claro(web):
    client, _app = web
    resp = client.post("/profiles/sugestao/colar",
                       json={"texto": '{"display_name": "Air Fryer",}'})
    assert resp.status_code == 400
    assert "quebrado" in resp.json()["detail"].lower()


# ------------------------------------------------------------- criar perfil

def test_criar_perfil_roda_no_motor_com_prefixo_proprio(web):
    client, app = web
    resp = client.post("/profiles", json={
        "key": "watch2", "display_name": "Relogios genericos",
        "prompt_rules": "regras do relogio",
        "sinonimos": {"reloj apple": "apple watch"},
        "ruido": ["premium"], "acompanha": ["correa"],
    })
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "key": "watch2"}

    with app.state.sf() as s:
        linha = s.get(CustomProfile, "watch2")
    assert linha is not None
    perfil = declarativo.montar(linha)
    fina, grossa, _assumidas = perfil.build_keys(
        {"marca": "Apple", "modelo": "Apple Watch Series 9", "variante": "45mm"})
    assert grossa.startswith("watch2_")
    assert fina is None or fina.startswith("watch2_")


def test_criar_perfil_nao_sequestra_chave_reservada(web):
    client, app = web
    resp = client.post("/profiles", json={"key": "watch", "display_name": "x"})
    assert resp.status_code == 400
    with app.state.sf() as s:
        assert s.get(CustomProfile, "watch") is None


def test_criar_perfil_sinonimo_com_espaco_e_canonizado_na_escrita(web):
    client, app = web
    resp = client.post("/profiles", json={
        "key": "airfryer", "display_name": "Air Fryer",
        "sinonimos": {"freidora de aire": "air fryer"},
        "ruido": ["cable usb-c"],
    })
    assert resp.status_code == 200
    with app.state.sf() as s:
        linha = s.get(CustomProfile, "airfryer")
        sinonimos = json.loads(linha.sinonimos)
        ruido = json.loads(linha.ruido)
    assert sinonimos == {"freidora_de_aire": "air_fryer"}
    assert ruido == ["cable", "usb"]


def test_criar_perfil_duplicado_da_409(web):
    client, _app = web
    client.post("/profiles", json={"key": "airfryer", "display_name": "Air Fryer"})
    resp = client.post("/profiles", json={"key": "airfryer", "display_name": "outra"})
    assert resp.status_code == 409


def test_criar_perfil_sem_nome_da_400(web):
    client, _app = web
    resp = client.post("/profiles", json={"key": "airfryer", "display_name": "  "})
    assert resp.status_code == 400


def test_pagina_perfis_renderiza_com_banco_vazio(web):
    client, _app = web
    page = client.get("/profiles")
    assert page.status_code == 200
    assert "Perfis" in page.text
    assert "nenhum perfil criado" in page.text


def test_pagina_perfis_lista_perfis_criados(web):
    client, _app = web
    client.post("/profiles", json={"key": "airfryer", "display_name": "Air Fryer"})
    page = client.get("/profiles")
    assert "airfryer" in page.text
    assert "Air Fryer" in page.text
