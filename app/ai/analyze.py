"""Analise de anuncios com IA: uma chamada barata, confirmacao premium nos candidatos."""
from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select

from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.ai.stats import Stats, comparables
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, Notification, Search

MAX_ATTEMPTS = 4

SYSTEM_PROMPT = """Voce avalia anuncios do Wallapop (Espanha) de eletronicos usados \
para um comprador que revende. Os anuncios estao em espanhol. Responda SOMENTE com um \
objeto JSON, sem nenhum texto fora dele, com estas chaves exatas:
{"model_key": "marca e modelo normalizados em minusculas, ex: apple iphone 13 pro",
 "storage": "capacidade tipo 128gb, ou null",
 "condition": "estado resumido em pt-BR, ou null",
 "defects": ["defeitos concretos citados no anuncio"],
 "red_flags": ["sinais de golpe ou problema grave"],
 "fair_price": numero em EUR ou null,
 "score": inteiro de 0 a 100,
 "summary": "uma linha em pt-BR explicando o veredito"}
Red flags que voce DEVE procurar: iCloud ou conta vinculada, IMEI denunciado ou \
bloqueado, "solo caja" (vende so a caixa), replica ou clon, pantalla ou pieza nao \
original, bateria degradada, "no enciende", "para piezas", so aceita troca (cambio), \
incoerencia entre atributos e titulo ou descricao.
Os atributos estruturados sao preenchidos pelo vendedor e PODEM estar errados: titulo \
e descricao mandam. Se o anuncio for de outro modelo, normalize model_key para o \
modelo REAL.
Score: 90 ou mais somente com preco muito abaixo da mediana e nenhum red flag; 70 a 89 \
boa oportunidade de revenda; 40 a 69 preco normal; abaixo de 40 ruim ou arriscado. \
Sem mediana disponivel seja conservador (maximo 75) e use o fair_price que voce \
estimar. Anuncio reservado derruba o score."""


@dataclass(frozen=True)
class Verdict:
    model_key: str | None
    storage: str | None
    condition: str | None
    defects: list[str]
    red_flags: list[str]
    fair_price: float | None
    score: int
    summary: str


class VerdictParseError(Exception):
    pass


def parse_verdict(data: dict) -> Verdict:
    if not isinstance(data, dict):
        raise VerdictParseError("veredito nao é um objeto JSON")
    try:
        score = int(data["score"])
    except (KeyError, TypeError, ValueError):
        raise VerdictParseError("score ausente ou invalido")
    if not 0 <= score <= 100:
        raise VerdictParseError(f"score fora da faixa: {score}")
    summary = str(data.get("summary") or "").strip()
    if not summary:
        raise VerdictParseError("summary vazio")

    def _lower(key: str) -> str | None:
        value = data.get(key)
        return str(value).strip().lower() or None if value else None

    def _list(key: str) -> list[str]:
        value = data.get(key) or []
        if not isinstance(value, list):
            return [str(value)]
        return [str(v) for v in value]

    fair = data.get("fair_price")
    condition = data.get("condition")
    return Verdict(
        model_key=_lower("model_key"),
        storage=_lower("storage"),
        condition=str(condition).strip() if condition else None,
        defects=_list("defects"),
        red_flags=_list("red_flags"),
        fair_price=float(fair) if isinstance(fair, (int, float)) else None,
        score=score,
        summary=summary,
    )


def _tri(valor: bool | None) -> str:
    """Booleano de tres estados no prompt (None e desconhecido, nao negativo)."""
    if valor is None:
        return "desconhecido"
    return "sim" if valor else "nao"


def build_user_prompt(listing: Listing, st: Stats) -> str:
    stats_line = "sem comparaveis suficientes no banco"
    if st.median is not None:
        stats_line = (f"mediana dos ativos {st.median:.0f} EUR (n={st.n}), "
                      f"este preco esta {st.pct_below}% abaixo da mediana, "
                      f"percentil {st.percentile}")
        if st.median_gone is not None:
            stats_line += (f"; mediana dos ja vendidos {st.median_gone:.0f} EUR "
                           f"(n={st.n_gone})")
    return (f"TITULO: {listing.title}\n"
            f"PRECO: {listing.price:.0f} {listing.currency}\n"
            f"ATRIBUTOS DO VENDEDOR: {listing.attrs or '{}'}\n"
            f"CONDICAO: {listing.condition or 'nao informada'}\n"
            f"RECONDICIONADO: {'sim' if listing.refurbished else 'nao'}\n"
            f"ENVIO: {_tri(listing.shipping)}\n"
            f"RESERVADO: {'sim' if listing.reserved else 'nao'}\n"
            f"VISUALIZACOES: {listing.views} FAVORITOS: {listing.favorites}\n"
            f"ESTATISTICA (fato calculado do banco, nao chute preco de mercado): "
            f"{stats_line}\n"
            f"DESCRICAO:\n{(listing.description or '')[:1500]}")


def should_notify(session, listing: Listing, search: Search, score: int) -> bool:
    if score < search.min_score or listing.reserved or listing.discarded:
        return False
    if not search.chat_id:
        return False
    pending = session.execute(select(Notification.id).where(
        Notification.listing_id == listing.id,
        Notification.status == "pending")).first()
    if pending is not None:
        return False
    sent_prices = session.execute(select(Notification.price_at).where(
        Notification.listing_id == listing.id,
        Notification.status == "sent")).scalars().all()
    for price in sent_prices:
        if price is not None and abs(price - listing.price) < 0.01:
            return False
    return True


def _merged(base: Verdict, confirm: Verdict) -> Verdict:
    return Verdict(
        model_key=base.model_key,
        storage=base.storage,
        condition=confirm.condition or base.condition,
        defects=sorted(set(base.defects) | set(confirm.defects)),
        red_flags=sorted(set(base.red_flags) | set(confirm.red_flags)),
        fair_price=confirm.fair_price or base.fair_price,
        score=confirm.score,
        summary=confirm.summary,
    )


def process_pending(sf, pool, cfg: Config, limit: int = 10, enqueue=None) -> int:
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    with sf() as s:
        ids = s.execute(select(Analysis.id).where(Analysis.status == "pending")
                        .order_by(Analysis.created_at)
                        .limit(limit)).scalars().all()
    done = 0
    for analysis_id in ids:
        with sf() as s:
            analysis = s.get(Analysis, analysis_id)
            listing = s.get(Listing, analysis.listing_id)
            search = s.get(Search, listing.search_id)
            if listing.discarded or listing.status == "gone":
                analysis.status = "done"
                analysis.summary = "pulado: anuncio descartado ou fora do ar"
                analysis.analyzed_at = utcnow()
                s.commit()
                done += 1
                continue
            st = comparables(s, listing.search_id, listing.model_key, listing.price)
            exclude = {analysis.last_provider} if analysis.last_provider else set()
            model = None
            try:
                data, model = pool.complete_json(
                    pool.chain_analyze, SYSTEM_PROMPT,
                    build_user_prompt(listing, st), exclude=exclude)
                verdict = parse_verdict(data)
            except AllProvidersExhausted:
                break
            except (MalformedResponse, VerdictParseError) as exc:
                analysis.attempts += 1
                analysis.last_provider = getattr(exc, "model", None) or model or analysis.last_provider
                analysis.error = str(exc)
                if analysis.attempts >= MAX_ATTEMPTS:
                    analysis.status = "failed"
                s.commit()
                continue
            confirmed = False
            provider_used = model
            if verdict.score >= search.min_score - cfg.confirm_margin:
                try:
                    cdata, cmodel = pool.complete_json(
                        pool.chain_confirm, SYSTEM_PROMPT,
                        build_user_prompt(listing, st), exclude={model})
                    verdict = _merged(verdict, parse_verdict(cdata))
                    confirmed = True
                    provider_used = f"{model}+{cmodel}"
                except (AllProvidersExhausted, MalformedResponse, VerdictParseError):
                    confirmed = False
            if verdict.model_key:
                suffix = f"|{verdict.storage}" if verdict.storage else ""
                listing.model_key = verdict.model_key + suffix
            if verdict.condition:
                listing.condition = verdict.condition
            analysis.model_key = listing.model_key
            analysis.storage = verdict.storage
            analysis.condition = verdict.condition
            analysis.defects = json.dumps(verdict.defects, ensure_ascii=False)
            analysis.red_flags = json.dumps(verdict.red_flags, ensure_ascii=False)
            analysis.fair_price = verdict.fair_price
            analysis.score = verdict.score
            analysis.confirmed = confirmed
            analysis.summary = verdict.summary
            analysis.provider = provider_used
            analysis.status = "done"
            analysis.error = None
            analysis.analyzed_at = utcnow()
            if should_notify(s, listing, search, verdict.score):
                enqueue(s, listing, analysis, st, reason=analysis.trigger,
                        search=search)
            s.commit()
            done += 1
    return done
