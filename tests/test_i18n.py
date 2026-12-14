"""Panel translations: language choice, fallback, complete catalogs and no loose text."""

import io
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from babel.messages.extract import extract_from_dir
from babel.messages.pofile import read_po
from fastapi.testclient import TestClient

from app import i18n
from app.api.main import create_app
from app.i18n_js import PLURAIS_JS, TEXTOS_JS
from app.models import Silencio
from app.settings_store import set_settings
from tests.conftest import token_csrf
from tests.factories import make_listing, make_search

RAIZ = Path(__file__).parent.parent
APP = RAIZ / "app"
TEMPLATES = APP / "api" / "templates"

PAGINAS = [
    "/searches",
    "/listings",
    "/listings/x1",
    "/enviados",
    "/calados?marca=todos",
    "/revisao",
    "/system",
    "/system/secao/perfis",
    "/system/secao/silencio",
    "/system/secao/banco",
    "/setup/regiao",
    "/setup/ia",
    "/setup/telegram",
    "/setup/busca",
]
# Words that only exist in Portuguese, never in Spanish or English.
SO_PORTUGUES = re.compile(
    r"\b(você|não|nao|são|então|busca nova|buscas|anúncios?|"
    r"senha|usuário|até|já|só|há|nenhum|nenhuma|"
    r"configuração|avançado|próximos|tópico|cadeia)\b|ção\b|ções\b|ã|õ|ê|ç",
    re.IGNORECASE,
)


def _idioma(app, valor: str) -> None:
    with app.state.sf() as s:
        set_settings(s, {"idioma": valor})


def _semear(app) -> None:
    with app.state.sf() as s:
        busca = make_search(s, name="iPhone 13", teto_eur=300)
        anuncio = make_listing(s, id="x1", title="iPhone 13 128GB")
        s.add(
            Silencio(
                listing_id=anuncio.id,
                search_id=busca.id,
                motivo="preco acima do teto mais a margem",
                price_at=anuncio.price,
            )
        )
        s.commit()


@pytest.fixture
def espanhol(monkeypatch):
    """Instance without a chosen language, as a new install."""
    monkeypatch.setattr(i18n, "PADRAO", "es")


class _Visivel(HTMLParser):
    """Text and reader facing attributes of a rendered page."""

    ATRIBUTOS = ("placeholder", "title", "aria-label", "alt", "data-confirm", "data-dica")

    def __init__(self):
        super().__init__()
        self.textos: list[str] = []
        self._pular = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "code"):
            self._pular += 1
        self.textos += [v for k, v in attrs if k in self.ATRIBUTOS and v]

    def handle_endtag(self, tag):
        if tag in ("script", "style", "code"):
            self._pular -= 1

    def handle_data(self, data):
        if not self._pular and data.strip():
            self.textos.append(" ".join(data.split()))


def _textos(html: str) -> list[str]:
    parser = _Visivel()
    parser.feed(html)
    return parser.textos


def test_instancia_nova_abre_em_espanhol(web, espanhol):
    client, _app = web
    html = client.get("/searches").text
    assert '<html lang="es">' in html
    assert "Búsquedas" in html and "Anuncios" in html


def test_painel_em_portugues(web):
    client, app = web
    _idioma(app, "pt-BR")
    html = client.get("/searches").text
    assert '<html lang="pt-BR">' in html
    assert "Buscas" in html and "Anúncios" in html and "Búsquedas" not in html


@pytest.mark.parametrize("pagina", PAGINAS)
def test_pagina_em_espanhol_sem_portugues(web, espanhol, pagina):
    client, app = web
    _semear(app)
    resposta = client.get(pagina)
    assert resposta.status_code == 200
    sobras = [
        t
        for t in _textos(resposta.text)
        # Language names are written in their own language.
        if SO_PORTUGUES.search(t) and t != "Português (Brasil)"
    ]
    assert not sobras, sobras


def test_login_e_primeiro_acesso_em_espanhol(cfg, espanhol):
    app = create_app(cfg, start_threads=False)
    with TestClient(app) as client:
        html = client.get("/setup/conta").text
    assert "Primer acceso" in html and "Contraseña" in html
    assert not [t for t in _textos(html) if SO_PORTUGUES.search(t)]


def test_trocar_o_idioma_no_sistema_vale_na_proxima_pagina(web):
    client, _app = web
    assert "Búsquedas" not in client.get("/searches").text
    resposta = client.post("/system/idioma", data={"idioma": "es"}, follow_redirects=False)
    assert "Idioma%20guardado" in resposta.headers["location"]
    assert "Búsquedas" in client.get("/searches").text


def test_mensagem_de_erro_continua_marcada_como_erro(web, espanhol):
    client, _app = web
    resposta = client.post("/system/idioma", data={"idioma": "xx"}, follow_redirects=False)
    assert 'data-tipo="erro"' in client.get(resposta.headers["location"]).text


def test_recusa_de_csrf_em_espanhol(web, espanhol):
    client, _app = web
    resposta = client.post("/system/idioma", data={"idioma": "es"}, headers={"X-CSRF-Token": "x"})
    assert resposta.status_code == 403
    assert "la página ha caducado" in resposta.text


def test_texto_sem_traducao_cai_no_original(web, espanhol):
    client, _app = web
    with i18n.usando("es"):
        assert i18n._("frase que ninguém traduziu %(n)s", n=3) == "frase que ninguém traduziu 3"
        assert i18n.ngettext("%(num)s gato raro", "%(num)s gatos raros", 2) == "2 gatos raros"
    # A language without a compiled catalog renders the source text.
    with i18n.usando("xx"):
        assert i18n._("Buscas") == "Buscas"
    assert client.get("/searches").status_code == 200


def test_fora_de_um_pedido_o_texto_e_o_original():
    """Logs and tests: only a request or `no_idioma_do_dono` picks a language."""
    assert i18n._("Buscas") == "Buscas"


def _msgids_do_codigo() -> set:
    metodos = [("**/templates/**.html", "jinja2"), ("**.py", "python")]
    opcoes = {"**/templates/**.html": {"trimmed": "true"}}
    achados = extract_from_dir(str(APP), method_map=metodos, options_map=opcoes)
    return {tuple(m) if isinstance(m, tuple) else m for _a, _l, m, _c, _x in achados}


@pytest.mark.parametrize("locale", ["es", "en", "pt_BR"])
def test_catalogo_acompanha_o_codigo(locale):
    """Fails when a new text is missing: run `scripts/traducoes.sh atualizar`."""
    po = APP / "locale" / locale / "LC_MESSAGES" / "messages.po"
    catalogo = read_po(io.BytesIO(po.read_bytes()), locale=locale)
    mensagens = [m for m in catalogo if m.id]
    ids = {m.id if isinstance(m.id, str) else tuple(m.id) for m in mensagens}
    assert _msgids_do_codigo() - ids == set()
    assert ids - _msgids_do_codigo() == set()
    if locale != "pt_BR":
        vazias = [m.id for m in mensagens if not all(_formas(m.string)) or m.fuzzy]
        assert not vazias, vazias
    # A bare "10% do" reads as a placeholder to Babel; only named ones matter here.
    erros = [(m.id, e) for m, e in catalogo.check() if "%(" in str(m.id)]
    assert not erros, erros


def _formas(texto) -> tuple:
    return texto if isinstance(texto, tuple) else (texto,)


def test_textos_do_js_estao_na_lista():
    js = (APP / "api" / "static" / "app.js").read_text(encoding="utf-8")
    usados = set(re.findall(r'\bt\(\s*"((?:[^"\\]|\\.)*)"', js))
    assert usados, "app.js deveria traduzir com t()"
    faltando = {u.encode().decode("unicode_escape").encode("latin-1").decode() for u in usados}
    assert faltando - set(TEXTOS_JS).union(*PLURAIS_JS) == set()


# Names and symbols that are the same in every language.
IGUAIS = re.compile(
    r"Wallapop Bot|Wallapop|Telegram|Gemini|JSON|HTTPS?|/start|/newbot|@BotFather"
    r"|\b(MB|ID|UTC|min|ok|proxy)\b"
)
ATRIBUTOS_LIDOS = re.compile(r'\b(?:placeholder|title|aria-label|alt|data-confirm)="([^"]*)"')


def _texto_solto(fonte: str) -> list[str]:
    """Letters in a template that are not inside `_()` or a `trans` block."""
    for bloco in (
        r"\{#.*?#\}",
        r"\{%-?\s*trans\b.*?endtrans\s*-?%\}",
        r"<(script|style|code)\b.*?</\1>",
    ):
        fonte = re.sub(bloco, " ", fonte, flags=re.S)
    fonte = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", " ", fonte, flags=re.S)
    soltos = ATRIBUTOS_LIDOS.findall(fonte)
    # Tags may carry `>` inside quoted attributes.
    soltos += re.split(r"""<(?:[^<>"']|"[^"]*"|'[^']*')*>""", fonte)
    limpos = (" ".join(IGUAIS.sub(" ", t).split()) for t in soltos)
    return [t for t in limpos if re.search(r"[^\W\d_]{2,}", re.sub(r"&\w+;", " ", t))]


@pytest.mark.parametrize("nome", sorted(p.name for p in TEMPLATES.glob("*.html")))
def test_template_sem_texto_fora_da_traducao(nome):
    assert _texto_solto((TEMPLATES / nome).read_text(encoding="utf-8")) == []


def test_o_detector_de_texto_solto_funciona():
    assert _texto_solto('<p title="Ajuda">{{ x }} anúncios</p>') == ["Ajuda", "anúncios"]
    assert _texto_solto('<p>{{ _("a") }}{% trans %}<b>b</b>{% endtrans %}</p>') == []


def test_token_csrf_existe_na_tela_em_espanhol(web, espanhol):
    client, _app = web
    assert token_csrf(client, "/system")
