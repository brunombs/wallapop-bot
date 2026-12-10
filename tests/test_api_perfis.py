"""Profiles in the panel.

There is no Profiles tab: creating, changing or removing a profile is code (a
file in app/products/, with tests). Profile health lives in the Status tab.
"""

import pytest

from tests.factories import make_comparaveis, make_search


@pytest.mark.parametrize(
    "metodo,caminho",
    [
        ("get", "/profiles"),
        ("post", "/profiles"),
        ("get", "/profiles/sugestao/pedido"),
        ("post", "/profiles/sugestao"),
        ("post", "/profiles/sugestao/colar"),
        ("post", "/profiles/iphone/override"),
        ("post", "/profiles/iphone/override/apagar"),
    ],
)
def test_rotas_da_aba_perfis_sairam(web, metodo, caminho):
    client, _app = web
    resp = getattr(client, metodo)(caminho)
    assert resp.status_code in (404, 405)


def test_menu_nao_tem_mais_perfis(web):
    client, _app = web
    page = client.get("/system")
    assert 'href="/profiles"' not in page.text


def test_nova_busca_avisa_que_perfil_novo_e_feito_no_codigo(web):
    client, _app = web
    page = client.get("/searches")
    assert "a aba Perfis saiu" in page.text
    assert "mude o código" in page.text


def test_sistema_mostra_saude_de_cada_perfil(web):
    client, app = web
    with app.state.sf() as s:
        ativa = make_search(s, profile_key="iphone", active=True)
        make_search(s, profile_key="iphone", active=False)
        make_search(s, profile_key="iphone", active=True, archived=True)
        make_comparaveis(s, ativa, [300.0, 310.0, 320.0])
        s.commit()

    # the Profiles section loads on demand: the body comes from the fragment
    page = client.get("/system/secao/perfis?fragmento=1")
    assert page.status_code == 200
    texto = page.text
    assert "<table>" in texto
    assert "mude o código" in texto
    # one row per code profile, even with zero counts
    for nome in ("iPhone", "MacBook", "iPad", "Ray-Ban"):
        assert nome in texto

    linha = texto.split("<td>iPhone")[1].split("</tr>")[0]
    numeros = [c.split(">")[-1] for c in linha.split("</td>")[1:-1]]
    # active searches (paused and archived do not count), collected, analyzed,
    # with key, with reference, cut by title
    assert numeros[0] == "1"
    assert numeros[1] == "3"
    assert numeros[2] == "3"
