"""Cracked, faulty or replaced front screens are blocked; back glass is not.

Phrases come from real listings.
"""

import pytest

from app.ai.portao import MOTIVO_ABAIXO_DO_PISO, MOTIVO_TELA, explica_alvo
from app.models import Analysis, Listing, Search
from app.tela import problema_de_tela

COM_PROBLEMA = [
    "Pantalla no reconocida y bateria no dura mucho",
    "Mensaje de pantalla desconocida",
    "solo le cambie el chasis y la pantalla todo lo demas es original",
    "Pantalla rota",
    "Tiene la pantalla rota como se aprecia en las fotos",
    "la pantalla está un poco rota y la parte trasera también",
    "Pantalla Rota pero con perfecto funcionamiento",
    "Pantalla rota tapa trasera rota cristal de la cámara roto",
    "unicamente tiene la pantalla agrietada",
    "- Pantalla con grietas",
    "- Pantalla con rotura visible en el lateral izquierdo",
    "- Pantalla frontal con grietas de rotura, pero funciona",
    "Apple Watch Series 10 42mm GPS, con pantalla rajada",
    "Además, tiene una grieta en la parte superior de la pantalla",
    "- Cristal superior con rotura visible",
    "Cristal delantero con pequeña raya y rajado",
    "iPhone 12 Pro Max con la pantalla dañada en la parte inferior",
    "-Pantalla superficialmente dañada pero en buen estado",
    "Tiene un golpe en la pantalla, aunque funciona perfectamente",
    "MacBook Pro 14 (2021) M1 16Gb - Pantalla Averiada",
    "Dañado en pantalla y carcasa por caída",
    "iPhone 16 Pro Max con pantalla que presenta líneas verticales visibles",
    "- Franja vertical iluminada en el lateral izquierdo de la pantalla",
    "-Manchas en la pantalla negras",
    "la pantalla tiene una mancha oscura",
    "Hay un píxel oscuro en la pantalla, también visible en las fotos",
    "Tiene un puntito negro muy pequeño en un lado de la pantalla",
    "- Esquina superior derecha de la pantalla en negro",
    "La pantalla no va se le ha de cambiar",
    "El táctil no funciona",
    "La pantalla fue cambiada anteriormente y no es original",
    "la pantalla esta sustituida y la bateria tambien",
    "Pantalla y tapa trasera cambiada",
    "Pantalla, bateria y tapa trasera cambiadas",
    "Bateria, tapa trasera y pantalla cambiadas compatibles",
    "Tiene pantalla cambiada",
    "Pantalla delantera cambiada",
    "Pantalla: Recién cambiada, impecable y sin marcas",
    "La pantalla se ha sustituido recientemente y funciona correctamente",
    "* La pantalla ha sido reemplazada y no es original de Apple",
    "Salud de batería 85 % funciona todo perfecto pantalla está cambiado",
    "solo ha cambiado la pantalla está como nuevo",
    "Cambio de pantalla: 13/11/2026",
    "Recambio de pantalla",
    "Necesita cambio de pantalla y tapa trasera",
    "hay que cambiarle la pantalla y ya",
    "le cambié la pantalla hace un mes",
    "128gb tiene la pantalla y la camara reparadas que no son originales",
    "Pantalla no original",
    "iPhone 16 Pro Max (Pantalla no original)",
    "se informa de que la pantalla no es original",
    "- Pantalla de alta resolución no original",
    "PANTALLA COMPATIBLE",
    "la pantalla es una hard oled de muy buena calidad",
    "pantalla nueva puesta la semana pasada",
    "Sin true tone",
    "La pantalla està trencada",
    "La pantalla se tiene que cambiar y una cámara tiene una raya",
    "Tiene la pantalla delantera y trasera rota por una caída",
    "Pantalla algo despegada en la parte superior",
    "Face ID no funciona debido a un golpe que dañó la pantalla",
    "ecra partido um pouco  aceito propostas",
    "tiene un pequeño pixel al lado izquierdo",
    "en la pantalla tiene una zona de pixeles",
    "en buen estado, un punto blanco en la pantalla",
    "en la esquina salen unos puntos blanco, apenas se notan",
    "la pantalla delantera esta partida",
    "tiene un pixel muerto",
    "solo tiene una manchita en el lado derecho de la pantalla",
    "-raja pequeña que no se nota abajo a la izquierda de la pantalla",
    "iPhone 15 Pro Max en color gris, con un pequeño lunar en la pantalla",
    "Pequeño defecto en la pantalla, no afecta en nada más que está ahí",
    "- iphone reacondicionado pantalla, tapa y batería cambiada",
    "Tiene la parte trasera nueva, la batería y la pantalla Es de Soft To LED 120 Hz",
    "condizioni estetiche non perfette ma display nuovo compatibile immacolato",
    "- pantalla de 5.4 pulgadas compatible recién cambiada",
    "Tiene una raja que no afecta a la pantalla, solo cristal",
    "golpe en la zona de abajo a la izquierda que las rayas se han extendido hacia arriba en la pantalla",
    "Unicamente tiene un pequeño picazo en la parte inferior de la pantalla",
    "El telefono tiene dos picados en la pantalla y no afecta nada",
]

SEM_PROBLEMA = [
    "le cambié la batería y la pantalla está perfecta",
    "sin avisos de pantalla desconocida",
    "Batería no reconocida, pantalla perfecta",
    "iPhone 13 Pro 128GB, todo funciona",
    "Tiene el cristal trasero roto, tal como se aprecia en las fotografías",
    "cristal trasero roto",
    "Parte trasera del cristal rota",
    "Unico fallo estético por la pantalla trasera rajada",
    "Pantalla en perfecto estado y trasera rota",
    "pantalla perfecta, batería cambiada",
    "Pantalla impecable y cambiada la batería",
    "Tapa trasera cambiada",
    "La pantalla está impecable, pero la parte de atrás tiene un golpe",
    "Tiene el cristal trasero roto y el frontal bastante rallado",
    "Pantalla original, nunca sustituida",
    "La pantalla nunca ha sido cambiada",
    "Pantalla sin ningún pixel muerto",
    "PANTALLA ORIGINAL sin líneas ni manchas",
    "Sin golpes, ni rayones en pantalla ni trasera",
    "No tiene ningún arañazo ni marca en la pantalla",
    "No tiene la pantalla rota",
    "Pantalla con pequeños arañazos",
    "- una raya en la pantalla",
    "Pantalla Super Retina XDR de 6,7 pulgadas",
    "Pantalla OLED de 6,1 pulgadas",
    "Siempre con protector de pantalla y carcasa",
    "-pantalla con protector roto",
    "Protector de Pantalla recien puesto y nuevo",
    "La rotura que se aprecia en las fotos es el cristal protector",
    "Si se observa alguna grieta es el protector de pantalla, la pantalla está impecable",
    "- Pantalla delantera como nueva (lleva puesto un cristal templado un poco dañado)",
    "la caja de titanio y la pantalla son nuevas",
    "cambio por iPhone 14, pantalla perfecta",
    "El cristal de la cámara está roto",
    "Lo roto que se ve es de la pantalla protectora",
    "Sin arañazos ni pantalla rota",
    "Nada de golpes ni pantalla rota",
    "estado estético: sem ecrã partido nem danos graves",
    "la cámara tiene una pequeña mancha",
    "la caja tiene una mancha en la parte de abajo",
    "cámara integrada de 12 megapíxeles",
    "la raja no esta en la pantalla",
    "la raja de la pantalla es el cristal de protección",
    "la manchita de la pantalla es una burbuja de aire del protector",
    "la cámara del 0,5 tiene una manchita blanca a causa de una grieta",
    'Pantalla táctil de 12,3" compatible con lápiz',
    "solo defectos meramente estéticos en la pantalla y la carcasa",
    "tiene pequeños defectos de arañazos en la pantalla",
    "No tiene ni un solo arañazo, golpe ni defecto estético en pantalla, bordes",
    "pantalla perfecta y el único defecto es la batería",
    "",
    # scratches that do not spread are cosmetic
    "Tiene unas rayas en la pantalla, nada grave",
]


@pytest.mark.parametrize("texto", COM_PROBLEMA)
def test_tela_com_problema_ou_trocada_e_detectada(texto):
    assert problema_de_tela(texto) is not None


@pytest.mark.parametrize("texto", SEM_PROBLEMA)
def test_frase_sem_problema_de_tela_passa(texto):
    assert problema_de_tela(texto) is None


# a screen replaced by Apple is original and does not block
TROCA_NA_APPLE = [
    "Pantalla cambiada en Apple, tengo factura",
    "Cambio de pantalla hecho en el SAT oficial de Apple",
    "Pantalla reemplazada por Apple en garantía",
    "pantalla nueva puesta en la Apple Store",
]

# damage, non-original parts and other parts still block
TROCA_QUE_CALA = [
    "Pantalla cambiada (genérica). Batería cambiada en Apple",
    "Pantalla rota, la llevo a Apple",
    "hay que cambiar la pantalla en Apple",
    "pantalla cambiada en Apple pero no es original",
    "cambiada en Apple la pantalla rota",
]


@pytest.mark.parametrize("texto", TROCA_NA_APPLE)
def test_troca_feita_na_apple_passa(texto):
    assert problema_de_tela(texto) is None


@pytest.mark.parametrize("texto", TROCA_QUE_CALA)
def test_troca_na_apple_com_outro_problema_continua_calando(texto):
    assert problema_de_tela(texto) is not None


def test_troca_na_apple_no_titulo_vale_para_a_descricao():
    assert (
        problema_de_tela("iPhone 14", "Pantalla cambiada en Apple con factura", "pantalla cambiada")
        is None
    )


def test_dano_na_apple_nunca_e_desculpado():
    assert problema_de_tela("iPhone", "cambiada en Apple la pantalla", "pantalla rota") is not None


def _cenario(preco=100.0, teto=550, descricao="", perfil="iphone", extracted=None):
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=70,
        teto_eur=teto,
        margem_pct=10,
        variantes_permitidas="",
        profile_key=perfil,
    )
    listing = Listing(id="x1", title="iPhone", description=descricao, price=preco)
    analysis = Analysis(
        listing_id="x1", trigger="new", score=80, profile_key=perfil, extracted=extracted
    )
    return search, listing, analysis


@pytest.mark.parametrize("perfil", ["iphone", "ipad", "watch", "macbook"])
def test_portao_descarta_tela_com_problema(perfil):
    cenario = _cenario(descricao="Pantalla rota", perfil=perfil)
    assert explica_alvo(*cenario) == (False, MOTIVO_TELA)


def test_portao_le_tambem_os_defeitos_extraidos():
    cenario = _cenario(extracted='{"defects": ["pantalla agrietada"]}')
    assert explica_alvo(*cenario) == (False, MOTIVO_TELA)


def test_carro_com_tela_quebrada_no_painel_nao_e_assunto():
    cenario = _cenario(perfil="veiculo", descricao="Pantalla rota", preco=5000, teto=6000)
    assert explica_alvo(*cenario)[0] is True


def test_preco_simbolico_abaixo_de_dez_por_cento_do_teto_cala():
    assert explica_alvo(*_cenario(preco=1)) == (False, MOTIVO_ABAIXO_DO_PISO)
    assert explica_alvo(*_cenario(preco=54.99)) == (False, MOTIVO_ABAIXO_DO_PISO)
    assert explica_alvo(*_cenario(preco=55))[0] is True


def test_sem_teto_nao_ha_piso():
    assert explica_alvo(*_cenario(preco=1, teto=None))[0] is True


@pytest.mark.parametrize(
    "texto",
    [
        "pantalla estropeada falta cambiarla",
        "pantalla en negro, no responde",
        "con la pantalla encendida no se ve nada",
    ],
)
def test_estropeada_e_tela_apagada_sem_imagem_calam(texto):
    assert problema_de_tela(texto) is not None


@pytest.mark.parametrize(
    "texto",
    [
        "pequeño golpe mirar imagenes por lo demás perfecto pantalla perfecta",
        "tiene un golpe en el lateral, solo se ve con la pantalla en negro",
        "un pequeño arañazo, pero con la pantalla encendida no se ve",
    ],
)
def test_golpe_fora_da_tela_e_tela_apagada_passam(texto):
    assert problema_de_tela(texto) is None
