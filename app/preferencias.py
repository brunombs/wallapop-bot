"""Per-search rules over a listing (`Search.regras`): vetoes and points.

The product profile says what a listing claims; these rules say what it is
worth. Computed on the fly from stored text and attributes, so changing a
weight needs no LLM call or rescoring. Pure module.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import asin, cos, radians, sin, sqrt

from app import veiculo_fatos as f
from app.centro import Centro
from app.i18n import N_


@dataclass(frozen=True)
class Regras:
    nome: str
    # fact -> reason shown when rejected
    vetos: dict[str, str]
    # fact -> (label, points); positive points are capped at `teto_bonus`
    pontos: dict[str, tuple[str, int]]
    teto_bonus: int
    # (mileage above, points), highest first
    km_rodados: tuple[tuple[int, int], ...]
    # (distance from center up to km, points), nearest first
    distancia: tuple[tuple[int, int], ...]
    alem: int


CONJUNTOS: dict[str, Regras] = {
    "carro_proprio": Regras(
        nome=N_("Carro para uso próprio"),
        vetos={
            f.IMPORTADO: "carro importado",
            f.VOLANTE_DIREITA: "volante à direita",
            f.SEM_MATRICULA: "sem matrícula espanhola",
            f.MOTOR_QUEBRADO: "motor não funciona",
            f.PARA_CONSERTO: "vendido para mecânico ou conserto",
            f.TRES_PORTAS: "3 portas",
        },
        pontos={
            f.EMBREAGEM: ("embreagem trocada", 8),
            f.CORRENTE: ("corrente trocada", 8),
            f.FACTURA: ("factura", 5),
            f.ITV_RECENTE: ("ITV recém-passada", 6),
            f.ITV_EM_VIGOR: ("ITV em vigor", 4),
            f.PNEUS: ("pneus novos", 4),
            f.ITV_PENDENTE: ("ITV por fazer", -8),
        },
        teto_bonus=20,
        km_rodados=((250_000, -10), (200_000, -5)),
        distancia=((60, 15), (200, 10), (350, 5), (450, 0), (600, -5)),
        alem=-12,
    ),
}


@dataclass(frozen=True)
class Avaliacao:
    vetos: tuple[str, ...]
    itens: tuple[tuple[str, int], ...]
    ajuste: int
    distancia_km: int | None
    km_rodados: int | None

    def nota(self, score: int | None) -> int | None:
        """Search score. No price score gives none; a 0 stays 0."""
        if score is None or score == 0:
            return score
        return max(0, min(100, score + self.ajuste))


def distancia_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance (haversine)."""
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def _json(texto: str | None) -> dict:
    try:
        dados = json.loads(texto or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _numero(valor) -> float | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return valor


def avaliar(search, listing, analysis, centro: Centro | None = None) -> Avaliacao | None:
    """Apply the search rules to a listing; None if the search has none.

    Without `centro` (see `app.centro`) distance neither shows nor counts.
    """
    regras = CONJUNTOS.get(getattr(search, "regras", None) or "")
    if regras is None:
        return None
    attrs = _json(getattr(listing, "attrs", None))
    achados = f.fatos(
        listing.title,
        getattr(listing, "description", None),
        _json(getattr(analysis, "extracted", None)),
        attrs.get("portas"),
    )

    itens = [regras.pontos[fato] for fato in regras.pontos if fato in achados]
    bonus = min(regras.teto_bonus, sum(p for _, p in itens if p > 0))
    ajuste = bonus + sum(p for _, p in itens if p < 0)

    rodados = _numero(attrs.get("km"))
    if rodados is not None:
        for limite, pontos in regras.km_rodados:
            if rodados > limite:
                itens.append((f"mais de {limite // 1000} mil km", pontos))
                ajuste += pontos
                break

    distancia = None
    lat, lon = _numero(attrs.get("lat")), _numero(attrs.get("lon"))
    if centro is not None and lat is not None and lon is not None:
        distancia = round(distancia_km(centro.ponto, (lat, lon)))
        pontos = next((p for ate, p in regras.distancia if distancia <= ate), regras.alem)
        if pontos:
            lugar = f"de {centro.nome}" if centro.nome else "do centro"
            itens.append((f"{distancia} km {lugar}", pontos))
            ajuste += pontos

    return Avaliacao(
        vetos=tuple(m for fato, m in regras.vetos.items() if fato in achados),
        itens=tuple(itens),
        ajuste=ajuste,
        distancia_km=distancia,
        km_rodados=None if rodados is None else int(rodados),
    )
