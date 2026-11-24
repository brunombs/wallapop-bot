"""Perfis no painel depois de 24/11/2026.

A aba Perfis saiu: criar, mudar ou remover um perfil virou trabalho de codigo
(um arquivo em app/products/, com teste). A saude de cada perfil mora na aba
Status. O que continua valendo: perfis que ja estao no banco (`custom_profiles`,
ex.: veiculo) sao montados no boot e aparecem no seletor de busca.
"""
import pytest

from app.models import CustomProfile
from tests.factories import make_comparaveis, make_search


@pytest.mark.parametrize("metodo,caminho", [
    ("get", "/profiles"),
    ("post", "/profiles"),
    ("get", "/profiles/sugestao/pedido"),
    ("post", "/profiles/sugestao"),
    ("post", "/profiles/sugestao/colar"),
    ("post", "/profiles/iphone/override"),
    ("post", "/profiles/iphone/override/apagar"),
])
def test_rotas_da_aba_perfis_sairam(web, metodo, caminho):
    client, _app = web
    resp = getattr(client, metodo)(caminho)
    assert resp.status_code in (404, 405)


def test_menu_nao_tem_mais_perfis(web):
    client, _app = web
    page = client.get("/status")
    assert 'href="/profiles"' not in page.text


def test_nova_busca_avisa_que_perfil_novo_e_feito_no_codigo(web):
    client, _app = web
    page = client.get("/searches")
    assert "a aba Perfis saiu" in page.text
    assert "mude o código" in page.text


def test_status_mostra_saude_de_cada_perfil(web):
    client, app = web
    with app.state.sf() as s:
        ativa = make_search(s, profile_key="iphone", active=True)
        make_search(s, profile_key="iphone", active=False)
        make_search(s, profile_key="iphone", active=True, archived=True)
        make_comparaveis(s, ativa, [300.0, 310.0, 320.0])
        s.commit()

    page = client.get("/status")
    assert page.status_code == 200
    texto = page.text
    assert "<h2>Perfis" in texto
    assert "mude o código" in texto
    # uma linha por perfil de codigo, mesmo zerado
    for nome in ("iPhone", "MacBook", "iPad", "Ray-Ban"):
        assert nome in texto

    linha = texto.split("<td>iPhone")[1].split("</tr>")[0]
    numeros = [c.split(">")[-1] for c in linha.split("</td>")[1:-1]]
    # buscas ativas (pausada e arquivada nao contam), coletados, analisados,
    # com chave, com referencia, cortados pelo titulo
    assert numeros[0] == "1"
    assert numeros[1] == "3"
    assert numeros[2] == "3"


def test_perfil_do_banco_aparece_no_status_e_na_busca(cfg):
    """Perfil gravado em `custom_profiles` (como o veiculo, criado por script)
    continua montado no boot: aparece na saude e no seletor de Nova busca."""
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    from app.db import make_engine, make_session_factory
    from app.migrate import run_migrations
    from app.products import overrides

    engine = make_engine(cfg.db_path)
    run_migrations(engine)
    with make_session_factory(engine)() as s:
        s.add(CustomProfile(key="airfryer", display_name="Air Fryer",
                            prompt_rules="regras", sinonimos="{}", ruido="[]",
                            acompanha="[]"))
        s.commit()
    engine.dispose()

    overrides.limpar_cache()
    app = create_app(cfg=cfg, start_threads=False)
    try:
        with TestClient(app) as client:
            assert "<td>Air Fryer" in client.get("/status").text
            assert 'value="airfryer"' in client.get("/searches").text
    finally:
        overrides.limpar_cache()


def test_app_aplica_o_registro_efetivo_no_startup_antes_do_primeiro_request(cfg):
    """Um override ja gravado no banco (por um processo anterior) tem que
    valer na PRIMEIRA requisicao do processo novo, sem esperar o worker rodar
    (que nem roda em `start_threads=False`). O painel nao grava mais override,
    mas o motor continua lendo a tabela."""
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
