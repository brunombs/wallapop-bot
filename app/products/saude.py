"""Per-profile health shown on the Status page."""

from __future__ import annotations

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.ai.score import SCORE_VERSION
from app.models import Analysis, ListingSearch, Search
from app.products.base import VEREDITO_SEM_PALAVRA

# Analyses without any variant key before a profile counts as silent. One batch
# has 8 to 20 listings, so this avoids false alarms.
LIMIAR_PERFIL_MUDO = 20


def _mudo(item: dict) -> bool:
    """A misconfigured profile raises no error: it just never builds a key."""
    return item["analisados"] >= LIMIAR_PERFIL_MUDO and item["com_chave"] == 0


def saude(db: Session) -> dict[str, dict]:
    """Per-profile counters. `coletados` counts a listing under every search that covered it."""
    coletados = dict(
        db.execute(
            select(Search.profile_key, func.count(func.distinct(ListingSearch.listing_id)))
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .group_by(Search.profile_key)
        ).all()
    )

    def _contagem(condicao):
        return func.count(func.distinct(case((condicao, Analysis.listing_id), else_=None)))

    linhas = db.execute(
        select(
            Analysis.profile_key,
            _contagem(Analysis.status == "done"),
            _contagem(or_(Analysis.variant_key.is_not(None), Analysis.fallback_key.is_not(None))),
            _contagem(Analysis.ref_price.is_not(None)),
            _contagem(
                and_(Analysis.score_version.is_not(None), Analysis.score_version != SCORE_VERSION)
            ),
            _contagem(Analysis.verdict == VEREDITO_SEM_PALAVRA),
        ).group_by(Analysis.profile_key)
    ).all()

    saida: dict[str, dict] = {}
    for chave, quantos in coletados.items():
        saida[chave] = {
            "coletados": quantos,
            "analisados": 0,
            "com_chave": 0,
            "com_referencia": 0,
            "repontuando": 0,
            "sem_palavra": 0,
        }
    for chave, analisados, com_chave, com_referencia, repontuando, sem_palavra in linhas:
        item = saida.setdefault(
            chave,
            {
                "coletados": 0,
                "analisados": 0,
                "com_chave": 0,
                "com_referencia": 0,
                "repontuando": 0,
                "sem_palavra": 0,
            },
        )
        # dropped by the title check, no detail or AI call
        item["sem_palavra"] = sem_palavra
        item["analisados"] = analisados
        item["com_chave"] = com_chave
        item["com_referencia"] = com_referencia
        item["repontuando"] = repontuando
    for item in saida.values():
        item["mudo"] = _mudo(item)
    return saida
