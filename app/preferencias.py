"""As regras do DONO sobre um anuncio, ligadas por busca (`Search.regras`).

O perfil de produto sabe o que o anuncio diz; aqui mora o que o dono acha
disso: o que descarta, quanto cada fato vale, quao rodado e demais e quao longe
e demais. `Analysis.score` continua sendo so preco contra mediana; a nota da
busca e ela mais o ajuste daqui.

Quem decide ONDE as regras valem e a busca, e nao um `if` de marca ou ano: a
URL dela ja filtra o carro. Outro gosto (moto, outra cidade) e outro conjunto
em `CONJUNTOS`.

Calculado na hora, do texto e dos atributos guardados: mudar um peso vale no
alerta seguinte, sem IA e sem repontuar o acervo.

Modulo PURO (so importa `app.veiculo_fatos`, que tambem e): o portao depende
dele.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import asin, cos, radians, sin, sqrt

from app import veiculo_fatos as f


@dataclass(frozen=True)
class Regras:
    nome: str
    # fato -> motivo escrito no descarte
    vetos: dict[str, str]
    # fato -> (rotulo, pontos). Positivos somam ate `teto_bonus`.
    pontos: dict[str, tuple[str, int]]
    teto_bonus: int
    # (acima de quantos km, pontos), da faixa mais alta para a mais baixa
    km_rodados: tuple[tuple[int, int], ...]
    cidade: str
    centro: tuple[float, float]
    # (ate quantos km do centro, pontos), da mais perto para a mais longe
    distancia: tuple[tuple[int, int], ...]
    alem: int


CONJUNTOS: dict[str, Regras] = {
    "carro_proprio": Regras(
        nome="Carro para uso próprio (Cáceres)",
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
        cidade="Cáceres",
        centro=(39.476, -6.372),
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
        """Nota da busca. Sem nota de preco nao ha nota; sucata continua 0."""
        if score is None or score == 0:
            return score
        return max(0, min(100, score + self.ajuste))


def distancia_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Linha reta entre dois pontos (formula de haversine)."""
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


def avaliar(search, listing, analysis) -> Avaliacao | None:
    """As regras da busca sobre este anuncio, ou None se a busca nao tem."""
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
    if lat is not None and lon is not None:
        distancia = round(distancia_km(regras.centro, (lat, lon)))
        pontos = next((p for ate, p in regras.distancia if distancia <= ate), regras.alem)
        if pontos:
            itens.append((f"{distancia} km de {regras.cidade}", pontos))
            ajuste += pontos

    return Avaliacao(
        vetos=tuple(m for fato, m in regras.vetos.items() if fato in achados),
        itens=tuple(itens),
        ajuste=ajuste,
        distancia_km=distancia,
        km_rodados=None if rodados is None else int(rodados),
    )
