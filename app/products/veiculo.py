"""Perfil de produto: veiculo (carro ou moto completos).

Nasceu como linha de `custom_profiles` (03/09/2026) e virou codigo quando
passou a precisar de comportamento proprio: campos de fatos para a IA, descricao
mais longa no prompt e regua de defeito propria. A chave, o prefixo e o
vocabulario sao os mesmos, entao o acervo e a mediana continuam.

O perfil so diz o que o anuncio AFIRMA. O que vale ponto ou descarta e gosto do
dono e mora em `app/preferencias.py`, ligado por busca.
"""

from __future__ import annotations

import re

from app.products import generico as g
from app.products.base import ProductProfile, register
from app.products.canon import Vocabulario
from app.products.motor import Motor

_SINONIMOS = {
    "serie1": "serie_1",
    "series_1": "serie_1",
    "serie_uno": "serie_1",
    "f20": "serie_1",
    "f21": "serie_1",
    "serie_1_serie_1": "serie_1",
    "114_d": "114d",
    "114d_114d": "114d",
    "114_i": "114i",
    "114i_114i": "114i",
    "116_d": "116d",
    "116d_116d": "116d",
    "116_i": "116i",
    "116i_116i": "116i",
    "118_d": "118d",
    "118d_118d": "118d",
    "118_i": "118i",
    "118i_118i": "118i",
    "120_d": "120d",
    "120d_120d": "120d",
    "120_i": "120i",
    "120i_120i": "120i",
    "125_d": "125d",
    "125d_125d": "125d",
    "125_i": "125i",
    "125i_125i": "125i",
    "128_ti": "128ti",
    "128ti_128ti": "128ti",
    "140_i": "140i",
    "140i_140i": "140i",
}
_RUIDO = frozenset(
    {
        "gris",
        "blanco",
        "blanca",
        "negro",
        "negra",
        "azul",
        "rojo",
        "roja",
        "plateado",
        "plateada",
        "naranja",
        "gasolina",
        "diesel",
        "manual",
        "automatico",
        "automatica",
        "aut",
        "cv",
        "puerta",
        "puertas",
        "pack",
        "sport",
        "line",
        "lci",
        "shadow",
    }
)
_ACOMPANHA = frozenset(
    {
        "llave",
        "llaves",
        "libro",
        "mantenimiento",
        "historial",
        "rueda",
        "ruedas",
        "neumatico",
        "neumaticos",
        "dos",
    }
)

_MOTOR = Motor(
    prefixo="veiculo_",
    vocabulario=Vocabulario(
        {**g._SINONIMOS, **_SINONIMOS}, g._REGRAS, frozenset({*g._RUIDO, *_RUIDO})
    ),
    acompanha=frozenset({*g._ACOMPANHA, *_ACOMPANHA}),
)

# Mais estreita que a do generico: "no funciona el aire" nao condena um carro.
_GRAVE_RX = re.compile(
    r"motor\s*(averiad|rot|gripad|fundid|bloquead|reventad|clavad|muert)|no\s*arranca|gripad[oa]"
    r"|para\s*piezas|solo\s*piezas|despiece|siniestro\s*total"
    r"|solo\s*cambio|permuto\s*solo"
)

# "garantia" e "factura" aparecem na maioria dos anuncios de loja: como bonus
# generico sao ruido, e a factura ja pontua pelas regras da busca.
_SEM_PESO = "precintado_o_garantia"


def _text_flags(texto: str) -> list[str]:
    return [f for f in g.PROFILE.text_flags(texto) if f != _SEM_PESO]


def _score_penalty(ext: dict) -> float:
    flags = [f for f in ext.get("flags") or [] if f != _SEM_PESO]
    return g.PROFILE.score_penalty({**ext, "flags": flags})


_PROMPT_RULES = """\
- Este perfil aceita veiculos completos. O alvo e um carro ou uma moto completos, nao uma peca, acessorio, servico nem anuncio de desmonte.
- `is_target`: false quando o anuncio vender somente pieza, recambio, despiece, rejilla, retrovisor, llanta, parrilla, faro, paragolpes, aleron, difusor, espejo, volante, asiento, escape, emblema ou qualquer outra peca/acessorio, mesmo que o titulo tambem diga o modelo e um ano.
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `marca`: o fabricante do veiculo, uma palavra quando possivel.
- `modelo`: a familia comercial sem motorizacao, ano, carroceria ou acabamento. Para BMW Serie 1, use "serie 1". F20 e F21 tambem significam "serie 1".
- `variante`: SOMENTE motorizacao e ano que o vendedor declarar, nesta ordem. Exemplos: "118i 2018", "116d 2017", "140i 2019". Se declarar so um dos dois, inclua somente esse. Se nao declarar nenhum, OMITA o campo.
- NAO invente motorizacao nem ano. Titulo e descricao mandam; campos estruturados do Wallapop sao fracos e podem estar errados.
- Cor, quilometragem, cambio, combustivel, numero de portas, carroceria, Pack M, Sport, LCI, equipamento e acabamento NAO entram em `variante`. Quilometragem e acabamento explicam dispersao residual de cerca de 11%, mas coloca-los na chave fragmentaria os comparaveis.
- O que acompanha a venda (llaves, libro de mantenimiento, historial, factura, ruedas extra) NAO entra em `variante` nem em outro campo.
- FATOS (carro ou moto). Em cada campo `trecho_*`, copie do titulo ou da descricao o pedaco EXATO, curto, que afirma o fato. OMITA o campo se o anuncio nao afirmar: silencio nao e "nao".
  `trecho_importado`: veiculo importado de outro pais. "nacional" e "no importado" NAO.
  `trecho_volante_direita`: volante a direita ou carro ingles. Vendedor que fala ingles NAO.
  `trecho_sem_matricula`: sem matricula espanhola, pendiente de matricular, matricula extranjera.
  `trecho_motor_quebrado`: motor avariado, bloqueado, gripado ou veiculo que nao arranca HOJE. Motor ja trocado NAO.
  `trecho_para_conserto`: vendido para mecanico ou para quem queira consertar. "revisado por mi mecanico" NAO.
  `trecho_embreagem_trocada`: embrague novo ou cambiado. "en buen estado" NAO.
  `trecho_corrente_trocada`: cadena de distribucion cambiada. "motor de cadena" NAO.
  `trecho_factura`: o vendedor tem factura.
  `trecho_pneus_novos`: neumaticos novos ou recien cambiados. "al 80%" NAO.
  `itv`: "recente" (recien pasada), "em_vigor" ou "pendente" (por pasar, caducada), com o pedaco em `trecho_itv`.
- `impacto_funcional`: "nenhum" quando nao ha defeito declarado; "estetico" para marca de uso sem efeito na conducao; "limita_uso" quando o carro roda com alguma funcao comprometida; "nao_funciona" quando nao anda, nao arranca ou e vendido para despiece. Liste os defeitos com as palavras do vendedor."""

_TRECHO = {"type": "string"}
_EXTRA_FIELDS = {
    **g.PROFILE.extra_fields,
    **{
        campo: _TRECHO
        for campo in (
            "trecho_importado",
            "trecho_volante_direita",
            "trecho_sem_matricula",
            "trecho_motor_quebrado",
            "trecho_para_conserto",
            "trecho_embreagem_trocada",
            "trecho_corrente_trocada",
            "trecho_factura",
            "trecho_pneus_novos",
            "trecho_itv",
        )
    },
    "itv": {"type": "string", "enum": ["recente", "em_vigor", "pendente"]},
}

PROFILE = ProductProfile(
    key="veiculo",
    display_name="Veículo",
    display_name_plural="Veículos",
    noun="veiculo",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_MOTOR.build_keys,
    label=_MOTOR.label,
    corroborate=_MOTOR.corroborate,
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    afirma_chaves_conhecidas=True,
    spec_props=g.PROFILE.spec_props,
    # Carro completo nao existe abaixo disso: o que aparece e peca ou parcela.
    ref_price_floor_eur=2000,
    limite_descricao=2500,
    example_url=(
        "https://es.wallapop.com/search?category_id=100&brand=BMW"
        "&model=Serie+1&min_year=2012&max_year=2015"
    ),
)

register(PROFILE)
