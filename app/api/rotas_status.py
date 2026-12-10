"""Tela de Status e o /health."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime

from fastapi import APIRouter, Request
from sqlalchemy import case, func, select

from app import espaco, limites
from app.ai.extract import SEM_MOTIVO_DECLARADO
from app.api.comum import _cotas_das_cadeias, _sf, templates
from app.api.dados_saude import _batida_mais_velha, _fila_status, _por_busca
from app.config_dinamica import config_efetiva
from app.db import utcnow
from app.models import Analysis, Notification, Search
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
    worker_alive = bool(worker is not None and worker.is_alive()
                        and (laco_ia is None or laco_ia.is_alive()))
    worker_stale = bool(worker is not None and watchdog_stale(batida, now))
    return {"ok": worker_alive and not worker_stale,
            "worker_alive": worker_alive,
            "seconds_since_last_loop": stale,
            "laco_mais_atrasado": nome}


# ------------------------------------------------------------------- /status
#
# Agrega o que ja existe (T1.19): nenhuma fonte nova, so leitura e exibicao do
# que as tarefas anteriores ja produzem. Ver notas da tarefa 1.19.


def _extraido(bruto: str | None) -> dict:
    """O `extracted` de uma Analysis como dict. Coluna torta ou vazia vira {}."""
    try:
        dados = json.loads(bruto or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _incrementais_vazias(request: Request) -> dict[int, int]:
    """O contador de morte silenciosa (varreduras incrementais seguidas sem
    nenhum item, por busca). Vive SO em memoria no worker, de proposito (ver
    app/worker.py): sem worker rodando (testes, processo recem-subido) o
    painel mostra zero, nunca erro.
    """
    worker = request.app.state.worker
    return dict(getattr(worker, "_incrementais_vazias", {}) or {})


def _no_payload(campo: str):
    """Um campo do `Analysis.extracted` lido DENTRO do SQLite, para contar sem
    trazer dezenas de milhares de JSONs para a memoria. `json_valid` primeiro:
    `json_extract` levanta erro em payload quebrado."""
    return case((func.json_valid(Analysis.extracted) == 1,
                 func.json_extract(Analysis.extracted, f"$.{campo}")))


def _recusas(session, limite: int = 10) -> dict:
    """Recusas da IA por motivo (T1.12): `refused_reason` mora no payload
    guardado (`Analysis.extracted`), nunca numa coluna propria."""
    motivo = _no_payload("refused_reason")
    contagem: Counter = Counter()
    for valor, quantos in session.execute(
            select(motivo, func.count())
            .where(Analysis.is_product.is_(False))
            .group_by(motivo)):
        contagem[valor or SEM_MOTIVO_DECLARADO] += quantos
    return {"top": contagem.most_common(limite), "total": sum(contagem.values())}


def _fora_do_catalogo_e_sem_chave(session, limite: int = 10) -> tuple[dict, list[dict]]:
    """Duas leituras da MESMA populacao (T1.11): anuncios reconhecidos como
    produto mas sem chave nenhuma (`variant_key` e `fallback_key` nulos), onde
    `unknown_spec` mora. "geracao nao declarada" do Ray-Ban aparece aqui.
    """
    desconhecido = _no_payload("unknown")
    linhas = session.execute(
        select(Analysis.profile_key, desconhecido, func.count())
        .where(Analysis.is_product.is_(True),
              Analysis.variant_key.is_(None),
              Analysis.fallback_key.is_(None))
        .group_by(Analysis.profile_key, desconhecido)
    ).all()
    contagem_unknown: Counter = Counter()
    contagem_perfil: Counter = Counter()
    for profile_key, unknown, quantos in linhas:
        contagem_perfil[profile_key or "generico"] += quantos
        if unknown:
            contagem_unknown[str(unknown)] += quantos
    fora_catalogo = {"top": contagem_unknown.most_common(limite),
                     "total": sum(contagem_unknown.values())}
    sem_chave = [{"perfil": perfil, "quantos": quantos}
                for perfil, quantos in contagem_perfil.most_common()]
    return fora_catalogo, sem_chave


@router.get("/status")
def status_page(request: Request, msg: str = ""):
    agora = utcnow()
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        buscas = _por_busca(s, agora, _incrementais_vazias(request))
        fila = _fila_status(s)
        freio = limites.estado_freio(s)
        banco = espaco.retrato(s, cfg)
        recusas = _recusas(s)
        fora_catalogo, sem_chave = _fora_do_catalogo_e_sem_chave(s)
        quotas, erro_cadeia = _cotas_das_cadeias(s, cfg)
        perfis = _perfis_com_saude(s)
    worker = request.app.state.worker
    heartbeat_idade_s = None
    _laco, batida = _batida_mais_velha(request.app)
    if batida is not None:
        heartbeat_idade_s = int((agora - batida).total_seconds())
    return templates.TemplateResponse(
        request=request, name="status.html",
        context={"msg": msg, "buscas": buscas, "fila": fila, "freio": freio,
                 "banco": banco, "recusas": recusas,
                 "fora_catalogo": fora_catalogo, "sem_chave": sem_chave,
                 "quotas": quotas,
                 "erro_cadeia": erro_cadeia, "perfis": perfis,
                 "heartbeat_idade_s": heartbeat_idade_s,
                 "worker_vivo": bool(worker is not None and worker.is_alive())})


# ------------------------------------------------------- saude dos perfis
#
# A aba Perfis saiu em 24/11/2026: criar, mudar ou remover um perfil agora e
# trabalho de codigo, com teste (um arquivo em app/products/, como iphone.py).
# No banco de producao a sobreposicao nunca foi usada. O que a aba tinha de
# util, a saude de cada perfil, mora agora na aba Status.


def _perfis_com_saude(s) -> list[dict]:
    """Uma linha por perfil efetivo, na ordem do `<select>` de busca.

    Perfil sem busca e sem anuncio nenhum (ex.: iPad hoje) aparece igual,
    zerado: some da lista so quando sai do codigo.
    """
    saude = saude_dos_perfis(s)
    buscas_ativas = dict(s.execute(
        select(Search.profile_key, func.count(Search.id))
        .where(Search.active.is_(True), Search.archived.is_(False))
        .group_by(Search.profile_key)
    ).all())
    linhas = []
    for perfil in all_profiles():
        item = saude.get(perfil.key, {})
        linhas.append({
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
        })
    return linhas
