"""Off-platform contact and foreign-language scam heuristics (`app/golpe.py`)."""

import pytest

from app.ai.portao import MOTIVO_CONTATO_EXTERNO, MOTIVO_IDIOMA_ESTRANGEIRO, explica_alvo
from app.golpe import contato_externo, idioma_estrangeiro
from tests.test_tela import _cenario


@pytest.mark.parametrize(
    "texto",
    [
        "512GB de capacidad, whatsapp 684 207 972",
        "Whatsapp 3773634429 Prezzo 750€",
        "Escribeme por WhatsApp para mas fotos",
        "Escríbeme por WhatsApp",
        "Háblame por whatsapp",
        "Contáctame por Telegram",
        "Llámame al 612 345 678",
        "Cualquier duda no dudes en llamarme al 612 345 678",
        "No dudes en escribirme al 612 345 678",
        "No dudes en contactarme por WhatsApp",
        "Solo atiendo por wasap al 612-345-678",
        "Contacto por Telegram @vendedor_falso",
        "Mas info en t.me/tienda_fake",
        "Telefono 611 22 33 44",
        "Hablame por WhatsApp",
    ],
)
def test_contato_externo_e_detectado(texto):
    assert contato_externo(texto) is not None


@pytest.mark.parametrize(
    "texto",
    [
        "El movil funciona correctamente para llamadas, WhatsApp, redes, navegacion",
        "Ideal para usar WhatsApp e Instagram",
        "Probado en WhatsApp",
        "Sin problemas en WhatsApp",
        "uso solo whatsapp",
        "Por whatsapp no contesto",
        "No atiendo por WhatsApp, solo chat de Wallapop",
        "acepto bizum",
        "Solo bizum en mano",
        "iPhone 15 Pro Max 256GB bateria 88% ciclo 340",
        "Se vende con caja y factura de Apple 2025",
        "",
    ],
)
def test_mencao_comum_a_apps_passa(texto):
    assert contato_externo(texto) is None


@pytest.mark.parametrize(
    "texto",
    [
        (
            "iPhone perfette condizioni memoria 256GB garanzia 1 anno, "
            "scstola e caricabatterie incluso senza graffi mai riparato nulla. "
            "Possibile ritiro in sede o spedizione tutta Italia"
        ),
        (
            "iPhone 16 pro max bianco 256gb stato batteria 100% garanzia apple "
            "come nuovo senza un graffio, disponibili altri colori al negozio "
            "possibile anche spedire Prezzo 500€"
        ),
        (
            "iPhone 17 Pro 512GB arancione cosmico garanzia apple fino a fine settembre, "
            "completo di scatola e caricabatterie condizioni perfette 100% batteria"
        ),
    ],
)
def test_template_em_italiano_e_detectado(texto):
    assert idioma_estrangeiro(texto) == "it"


@pytest.mark.parametrize(
    "texto",
    [
        "iPhone 15 Pro Max 256GB titanio natural en perfecto estado con caja y cargador",
        "Bateria al 92%, sin arañazos, garantia hasta diciembre",
        "Pantalla OLED como nuevo, entrega en mano o envio",
        "",
    ],
)
def test_anuncio_em_espanhol_passa(texto):
    assert idioma_estrangeiro(texto) is None


def test_portao_cala_contato_externo_em_eletronicos():
    cenario = _cenario(descricao="Impecable 512GB, whatsapp 684 207 972")
    assert explica_alvo(*cenario) == (False, MOTIVO_CONTATO_EXTERNO)


def test_portao_cala_template_italiano_em_eletronicos():
    desc = "Condizioni perfette garanzia apple scatola e caricabatterie spedizione tutta Italia"
    cenario = _cenario(descricao=desc)
    assert explica_alvo(*cenario) == (False, MOTIVO_IDIOMA_ESTRANGEIRO)


def test_portao_permite_telefone_em_veiculos():
    cenario = _cenario(
        perfil="veiculo",
        preco=5000,
        teto=6000,
        descricao="BMW Serie 1 2014, contactar por whatsapp 612 345 678",
    )
    assert explica_alvo(*cenario)[0] is True
