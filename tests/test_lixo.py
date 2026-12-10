"""Regras que entraram no lugar do juiz (`app/lixo.py`).

Os textos sao trechos de anuncios reais que o juiz leu (producao, 08-11/2026).
O lado que importa mais e o segundo: calar anuncio bom e o erro caro.
"""

import pytest

from app.ai.portao import MOTIVO_LIXO, explica_alvo
from app.lixo import motivo_de_lixo
from tests.test_tela import _cenario


@pytest.mark.parametrize(
    "texto",
    [
        "iPhone 16 Pro Max 256GB. Para reparar o piezas no llega a arrancar esta roto",
        "El problema es el software. Se vende para piezas o reparaciones",
        "Apple Watch Ultra 1a gen. PARA PIEZAS + 10 correas",
        "iPhone 12 Pro 128GB roto o para piezas",
        "iPhone 13 mini 128GB Negro para repuestos",
        "La consola enciende perfectamente pero la vendo para reparar",
        "Se vende solo como piezas",
        "Consola con diseño estilizado. Envio imagem impressa",
        "Es una foto imprimida",
        "Incluye mando y caja. Todo en un papel",
        "Vendo caja vacía de iPhone 15 Pro Max",
        "Compro iPhone 15 en buen estado",
        "Caja original.\nBusco Play 5",
        "Hola. Se busca PS5 a buen precio",
    ],
)
def test_lixo_e_reconhecido(texto):
    assert motivo_de_lixo(texto, "") is not None
    assert motivo_de_lixo("iPhone 15", texto) is not None


@pytest.mark.parametrize(
    "texto",
    [
        "Ideal para reparar la tapa trasera de forma economica",
        "Se vende tal cual, ideal para reparar o como segundo movil",
        "Libre de golpes o piezas cambiadas",
        "Nada de recalentamientos o piezas cambiadas, todo original",
        "Incluye mando DualSense (para reparar)",
        "Bateria para reparar, pequeñas marcas de uso",
        "La camara no funciona",
        "Piezas originales, nunca abierto",
        "No es para piezas, funciona perfecto",
        "Nunca se vende para reparar, esta impecable",
        "Funciona perfectamente. Busco cambio por una PS5 Pro",
        "Se vende porque ya compro otro movil",
        "Lo compré en MediaMarkt hace un año",
        "Imagen impecable, caja original",
        "",
    ],
)
def test_anuncio_bom_passa(texto):
    assert motivo_de_lixo("iPhone 15 Pro Max", texto) is None


def test_campo_ausente_nao_quebra():
    assert motivo_de_lixo(None, None) is None


@pytest.mark.parametrize("perfil", ["iphone", "generico", "veiculo", "rayban"])
def test_portao_cala_o_lixo_em_qualquer_perfil_mesmo_abaixo_do_teto(perfil):
    cenario = _cenario(perfil=perfil, descricao="Se vende para piezas")
    assert explica_alvo(*cenario) == (False, MOTIVO_LIXO)


def test_portao_deixa_passar_o_anuncio_normal():
    assert explica_alvo(*_cenario(descricao="Funciona perfecto"))[0] is True


@pytest.mark.parametrize(
    "titulo",
    [
        "iPhone 15 Pro Max para reparar",
        "iPhone 15 Pro 128 GB Negro (Averiado)",
        "iPhone 17 256GB Blanco (Dañado)",
        "iPhone 13 128GB NO ENCIENDE",
        "Iphone 13 Pro Max 128GB - No Funciona",
        # Plural de um par de oculos, avisado em 30/11/2026.
        "Gafas Ray-Ban Meta Gen2 Wayfarer no funcionan.",
        "Ray-Ban Meta Wayfarer NO CARGAN",
        # O estrago e do aparelho, e a caixa so vem junto (A10, 09/12/2026).
        "iPhone 13 dañado, con caja",
        "iPhone 13 con caja, dañado",
    ],
)
def test_titulo_estragado_e_lixo(titulo):
    assert motivo_de_lixo(titulo, "") is not None


@pytest.mark.parametrize(
    "titulo,descricao",
    [
        ("iPhone 15 Pro Max 256GB", "ideal para reparar la tapa si quieres"),
        ("iPhone 15 Pro Max nada dañado", ""),
        # Dano na caixa/funda e do acessorio, nao do aparelho (A10).
        ("iPhone 15 (caja dañada)", ""),
        ("iPhone 14 Pro Max 256 caja algo dañada", ""),
        ("Apple Watch Ultra 2 - funda dañada de regalo", ""),
        ("iPhone 15 Pro Max, no dañado, como nuevo", ""),
    ],
)
def test_titulo_sem_estrago_passa(titulo, descricao):
    assert motivo_de_lixo(titulo, descricao) is None


@pytest.mark.parametrize(
    "titulo",
    [
        "iPhone 15 Pro Max replica",
        "iPhone 17 Pro Max 1TB Azul 1.1 Replica",
        "Clon iPhone 18 Pro Max 256GB",
        "Móvil Android imitación iPhone 17 Pro",
        "iPhone 17 pro max naranja copia funciona todo",
    ],
)
def test_replica_no_titulo_e_lixo(titulo):
    assert motivo_de_lixo(titulo, "") == "replica ou imitacao"


@pytest.mark.parametrize(
    "titulo,descricao",
    [
        ("iPhone 15 Pro Max 256GB", "se entregará al comprador copia de la factura"),
        ("iPhone 15 Pro Max original, no es copia", ""),
        ("iPhone 16 Pro Max", "réplica de la funda apple de regalo"),
    ],
)
def test_replica_fora_do_titulo_ou_negada_passa(titulo, descricao):
    assert motivo_de_lixo(titulo, descricao) is None


# 10/12/2026: "cambio o vendo ... busco ps5" e venda que aceita troca
@pytest.mark.parametrize(
    "descricao,lixo",
    [
        ("Cambio o vendo iPhone 13 mini. Busco ps5 y doy dinero", False),
        ("iPhone 13 mini en buen estado. Busco ps5 para jugar", True),
    ],
)
def test_busco_de_quem_aceita_troca(descricao, lixo):
    assert bool(motivo_de_lixo("iPhone 13 mini", descricao)) is lixo
