"""Vehicle profile. What scores or discards is set per search (`app/preferencias.py`)."""

from __future__ import annotations

import re

from app.i18n import N_
from app.products import generico as g
from app.products.base import ProductProfile, register
from app.products.canon import Vocabulario
from app.products.motor import Motor

_SINONIMOS: dict[str, str] = {}
_REGRAS: tuple[tuple[re.Pattern[str], object], ...] = (
    # "serie1" / "series 1" -> "serie_1" for any numeric series
    (re.compile(r"(?<![a-z0-9])series?_?(\d+)(?![a-z0-9])"), r"serie_\1"),
    # "116 d", "200 cdi", "128 ti" -> "116d", "200cdi", "128ti"
    (
        re.compile(r"(?<![a-z0-9])(\d{3})_(d|i|e|ti|tdi|tsi|tfsi|cdi|hdi|dci)(?![a-z0-9])"),
        r"\1\2",
    ),
)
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
        {**g.SINONIMOS_BASE, **_SINONIMOS},
        g.REGRAS_BASE + _REGRAS,
        frozenset({*g.RUIDO_BASE, *_RUIDO}),
    ),
    acompanha=frozenset({*g.ACOMPANHA_BASE, *_ACOMPANHA}),
)

# Narrower than the generic one: a broken AC does not condemn a car.
_GRAVE_RX = re.compile(
    r"motor\s*(averiad|rot|gripad|fundid|bloquead|reventad|clavad|muert)|no\s*arranca|gripad[oa]"
    r"|para\s*piezas|solo\s*piezas|despiece|siniestro\s*total"
    r"|solo\s*cambio|permuto\s*solo"
)

# "garantia" and "factura" show up in most dealer listings, so as a generic
# bonus they are noise; search rules already score the invoice.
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
- `modelo`: a familia comercial sem motorizacao, ano, carroceria ou acabamento (ex: "golf", "serie 1", "ibiza", "mt 07"). Ignore codigos internos de chassi.
- `variante`: SOMENTE motorizacao e ano que o vendedor declarar, nesta ordem. Exemplos: "1.6 tdi 2018", "118i 2018", "1.4 tsi 2017". Se declarar so um dos dois, inclua somente esse. Se nao declarar nenhum, OMITA o campo.
- NAO invente motorizacao nem ano. Titulo e descricao mandam; campos estruturados do Wallapop sao fracos e podem estar errados.
- Cor, quilometragem, cambio, combustivel, numero de portas, carroceria, equipamento e acabamento NAO entram em `variante`, para nao fragmentar os comparaveis.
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
    display_name=N_("Veículo"),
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
    # A complete car does not cost less; cheaper listings are parts or instalments.
    ref_price_floor_eur=2000,
    limite_descricao=2500,
)

register(PROFILE)
