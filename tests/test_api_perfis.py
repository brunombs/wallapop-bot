"""Perfis no painel depois de 24/11/2026.

A aba Perfis saiu: criar, mudar ou remover um perfil virou trabalho de codigo
(um arquivo em app/products/, com teste). A saude de cada perfil mora na aba
Status.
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

    # a secao Perfis e carregada sob demanda (onda 4): o corpo vem do fragmento
    page = client.get("/system/secao/perfis?fragmento=1")
    assert page.status_code == 200
    texto = page.text
    assert "<table>" in texto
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
