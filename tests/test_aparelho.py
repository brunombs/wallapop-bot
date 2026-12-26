"""Back glass, lock and title model on iPhone.

Phrases taken from real production listings.
"""

import pytest

from app.ai.portao import (
    MOTIVO_BLOQUEIO,
    MOTIVO_CAMERA,
    MOTIVO_FORA_DA_VARIANTE,
    MOTIVO_GOLPE,
    MOTIVO_TRASEIRA_ABAIXO,
    MOTIVO_TRASEIRA_ACIMA,
    MOTIVO_TRASEIRA_BANDA,
    MOTIVO_VIDRO,
    explica_alvo,
)
from app.aparelho import (
    bloqueio,
    camera_ou_face_id,
    titulo_contradiz_modelo,
    vidro_sem_lado,
    vidro_trincado,
)
from app.models import Analysis, Listing, Search

VIDRO_TRINCADO = [
    "Presenta daños visibles en la parte trasera",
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
    # these leaked to Telegram
    "Único desperfecto: tiene el cristal trasero roto, tal como se aprecia",
    "- Estado estético: Tapa rota, pantalla perfecta",
    "- trasero fisurado",
]

VIDRO_OK = [
    "La parte trasera no presenta daños visibles",
    "Sin golpes, ni rayones en pantalla ni trasera",
    "parte trasera sin roturas",
    "la cámara tiene el cristal roto y las fotografías salen un poco nubladas",
    "- solo tiene el cristal roto de la camara pero no influye en nada",
    "protector de cristal roto",
    "protector trasero roto",
    "la tapa de la cámara está rota",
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
    # these leaked to Telegram
    "Iphone 15 Pro Max 256GB No se tiene acceso de la nube. Está como nuevo",
    "Batería 85% No recuerdo la clave pin",
    "se puede usar sin iCloud hasta pasado 3 días porque se me olvido la contraseña",
    "batería 85 me olvide la contraseña de icluod",
    "no me acuerdo de la contraseña se vende como esta por eso ese precio",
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
    "te doy la contraseña de desbloqueo al entregarlo",
    "olvidé decir que incluye cargador",
]


@pytest.mark.parametrize("texto", VIDRO_TRINCADO)
def test_frase_de_vidro_trincado_e_detectada(texto):
    assert vidro_trincado(texto) is not None


@pytest.mark.parametrize("texto", VIDRO_OK)
def test_frase_sem_vidro_trincado_passa(texto):
    assert vidro_trincado(texto) is None


@pytest.mark.parametrize("texto", BLOQUEADO)
def test_frase_de_aparelho_bloqueado_e_detectada(texto):
    assert bloqueio(texto) is not None


@pytest.mark.parametrize("texto", LIVRE)
def test_frase_de_aparelho_livre_passa(texto):
    assert bloqueio(texto) is None


@pytest.mark.parametrize(
    "titulo,chave,esperado",
    [
        ("iPhone 14 Pro Max 256GB Negro", "iphone_15_pro_max_256", True),
        ("iPhone XS Pro Max color negro", "iphone_12_pro_max_128", True),
        ("iPhone 16 Pro Max", "iphone_18_pro_max_256", True),
        ("Iphone15 pro max 256", "iphone_15_pro_max_256", False),
        ("iPhone 15 Pro Max 256GB", "iphone_15_pro_max_256", False),
        ("Apple Pro Max azul 256", "iphone_15_pro_max_256", False),
        ("iPhone 15 Pro Max", None, False),
    ],
)
def test_titulo_so_contradiz_o_modelo_quando_cita_outro_iphone(titulo, chave, esperado):
    assert titulo_contradiz_modelo(titulo, chave) is esperado


def _cenario(
    titulo="iPhone 15 Pro Max",
    descricao="",
    perfil="iphone",
    variantes="iphone_15_pro_max*",
    chave="iphone_15_pro_max_256",
    preco=450,
    teto=500,
):
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=70,
        teto_eur=teto,
        margem_pct=10,
        variantes_permitidas=variantes,
        profile_key=perfil,
    )
    listing = Listing(id="x1", title=titulo, description=descricao, price=preco)
    analysis = Analysis(
        listing_id="x1",
        trigger="new",
        score=80,
        profile_key=perfil,
        variant_key=chave,
        discount_pct=0.2,
    )
    return search, listing, analysis


# Rule: "550 for a perfect one; with a cracked back, 500". A 500 ceiling with a
# cracked back becomes 450, and the 10% margin becomes 5%.
@pytest.mark.parametrize(
    "preco,esperado",
    [
        (450, (True, MOTIVO_TRASEIRA_ABAIXO)),
        (470, (True, MOTIVO_TRASEIRA_BANDA)),
        (480, (False, MOTIVO_TRASEIRA_ACIMA)),
    ],
)
def test_traseira_trincada_baixa_o_teto_do_iphone(preco, esperado):
    cenario = _cenario(descricao="Defectos: cristal trasero agrietado", preco=preco)
    assert explica_alvo(*cenario) == esperado


def test_iphone_perfeito_no_mesmo_preco_passa_na_banda():
    assert explica_alvo(*_cenario(preco=540))[0] is True


def test_traseira_trincada_sem_teto_ainda_cala():
    cenario = _cenario(descricao="- parte trasera rota", teto=None)
    assert explica_alvo(*cenario) == (False, MOTIVO_VIDRO)


def test_vidro_sem_dizer_o_lado_cala_porque_pode_ser_a_tela():
    assert explica_alvo(*_cenario(descricao="- cristal roto")) == (False, MOTIVO_VIDRO)
    assert vidro_sem_lado("cristal trasero roto") is None
    assert vidro_sem_lado("rotura visible en el cristal posterior cerca del modulo") is None
    assert vidro_sem_lado("pequeña fisura en la esquina superior derecha del cristal") is not None
    assert (
        vidro_sem_lado(
            "Tiene un poco estallado el cristal que casi no se nota aparte lleva protector de pantalla"
        )
        is not None
    )


@pytest.mark.parametrize(
    "descricao",
    [
        "- El x5 de la camara no funciona - Se vende sin caja",
        "⚠️ Detalle: la cámara frontal (selfie) muestra un tono violeta notable",
        "El modulo de la camara delantera se a estopeado asi que no le trabaja el (Face ID)",
        "NO funciona Face ID NO funciona el flash",
        "- cámara frontal no funciona pero si desbloquea movil face",
        "La cámara presenta problemas de enfoque y parpadeo al usar los aumentos",
        "tiene el cristal de una de las lentes de la cámara roto",
        "iPhone 13 Pro 128GB verde - sin Face ID",
    ],
)
def test_portao_cala_face_id_ou_camera_com_defeito(descricao):
    assert explica_alvo(*_cenario(descricao=descricao)) == (False, MOTIVO_CAMERA)


@pytest.mark.parametrize(
    "texto",
    [
        "Face ID, cámaras y sonido funcionando perfectamente",
        "Cámaras, Face ID, altavoces y botones funcionando perfectamente",
        "lo que se ve roto es el protector no las cámaras",
        "protector de cámara roto",
        "- Módulo de cámaras trasero con acabado en negro",
        "Funda con marco de cámara en tono rosado",
        "Sistema de triple cámara trasera",
        "la cámara no tiene ningún golpe ni rotura",
        "las cámaras funcionan y la tapa trasera rota",
    ],
)
def test_camera_e_face_id_bons_passam(texto):
    assert camera_ou_face_id(texto) is None


def test_traseira_trincada_fora_do_iphone_segue_a_regra_antiga():
    cenario = _cenario(
        descricao="- parte trasera rota", perfil="ipad", variantes="", chave="ipad_air"
    )
    assert explica_alvo(*cenario)[0] is True


def test_portao_cala_aparelho_bloqueado():
    assert explica_alvo(*_cenario(descricao="icloud bloqueado")) == (False, MOTIVO_BLOQUEIO)


def test_portao_cala_modelo_do_titulo_diferente():
    cenario = _cenario(titulo="iPhone 14 Pro Max 256GB Negro")
    assert explica_alvo(*cenario) == (False, MOTIVO_FORA_DA_VARIANTE)


def test_sem_lista_de_variantes_o_titulo_nao_importa():
    cenario = _cenario(titulo="iPhone 14 Pro Max 256GB Negro", variantes="")
    assert explica_alvo(*cenario)[0] is True


def test_portao_deixa_passar_anuncio_sem_defeito():
    assert explica_alvo(*_cenario(descricao="Bateria 88%, libre de icloud"))[0]


def _com_mediana(cenario, mediana, desconto):
    search, listing, analysis = cenario
    analysis.ref_price = mediana
    analysis.discount_pct = desconto
    return search, listing, analysis


def test_iphone_caro_a_menos_da_metade_da_mediana_e_golpe():
    # Real alert: "iPhone 17 Pro Max Azul" at 450 EUR, median 1,098
    cenario = _com_mediana(_cenario(preco=450), 1098, 0.59)
    assert explica_alvo(*cenario) == (False, MOTIVO_GOLPE)


@pytest.mark.parametrize(
    "mediana,desconto",
    [
        (1098, 0.36),  # 17 Pro Max at 700: cheap, but not half
        (200, 0.50),  # cheap iPhone: 100 EUR for a 12 Pro may just be a hurry
    ],
)
def test_desconto_comum_ou_iphone_barato_nao_e_golpe(mediana, desconto):
    cenario = _com_mediana(_cenario(preco=450), mediana, desconto)
    assert explica_alvo(*cenario)[0] is True


def test_traseira_trincada_explica_o_preco_baixo():
    cenario = _com_mediana(
        _cenario(descricao="iPhone 15 Pro Max con la PARTE TRASERA ROTA", preco=280), 560, 0.50
    )
    assert explica_alvo(*cenario) == (True, MOTIVO_TRASEIRA_ABAIXO)


# real listings from the corpus
@pytest.mark.parametrize(
    "texto,calar",
    [
        ("Le falla la camara delantera", True),
        ("la cámara trasera falla", True),
        ("no le falla la camara", False),
        ("Falla el altavoz", False),
    ],
)
def test_verbo_antes_da_peca_so_cala_quando_a_camera_falha(texto, calar):
    assert bool(camera_ou_face_id(texto)) is calar


@pytest.mark.parametrize(
    "texto,calar",
    [
        ("libre de fábrica y sin ningún tipo de bloqueo de iCloud, listo", False),
        ("tiene bloqueo de iCloud", True),
        ("no tiene ningún tipo de bloqueo de icloud", False),
    ],
)
def test_bloqueio_negado_com_ningun_tipo_nao_conta(texto, calar):
    assert bool(bloqueio(texto)) is calar
