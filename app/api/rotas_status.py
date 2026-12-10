"""/health, the old /status redirect, and the reads used by the System page."""

from __future__ import annotations

import json
from collections import Counter

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import case, func, select

from app.ai.extract import SEM_MOTIVO_DECLARADO
from app.api.dados_saude import _batida_mais_velha
from app.db import utcnow
from app.models import Analysis, Search
from app.products import all_profiles
from app.products.saude import saude as saude_dos_perfis
from app.worker import watchdog_stale

router = APIRouter()


@router.get("/health")
def health(request: Request):
    worker = request.app.state.worker
    laco_ia = getattr(request.app.state, "laco_ia", None)
    now = utcnow()
    nome, batida = _batida_mais_velha(request.app)
    stale = int((now - batida).total_seconds()) if batida is not None else None
    worker_alive = bool(
        worker is not None and worker.is_alive() and (laco_ia is None or laco_ia.is_alive())
    )
    worker_stale = bool(worker is not None and watchdog_stale(batida, now))
    return {
        "ok": worker_alive and not worker_stale,
        "worker_alive": worker_alive,
        "seconds_since_last_loop": stale,
        "laco_mais_atrasado": nome,
    }


# Status reads, shared by /system and the Telegram summary.


def _extraido(bruto: str | None) -> dict:
    """An Analysis `extracted` column as a dict; invalid or empty becomes {}."""
    try:
        dados = json.loads(bruto or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _incrementais_vazias(request: Request) -> dict[int, int]:
    """Consecutive empty incremental sweeps per search.

    The counter lives in worker memory only, so without a worker it is zero.
    """
    worker = request.app.state.worker
    return dict(getattr(worker, "_incrementais_vazias", {}) or {})


def _no_payload(campo: str):
    """A field of `Analysis.extracted` read inside SQLite, to count without loading JSON.

    `json_valid` guards it because `json_extract` raises on invalid payloads.
    """
    return case(
        (
            func.json_valid(Analysis.extracted) == 1,
            func.json_extract(Analysis.extracted, f"$.{campo}"),
        )
    )


def _recusas(session, limite: int = 10) -> dict:
    """AI refusals by reason, read from the stored payload."""
    motivo = _no_payload("refused_reason")
    contagem: Counter = Counter()
    for valor, quantos in session.execute(
        select(motivo, func.count()).where(Analysis.is_product.is_(False)).group_by(motivo)
    ):
        contagem[valor or SEM_MOTIVO_DECLARADO] += quantos
    return {"top": contagem.most_common(limite), "total": sum(contagem.values())}


def _fora_do_catalogo_e_sem_chave(session, limite: int = 10) -> tuple[dict, list[dict]]:
    """Two views of products with neither `variant_key` nor `fallback_key`.

    Returns the top `unknown` values and the count per profile.
    """
    desconhecido = _no_payload("unknown")
    linhas = session.execute(
        select(Analysis.profile_key, desconhecido, func.count())
        .where(
            Analysis.is_product.is_(True),
            Analysis.variant_key.is_(None),
            Analysis.fallback_key.is_(None),
        )
        .group_by(Analysis.profile_key, desconhecido)
    ).all()
    contagem_unknown: Counter = Counter()
    contagem_perfil: Counter = Counter()
    for profile_key, unknown, quantos in linhas:
        contagem_perfil[profile_key or "generico"] += quantos
        if unknown:
            contagem_unknown[str(unknown)] += quantos
    fora_catalogo = {
        "top": contagem_unknown.most_common(limite),
        "total": sum(contagem_unknown.values()),
    }
    sem_chave = [
        {"perfil": perfil, "quantos": quantos} for perfil, quantos in contagem_perfil.most_common()
    ]
    return fora_catalogo, sem_chave


@router.get("/status")
def status_page(request: Request):
    """Status now lives on the System page."""
    return RedirectResponse("/system", status_code=303)


def _perfis_com_saude(s) -> list[dict]:
    """One row per profile, in the search form order, including unused ones."""
    saude = saude_dos_perfis(s)
    buscas_ativas = dict(
        s.execute(
            select(Search.profile_key, func.count(Search.id))
            .where(Search.active.is_(True), Search.archived.is_(False))
            .group_by(Search.profile_key)
        ).all()
    )
    linhas = []
    for perfil in all_profiles():
        item = saude.get(perfil.key, {})
        linhas.append(
            {
                "key": perfil.key,
                "nome": perfil.display_name,
                "buscas": buscas_ativas.get(perfil.key, 0),
                "coletados": item.get("coletados", 0),
                "analisados": item.get("analisados", 0),
                "com_chave": item.get("com_chave", 0),
                "com_referencia": item.get("com_referencia", 0),
                "sem_palavra": item.get("sem_palavra", 0),
                "repontuando": item.get("repontuando", 0),
                "mudo": item.get("mudo", False),
            }
        )
    return linhas
