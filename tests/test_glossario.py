import re
from datetime import timedelta

import pytest

from app.api.glossario import DICAS, dica, ha
from app.db import utcnow


def test_chave_inexistente_quebra_em_vez_de_virar_icone_vazio():
    with pytest.raises(KeyError):
        dica("chave-que-nao-existe")


def test_icone_traz_o_texto_so_no_atributo():
    html = str(dica("baseline"))
    assert 'data-dica="' in html
    # the "?" comes from CSS: the element text stays empty and does not clutter the page
    assert re.search(r">\s*</span>$", html)


def test_texto_da_dica_e_escapado():
    DICAS["_teste"] = 'aspas " e <tag>'
    try:
        html = str(dica("_teste"))
    finally:
        del DICAS["_teste"]
    assert "<tag>" not in html and "&lt;tag&gt;" in html


@pytest.mark.parametrize(
    "pagina",
    [
        "/searches",
        "/listings",
        "/enviados",
        "/calados",
        "/revisao",
        "/system",
        "/system/secao/perfis",
        "/system/secao/silencio",
        "/system/secao/banco",
    ],
)
def test_toda_pagina_tem_dicas_e_renderiza(web, pagina):
    client, _app = web
    resp = client.get(pagina)
    assert resp.status_code == 200
    assert 'class="dica"' in resp.text


def test_ha_descreve_o_tempo_passado_em_texto_curto():
    agora = utcnow()
    assert ha(None) == "nunca"
    assert ha(agora) == "agora"
    assert ha(agora - timedelta(minutes=3)) == "há 3 min"
    assert ha(agora - timedelta(hours=5)) == "há 5 h"
    assert ha(agora - timedelta(days=2)) == "há 2 dias"
    assert ha(agora - timedelta(days=1, hours=3)) == "há 1 dia"
