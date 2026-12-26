"""Ray-Ban Meta vetoes in the gate (`rayban.veto_de_oculos`).

Only glasses that need no repair should alert. Phrases are real listing
excerpts; silencing a good listing is the costly error, so every measured false
positive has a test.
"""

import pytest

from app.ai.portao import MOTIVO_OCULOS, explica_alvo
from app.models import Analysis, Listing, Search
from app.products.rayban import VETOS, veto_de_oculos


@pytest.mark.parametrize(
    "descricao,motivo",
    [
        # no charging case
        (
            "Gafas inteligentes Ray-Ban Meta de segunda generación.\n- se entregan sin estuche.",
            VETOS["sin_estuche"],
        ),
        ("> Las vendo sin estuche de carga. El estuche oficial vale 95€", VETOS["sin_estuche"]),
        ("(solo montura sin estuche) base de carga compatible", VETOS["sin_estuche"]),
        ("- sin funda  solos las. gafas  el precio es negociable", VETOS["sin_estuche"]),
        ("son meta pero no tiene su funda y nose si graban", VETOS["sin_estuche"]),
        ("Solo las gafas, perdí el estuche de carga.", VETOS["sin_estuche"]),
        # scratched, broken or missing lens
        (
            "Presentan un arañazo en el cristal izquierdo, que se muestra en las fotografías",
            VETOS["lente_rayada"],
        ),
        (
            "En buen estado. Cristal con algun arañazo y estuche desgastado de ahi el precio.",
            VETOS["lente_rayada"],
        ),
        ("los cristales tienen algun rayajo como se puede ver en las fotos", VETOS["lente_rayada"]),
        ("!!atencion sin cristales ya que usaba los mios graduados!!", VETOS["lente_rota"]),
        ("Atención no lleva cristales ya que utilize los míos graduados", VETOS["lente_rota"]),
        # broken temple
        ("Gafas Ray-Ban Wayfarer Gen 2 Patilla Rota", VETOS["patilla_rota"]),
        ("tiene la patilla izquiera un poco partida, abria que cambiarla", VETOS["patilla_rota"]),
        # faulty electronics
        (
            "lo único,por eso el precio,que la camara no funciona ya que se quito el led",
            VETOS["falla_funcion"],
        ),
        ("Unico problema no se conecta al bluetooth por eso su precio.", VETOS["no_funciona"]),
        ("el panel táctil derecho no responde actualmente", VETOS["falla_funcion"]),
        ("leer bien.....no cargan!!!\nen excelente estado estético", VETOS["no_funciona"]),
        # prescription lenses fitted, originals missing
        (
            "los cristales verdes transitions estan graduados, las gafas se entregan con "
            "ellos, el cliente tendra que realizar el cambio",
            VETOS["graduada_sin_original"],
        ),
        (
            "- están graduadas ( habría que cambiar el cristal)\n- solo un mes de uso",
            VETOS["graduada_sin_original"],
        ),
        (
            "Rayban meta gen 2 graduadas con miopía y lentes transitions.",
            VETOS["graduada_sin_original"],
        ),
    ],
)
def test_oculos_com_defeito_real_e_calado(descricao, motivo):
    assert veto_de_oculos("Gafas Ray-Ban Meta Gen 2", descricao) == motivo


@pytest.mark.parametrize(
    "descricao",
    [
        # Case included, or "cargador" meaning the wall plug.
        "Incluye estuche de transporte en tono marrón.",
        "no incluye cargador, pero se cargan con cualquier cargador usb",
        "solo las gafas con su estuche y cable cargador",
        "Precintadas, SIN USO. Estuche de transporte incluido.",
        # undamaged lens, negated in several forms
        "funcionan perfectamente, no tienen ningún golpe ni rayada en las lentes.",
        "lentes sin ningun arañazo, estado impecable",
        "totalmente funcionales, sin rayones en los lentes ni partes rotas.",
        "los cristales están impecables (sin arañazos). funcionan al 100%.",
        "las lentes no llevan ningun arañazo y *no* son graduadas.",
        # prescription lens not fitted, or original included
        "montura apta para lentes graduadas con muchos tipos de lentes",
        "admite lentes graduadas de muchos tipos para elegir.",
        "las vendo porque me las he comprado graduadas para poder usarlas todo el dia.",
        "me enteré que se equivocaron en mi graduación. Conservo los cristales originales de sol.",
        "tiene los cristales graduados pero tengo los originales de sol.",
        "cristales verdes a estrenar, ya que llevaba instalados unos cristales graduados.",
        "lentes transitions sin graduación, que pasan de claras a oscuras",
        # Meta account mentioned as a selling point
        "se entregan restablecidas de fábrica y desvinculadas de mi cuenta",
        # talking about defects in general
        "asegurarme de que no vendo algo que no funciona",
        "Funcionan perfectamente, cámara y audio impecables.",
    ],
)
def test_oculos_em_bom_estado_passa(descricao):
    assert veto_de_oculos("Gafas Ray-Ban Meta Gen 2", descricao) is None


def test_le_os_defeitos_que_a_ia_extraiu():
    assert veto_de_oculos("Ray-Ban Meta Gen 2", "", "patilla rota") == VETOS["patilla_rota"]


def test_estojo_que_so_a_ia_deu_por_falta_nao_cala():
    descricao = "Gafas en prefecto estado, tienen unos 3 meses, estan como nuevas."
    assert veto_de_oculos("Rayban meta 2 headliner", descricao, "sin estuche de carga") is None


def _cenario(descricao, perfil="rayban"):
    search = Search(
        name="rb",
        url="u",
        api_params="{}",
        min_score=70,
        teto_eur=200,
        margem_pct=15,
        variantes_permitidas="",
        profile_key=perfil,
    )
    listing = Listing(id="r1", title="Gafas Ray-Ban Meta Gen 2", description=descricao, price=150.0)
    analysis = Analysis(
        listing_id="r1", trigger="new", score=80, profile_key=perfil, extracted="{}"
    )
    return search, listing, analysis


def test_portao_cala_o_oculos_sem_estojo():
    assert explica_alvo(*_cenario("se entregan sin estuche.")) == (False, MOTIVO_OCULOS)


def test_portao_deixa_passar_o_oculos_bom():
    assert explica_alvo(*_cenario("Incluye estuche de carga y caja."))[0] is True


def test_a_trava_e_so_do_ray_ban():
    # on an iPhone, "sin funda" is a cover
    assert explica_alvo(*_cenario("se entrega sin funda", perfil="iphone"))[0] is True
