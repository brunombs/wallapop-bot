"""Vidro traseiro, bloqueio e modelo do titulo no iPhone (regra de 06/12/2026).

Frases tiradas de anuncios reais da producao.
"""
import pytest

from app.ai.portao import (MOTIVO_BLOQUEIO, MOTIVO_FORA_DA_VARIANTE,
                           MOTIVO_VIDRO, explica_alvo)
from app.aparelho import bloqueio, titulo_contradiz_modelo, vidro_trincado
from app.models import Analysis, Listing, Search

VIDRO_TRINCADO = [
    "presenta la parte trasera agrietada, yo lo he estado usando así con una funda",
    "todo bien a excepción de que la parte de atrás esta rajada",
    "unico problema la parte de atrás partida",
    "iPhone 16 Pro Max en color dorado,cristal roto y parte de atrás",
    "- parte trasera rota",
    "tiene una grieta en la carcasa trasera",
    "rotura visible en el cristal posterior cerca del módulo de cámara",
    "el vidrio posterior está un poco agrietado pero no afecta el funcionamiento",
    "el teléfono tiene un vinilo trasero porque el cristal está estallado",
    "- cristal roto",
    "la parte trasera está resquebrajada",
]

VIDRO_OK = [
    "Sin golpes, ni rayones en pantalla ni trasera",
    "parte trasera sin roturas",
    "la cámara tiene el cristal roto y las fotografías salen un poco nubladas",
    "- solo tiene el cristal roto de la camara pero no influye en nada",
    "protector de cristal roto",
    "-el cristal esta roto pero es el protector",
    "la rotura que se ve en la parte de atrás es una rotura del protector",
    "Tapa trasera cambiada",
    "Pantalla Super Retina XDR de 6,7 pulgadas",
    "",
]

BLOQUEADO = [
    "icloud bloqueado",
    "CAMBIO O VENDO, bloqueado por la operadora",
    "importante: bloqueado para el operador estadounidense at&t",
    "hay que liberarlo en españa",
    "- telefono movil no liberado solo coge wifi",
    "bloqueo de activación",
    "desconozco si tiene icloud activado o no",
    "pero se encuentra bloqueada por imei",
    "mdm con bypass funcional",
]

LIVRE = [
    "sin cuenta de icloud",
    "se entrega restaurado y desvinculado de icloud",
    "libre de fabrica para cualquier operador",
    "libre para cualquier compañía",
    "desbloqueado de icloud",
    "- desbloqueado de operador",
    "not blacklisted or blocked",
    "todas las piezas originales y sin restricciones de sim/bloqueo de icloud",
    "el teléfono está liberado y listo para utilizarse con cualquier operador",
    "solo se ven con el movil bloqueado",
    "no esta bloqueado por ninguna operadora",
]


@pytest.mark.parametrize("texto", VIDRO_TRINCADO)
def test_vidro_trincado(texto):
    assert vidro_trincado(texto) is not None


@pytest.mark.parametrize("texto", VIDRO_OK)
def test_vidro_ok(texto):
    assert vidro_trincado(texto) is None


@pytest.mark.parametrize("texto", BLOQUEADO)
def test_bloqueado(texto):
    assert bloqueio(texto) is not None


@pytest.mark.parametrize("texto", LIVRE)
def test_livre(texto):
    assert bloqueio(texto) is None


@pytest.mark.parametrize("titulo,chave,esperado", [
    ("iPhone 14 Pro Max 256GB Negro", "iphone_15_pro_max_256", True),
    ("iPhone XS Pro Max color negro", "iphone_12_pro_max_128", True),
    ("iPhone 16 Pro Max", "iphone_18_pro_max_256", True),
    ("Iphone15 pro max 256", "iphone_15_pro_max_256", False),
    ("iPhone 15 Pro Max 256GB", "iphone_15_pro_max_256", False),
    ("Apple Pro Max azul 256", "iphone_15_pro_max_256", False),
    ("iPhone 15 Pro Max", None, False),
])
def test_titulo_contradiz_modelo(titulo, chave, esperado):
    assert titulo_contradiz_modelo(titulo, chave) is esperado


def _cenario(titulo="iPhone 15 Pro Max", descricao="", perfil="iphone",
             variantes="iphone_15_pro_max*", chave="iphone_15_pro_max_256"):
    search = Search(name="alvo", url="u", api_params="{}", min_score=70,
                    teto_eur=500, margem_pct=10, variantes_permitidas=variantes,
                    profile_key=perfil)
    listing = Listing(id="x1", title=titulo, description=descricao, price=450)
    analysis = Analysis(listing_id="x1", trigger="new", score=80,
                        profile_key=perfil, variant_key=chave)
    return search, listing, analysis


def test_portao_cala_traseira_trincada_no_iphone():
    assert explica_alvo(*_cenario(descricao="- parte trasera rota")) == (
        False, MOTIVO_VIDRO)


def test_traseira_trincada_fora_do_iphone_segue_a_regra_antiga():
    cenario = _cenario(descricao="- parte trasera rota", perfil="ipad",
                       variantes="", chave="ipad_air")
    assert explica_alvo(*cenario)[0] is True


def test_portao_cala_bloqueio():
    assert explica_alvo(*_cenario(descricao="icloud bloqueado")) == (
        False, MOTIVO_BLOQUEIO)


def test_portao_cala_modelo_do_titulo_diferente():
    cenario = _cenario(titulo="iPhone 14 Pro Max 256GB Negro")
    assert explica_alvo(*cenario) == (False, MOTIVO_FORA_DA_VARIANTE)


def test_sem_lista_de_variantes_o_titulo_nao_importa():
    cenario = _cenario(titulo="iPhone 14 Pro Max 256GB Negro", variantes="")
    assert explica_alvo(*cenario)[0] is True


def test_anuncio_limpo_passa():
    assert explica_alvo(*_cenario(descricao="Bateria 88%, libre de icloud"))[0]
