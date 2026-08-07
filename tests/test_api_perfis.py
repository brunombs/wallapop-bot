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


# --------------------------- ligacao com o registro efetivo (T1.21, ledger) -
#
# T1.20 criou `custom_profiles`/`declarativo.montar` mas nao ligou ao registro
# que `get_profile` usa de verdade (o comentario em app/products/base.py ja
# avisava). Esta secao prova a ligacao pelas DUAS pontas: a rota que grava (a
# propria requisicao ja aplica) e o startup do app (aplica antes do primeiro
# request, sem esperar o worker).

def test_criar_perfil_fica_usavel_via_get_profile_na_mesma_requisicao(web):
    from app.products import get_profile

    client, _app = web
    resp = client.post("/profiles", json={
        "key": "airfryer", "display_name": "Air Fryer", "prompt_rules": "regras"})
    assert resp.status_code == 200
    # sem esperar o worker: a propria rota de criacao ja aplicou o registro
    assert get_profile("airfryer").key == "airfryer"
    assert get_profile("airfryer").display_name == "Air Fryer"


def test_criar_perfil_aparece_no_seletor_de_busca_na_mesma_sessao(web):
    client, _app = web
    client.post("/profiles", json={"key": "airfryer", "display_name": "Air Fryer"})
    page = client.get("/searches")
    assert 'value="airfryer"' in page.text


def test_app_aplica_o_registro_efetivo_no_startup_antes_do_primeiro_request(cfg):
    """Um override ja gravado no banco (por um processo anterior, ex.:
    deploy anterior) tem que valer na PRIMEIRA requisicao do processo novo,
    sem esperar o worker rodar (que nem roda em `start_threads=False`)."""
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    from app.db import make_engine, make_session_factory
    from app.migrate import run_migrations
    from app.models import ProfileOverride
    from app.products import get_profile
    from app.products import overrides

    engine = make_engine(cfg.db_path)
    run_migrations(engine)
    sf = make_session_factory(engine)
    with sf() as s:
        s.add(ProfileOverride(profile_key="iphone", display_name="iPhone (painel)"))
        s.commit()
    engine.dispose()

    overrides.limpar_cache()
    app = create_app(cfg=cfg, start_threads=False)
    try:
        assert get_profile("iphone").display_name == "iPhone (painel)"
        with TestClient(app) as client:
            resp = client.get("/searches")
            assert resp.status_code == 200
    finally:
        overrides.limpar_cache()


# ------------------------------------------------- overrides editaveis -----

def test_salvar_override_muda_o_efetivo_na_mesma_requisicao(web):
    from app.products import get_profile

    client, _app = web
    resp = client.post("/profiles/iphone/override", data={
        "display_name": "iPhone (loja)", "ref_price_floor_eur": "150"},
        follow_redirects=False)
    assert resp.status_code == 303
    assert get_profile("iphone").display_name == "iPhone (loja)"
    assert get_profile("iphone").ref_price_floor_eur == 150


def test_salvar_override_com_campo_vazio_nao_sobrescreve(web):
    from app.products import get_profile

    client, _app = web
    codigo_prompt = get_profile("iphone").prompt_rules
    client.post("/profiles/iphone/override", data={"display_name": "iPhone (loja)"})
    assert get_profile("iphone").prompt_rules == codigo_prompt


def test_apagar_override_restaura_o_padrao_do_codigo(web):
    from app.products import get_profile

    client, _app = web
    codigo = get_profile("iphone").display_name
    client.post("/profiles/iphone/override", data={"display_name": "iPhone (loja)"})
    assert get_profile("iphone").display_name == "iPhone (loja)"
    client.post("/profiles/iphone/override/apagar")
    assert get_profile("iphone").display_name == codigo


def test_salvar_override_de_perfil_desconhecido_nao_grava(web):
    client, app = web
    resp = client.post("/profiles/naoexiste/override",
                       data={"display_name": "x"}, follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        from app.models import ProfileOverride
        assert s.get(ProfileOverride, "naoexiste") is None


def test_salvar_override_piso_negativo_da_erro_sem_gravar(web):
    client, app = web
    client.post("/profiles/iphone/override",
               data={"ref_price_floor_eur": "-5"}, follow_redirects=False)
    with app.state.sf() as s:
        from app.models import ProfileOverride
        assert s.get(ProfileOverride, "iphone") is None


def test_pagina_perfis_mostra_perfis_de_codigo_com_override(web):
    client, _app = web
    client.post("/profiles/macbook/override", data={"display_name": "MacBook (loja)"})
    page = client.get("/profiles")
    assert "MacBook (loja)" in page.text
    assert "sobrescrito" in page.text


# ---------------------------------------- gatilho com alternacao (T1.21) ---
#
# Fix report da revisao (Important 2): `_parse_blocos` cortava no PRIMEIRO
# '|' da linha (`str.partition`). Um gatilho de alternacao regex tem pipe
# DENTRO dele ("iphone 13|iphone 14"), entao o corte no primeiro truncava o
# gatilho ali (compilava normal, sem erro nenhum visivel) e arrastava o resto
# da alternacao para dentro do texto do bloco.

def test_parse_blocos_usa_o_ultimo_pipe_para_gatilho_com_alternacao():
    from app.api.routes import _parse_blocos

    blocos = _parse_blocos("iphone 13|iphone 14 | Regra para os dois modelos.")
    assert blocos == [{"gatilho": "iphone 13|iphone 14",
                       "texto": "Regra para os dois modelos."}]


def test_salvar_override_com_gatilho_de_alternacao_compila_por_inteiro(web):
    from app.products import get_profile

    client, _app = web
    client.post("/profiles/iphone/override", data={
        "prompt_blocks": "iphone 13|iphone 14 | Regra para os dois modelos."})

    efetivo = get_profile("iphone")
    assert len(efetivo.prompt_blocks) == 1
    gatilho, texto = efetivo.prompt_blocks[0]
    # o gatilho INTEIRO (com o pipe da alternancia) sobreviveu, e casa com os
    # dois titulos que ele deveria casar
    assert gatilho.search("iPhone 13 Pro")
    assert gatilho.search("iPhone 14")
    assert texto == "Regra para os dois modelos."
