"""The one-field new-search form: what it reads from the text and what it saves."""

import json
from urllib.parse import unquote_plus

import pytest

from app.models import Search
from app.nova_busca import (
    aviso_de_preco,
    buscar_duplicada,
    chave_de_coleta,
    detectar_perfil,
    modelos_da_busca,
    nome_sugerido,
    variantes_fora_dos_botoes,
)
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item

SITE = "https://es.wallapop.com/search?"


def _fake(app, total=2):
    fake = FakeWallapopClient(pages=[[item(f"p{i}") for i in range(total)]])
    app.state.client_factory = lambda: fake
    return fake


def _criar(client, app, **dados):
    _fake(app)
    return client.post("/searches", data=dados, follow_redirects=False)


def _msg(resp):
    return unquote_plus(resp.headers["location"])


# ------------------------------------------------------------- pure helpers


@pytest.mark.parametrize(
    "palavras, nome",
    [
        ("iphone 13 pro", "iPhone 13 Pro"),
        ("macbook air m1", "MacBook Air M1"),
        ("ipad pro 256gb", "iPad Pro 256GB"),
        ("PS5 slim", "PS5 Slim"),
        ("", ""),
    ],
)
def test_nome_sugerido(palavras, nome):
    assert nome_sugerido(palavras) == nome


@pytest.mark.parametrize(
    "palavras, categoria, perfil",
    [
        ("iphone 13", "", "iphone"),
        ("Macbook Pro", "", "macbook"),
        ("ipad air", "", "ipad"),
        ("apple watch ultra", "", "watch"),
        ("gafas ray-ban meta", "", "rayban"),
        ("coche", "100", "veiculo"),
        ("coche", "100,200", "veiculo"),
        ("bicicleta", "", ""),
    ],
)
def test_detectar_perfil(palavras, categoria, perfil):
    assert detectar_perfil(palavras, categoria) == perfil


@pytest.mark.parametrize(
    "palavras, marcar, trazidos",
    [
        # the site matches text: "12 pro" also brings the Max
        ("iphone 12 pro", ["iphone_12_pro_[0-9]*"], ["iphone_12_pro_[0-9]*", "iphone_12_pro_max*"]),
        ("iphone 12 pro max", ["iphone_12_pro_max*"], ["iphone_12_pro_max*"]),
        (
            "iphone 13 pro 256gb",
            ["iphone_13_pro_[0-9]*"],
            ["iphone_13_pro_[0-9]*", "iphone_13_pro_max*"],
        ),
        ("iphone 13 mini", ["iphone_13_mini*"], ["iphone_13_mini*"]),
        ("iphone 16e", ["iphone_16_e*"], ["iphone_16_e*"]),
        ("iphone", [], []),
        ("celular barato", [], []),
    ],
)
def test_modelos_que_as_palavras_marcam_e_trazem(palavras, marcar, trazidos):
    m, t = modelos_da_busca("iphone", palavras)
    assert m == marcar
    assert sorted(t) == sorted(trazidos)


def test_palavras_sem_modelo_exato_nao_marcam_mas_trazem_a_familia():
    marcar, trazidos = modelos_da_busca("macbook", "macbook air")
    assert marcar == []
    assert "air_m1*" in trazidos and "pro_m1*" not in trazidos


def test_perfil_sem_botoes_nao_marca_nada():
    assert modelos_da_busca("generico", "iphone 13") == ([], [])


def test_rotulo_com_parenteses_casa_pelo_que_a_pessoa_digita():
    marcar, _ = modelos_da_busca("ipad", "ipad air 5")
    assert marcar == ["ipad_air_5*"]


def test_variantes_fora_dos_botoes_ignora_o_que_um_botao_escreve():
    assert variantes_fora_dos_botoes("iphone", "iphone_12_pro_[0-9]*, iphone_13_pro_max*") == []
    # the old wildcard of the button (without the digit class) is still the button
    assert variantes_fora_dos_botoes("iphone", "iphone_12_pro_*") == []
    assert variantes_fora_dos_botoes("iphone", "iphone_13*,\n!*mini*") == ["iphone_13*", "!*mini*"]
    assert variantes_fora_dos_botoes("generico", "foo*") == ["foo*"]
    assert variantes_fora_dos_botoes("iphone", "") == []


def test_aviso_de_preco_diz_quando_o_maximo_virou_teto():
    assert "300 €" in aviso_de_preco(300)
    assert "teto" not in aviso_de_preco(None)


def test_chave_de_coleta_ignora_ordem_filtro_de_tempo_e_caixa():
    a = {"keywords": "iPhone 13", "source": "search_box", "order_by": "price", "time_filter": "x"}
    b = {"keywords": "iphone 13", "source": "search_box"}
    assert chave_de_coleta(a) == chave_de_coleta(b)
    assert chave_de_coleta({**b, "is_shippable": "true"}) != chave_de_coleta(b)


# --------------------------------------------------------------- duplicates


def test_duplicada_ignora_arquivada(sf):
    params = {
        "keywords": "iphone 13 pro",
        "source": "search_box",
        "latitude": "1",
        "longitude": "2",
    }
    with sf() as s:
        viva = make_search(s, api_params=json.dumps(params))
        arquivada = make_search(s, api_params=json.dumps(params), archived=True)
        s.commit()
        assert buscar_duplicada(s, params).id == viva.id
        s.delete(viva)
        s.commit()
        assert buscar_duplicada(s, params) is None
        assert arquivada.archived


def test_duplicada_com_api_params_quebrado_nao_derruba(sf):
    with sf() as s:
        make_search(s, api_params="isto não é json")
        s.commit()
        assert buscar_duplicada(s, {"keywords": "x"}) is None


# ---------------------------------------------------------------- interpret


def test_interpretar_devolve_o_que_o_formulario_preenche(web):
    client, _app = web
    r = client.get("/searches/interpretar", params={"texto": "iphone 12 pro"}).json()
    assert r["ok"] is True
    assert r["nome"] == "iPhone 12 Pro"
    assert r["perfil"] == "iphone"
    assert r["teto"] is None
    assert r["marcar"] == ["iphone_12_pro_[0-9]*"]
    assert r["trazidos"] == ["iphone_12_pro_[0-9]*", "iphone_12_pro_max*"]
    assert r["duplicada"] is None and r["aviso_preco"] == ""


def test_interpretar_url_com_preco_sugere_teto_e_avisa(web):
    client, _app = web
    url = SITE + "keywords=iphone+13&min_sale_price=100&max_sale_price=450"
    r = client.get("/searches/interpretar", params={"texto": url}).json()
    assert r["teto"] == 450
    assert "450 €" in r["aviso_preco"]


def test_interpretar_respeita_o_perfil_escolhido_e_ignora_o_invalido(web):
    client, _app = web
    escolhido = client.get(
        "/searches/interpretar", params={"texto": "iphone 13", "perfil": "generico"}
    )
    assert escolhido.json()["perfil"] == "generico"
    assert escolhido.json()["marcar"] == []
    invalido = client.get("/searches/interpretar", params={"texto": "iphone 13", "perfil": "nada"})
    assert invalido.json()["perfil"] == "iphone"


@pytest.mark.parametrize(
    "texto, trecho",
    [
        ("", "Escreva o que você procura"),
        ("www.exemplo.com", "não é do Wallapop"),
        ("https://it.wallapop.com/search?keywords=x", "só a Espanha"),
        ("https://es.wallapop.com/item/abc", "de um anúncio"),
    ],
)
def test_interpretar_erro_vem_como_mensagem_sem_status_de_erro(web, texto, trecho):
    client, _app = web
    resp = client.get("/searches/interpretar", params={"texto": texto})
    assert resp.status_code == 200
    assert resp.json()["ok"] is False and trecho in resp.json()["msg"]


def test_interpretar_nao_chama_o_wallapop(web):
    client, app = web
    fake = _fake(app)
    client.get("/searches/interpretar", params={"texto": "iphone 13"})
    assert fake.search_calls == []


def test_interpretar_avisa_busca_repetida(web):
    client, app = web
    with app.state.sf() as s:
        existente = make_search(
            s,
            name="minha",
            api_params=json.dumps(
                {
                    "keywords": "iphone 13",
                    "source": "search_box",
                    "latitude": "40.4168",
                    "longitude": "-3.7038",
                }
            ),
        )
        s.commit()
        existente_id = existente.id
    r = client.get("/searches/interpretar", params={"texto": "iPhone 13"}).json()
    assert r["duplicada"] == {"id": existente_id, "nome": "minha"}


# ------------------------------------------------------------------ create


def test_texto_solto_cria_busca_com_palavras_e_tudo_preenchido(web):
    client, app = web
    resp = _criar(client, app, url="iphone 13 pro")
    assert resp.status_code == 303 and "Busca criada" in _msg(resp)
    with app.state.sf() as s:
        busca = s.query(Search).one()
    assert busca.name == "iPhone 13 Pro"
    assert busca.profile_key == "iphone"
    assert busca.teto_eur is None
    assert busca.url == SITE + "keywords=iphone+13+pro"
    params = json.loads(busca.api_params)
    assert params["keywords"] == "iphone 13 pro"
    assert not any("sale_price" in k for k in params)
    assert (params["latitude"], params["longitude"]) == ("40.4168", "-3.7038")
    # defaults of the removed advanced block
    assert (busca.min_score, busca.interval_minutes, busca.price_drop_pct) == (70, 5, 10)
    assert busca.margem_pct == 25 and busca.chat_id == ""
    assert busca.bloquear_vendedor_suspeito is True
    assert busca.notify_enabled is True and busca.notify_backlog is False
    assert busca.variantes_permitidas == ""


def test_o_que_a_pessoa_digitou_vence_o_que_seria_sugerido(web):
    client, app = web
    _criar(client, app, url="iphone 13 pro", name="Meu 13", profile_key="generico", teto_eur="200")
    with app.state.sf() as s:
        busca = s.query(Search).one()
    assert (busca.name, busca.profile_key, busca.teto_eur) == ("Meu 13", "generico", 200)


def test_url_com_preco_vira_teto_e_a_coleta_nao_leva_o_filtro(web):
    client, app = web
    fake = _fake(app)
    resp = client.post(
        "/searches",
        data={"url": SITE + "keywords=iphone+13&min_sale_price=100&max_sale_price=450"},
        follow_redirects=False,
    )
    with app.state.sf() as s:
        busca = s.query(Search).one()
    assert busca.teto_eur == 450
    assert "sale_price" not in busca.api_params
    assert all("sale_price" not in c["params"] for c in fake.search_calls)
    assert "450 €" in _msg(resp)


def test_teto_digitado_vence_o_da_url(web):
    client, app = web
    resp = _criar(client, app, url=SITE + "keywords=iphone+13&max_sale_price=450", teto_eur="300")
    with app.state.sf() as s:
        assert s.query(Search).one().teto_eur == 300
    assert "virou o teto sugerido" not in _msg(resp)
    assert "não vale na busca" in _msg(resp)


def test_modelos_marcados_viram_variantes_permitidas(web):
    client, app = web
    _criar(client, app, url="iphone 12 pro", variantes_permitidas="iphone_12_pro_[0-9]*")
    with app.state.sf() as s:
        assert s.query(Search).one().variantes_permitidas == "iphone_12_pro_[0-9]*"


def test_sem_tipo_detectavel_pede_para_escolher(web):
    client, app = web
    resp = _criar(client, app, url="bicicleta de montanha")
    assert "Escolha o tipo de produto" in _msg(resp)
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


@pytest.mark.parametrize(
    "url, trecho",
    [
        ("www.exemplo.com/x", "não é do Wallapop"),
        ("https://wallapop.com.evil.com/search?keywords=x", "não é do Wallapop"),
        ("https://fr.wallapop.com/search?keywords=iphone", "só a Espanha"),
        ("https://es.wallapop.com/item/iphone-13-1", "de um anúncio"),
        ("https://es.wallapop.com/user/ana-1", "de um perfil de vendedor"),
        ("https://es.wallapop.com/", "não é de uma busca"),
    ],
)
def test_endereco_recusado_nao_cria_nem_chama_o_wallapop(web, url, trecho):
    client, app = web
    fake = _fake(app)
    resp = client.post(
        "/searches", data={"url": url, "profile_key": "iphone"}, follow_redirects=False
    )
    assert trecho in _msg(resp) and "erro=1" in resp.headers["location"]
    assert fake.search_calls == []
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_busca_repetida_avisa_com_link_e_nao_cria(web):
    client, app = web
    _criar(client, app, url="iphone 13 pro")
    fake = _fake(app)
    resp = client.post("/searches", data={"url": "  iPhone  13 Pro "}, follow_redirects=False)
    assert "Você já tem esta busca: iPhone 13 Pro" in _msg(resp)
    with app.state.sf() as s:
        (busca,) = s.query(Search).all()
        assert f"ver={busca.id}" in resp.headers["location"]
    assert fake.search_calls == []
    pagina = client.get(resp.headers["location"]).text
    assert f'href="#b-{busca.id}"' in pagina and f'id="b-{busca.id}"' in pagina


def test_busca_repetida_so_vale_para_buscas_vivas(web):
    client, app = web
    _criar(client, app, url="iphone 13 pro")
    with app.state.sf() as s:
        s.query(Search).one().archived = True
        s.commit()
    resp = _criar(client, app, url="iphone 13 pro")
    assert "Busca criada" in _msg(resp)


def test_mesmas_palavras_com_outro_filtro_nao_e_repetida(web):
    client, app = web
    _criar(client, app, url="iphone 13 pro")
    resp = _criar(client, app, url=SITE + "keywords=iphone+13+pro&shipping=true")
    assert "Busca criada" in _msg(resp)


def test_ver_de_busca_inexistente_nao_mostra_link(web):
    client, _app = web
    assert 'class="hint"><a href="#b-' not in client.get("/searches?ver=999").text


def test_incluir_perto_de_mim_cria_a_irma_local(web):
    client, app = web
    resp = _criar(client, app, url="iphone 13 pro", criar_local="on", raio_km="40")
    with app.state.sf() as s:
        buscas = s.query(Search).order_by(Search.id).all()
    assert len(buscas) == 2
    assert json.loads(buscas[1].api_params)["distance_in_km"] == "40"
    assert "Busca criada" in _msg(resp)


# -------------------------------------------------------------- edit screen


def test_editor_nao_tem_mais_o_texto_de_variantes(web):
    client, app = web
    with app.state.sf() as s:
        make_search(s, profile_key="iphone", variantes_permitidas="iphone_13_pro_[0-9]*")
        s.commit()
    pagina = client.get("/searches").text
    editor = pagina.split('class="editar"')[1].split("</form>")[0]
    assert 'type="hidden" name="variantes_permitidas" value="iphone_13_pro_[0-9]*"' in editor
    assert 'type="text" name="variantes_permitidas"' not in editor
    assert "variantes-extras" not in editor


def test_editor_mostra_so_leitura_o_padrao_que_os_botoes_nao_escrevem(web):
    client, app = web
    with app.state.sf() as s:
        make_search(s, profile_key="iphone", variantes_permitidas="iphone_13*, !*mini*")
        s.commit()
    editor = client.get("/searches").text.split('class="editar"')[1].split("</form>")[0]
    assert "variantes-extras" in editor
    assert "iphone_13*, !*mini*" in editor
    assert "btn-limpar-variantes" in editor


def test_salvar_o_editor_preserva_o_padrao_avancado(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s, profile_key="iphone", variantes_permitidas="iphone_13*, !*mini*")
        s.commit()
        sid = busca.id
    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "x",
            "chat_id": "",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "iphone",
            "variantes_permitidas": "iphone_13*, !*mini*",
        },
        follow_redirects=False,
    )
    with app.state.sf() as s:
        assert s.get(Search, sid).variantes_permitidas == "iphone_13*, !*mini*"


def test_textos_antigos_sairam_do_formulario_de_criacao(web):
    client, _app = web
    pagina = client.get("/searches").text
    nova = pagina.split('<section class="nova"')[1].split("</section>")[0]
    for antigo in ("versão local", "Sensor", "acervo", "Avançado", "Variantes"):
        assert antigo not in nova, antigo
