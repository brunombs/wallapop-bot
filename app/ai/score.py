"""Deal scoring. Statistics, not the LLM, judge the price.

The reference price is a trimmed median of comparable listings in our own
database. No network or LLM here, so rescoring the whole history is free.
"""

from __future__ import annotations

import logging
import statistics
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.ai.extract import derive, payload
from app.ai.vendedor import SUSPEITO
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, Seller
from app.products import get_profile
from app.products.base import EXCLUDED_CONDITIONS

logger = logging.getLogger(__name__)

# Bump when the curve or rules change: analyses with an older version get rescored.
SCORE_VERSION = 9

# Discount -> base score. Deep discounts are suspicious unless the evidence is
# strong (`_strong_evidence`), which selects the trusted curve.
_BELL_ANCHORS = [
    (-0.15, 18),
    (0.0, 42),
    (0.10, 66),
    (0.18, 82),
    (0.28, 90),
    (0.35, 74),
    (0.42, 52),
    (0.55, 22),
    (1.0, 8),
]
# Absurd discounts stay suspicious even with evidence: scammers write specs too.
_BELL_ANCHORS_TRUSTED = [
    (-0.15, 18),
    (0.0, 42),
    (0.10, 66),
    (0.18, 82),
    (0.28, 90),
    (0.45, 80),
    (0.60, 55),
    (0.80, 32),
    (1.0, 20),
]


def _interp(pts: list[tuple[float, float]], d: float) -> float:
    if d <= pts[0][0]:
        return float(pts[0][1])
    if d >= pts[-1][0]:
        return float(pts[-1][1])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
        if x0 <= d <= x1:
            return y0 + (y1 - y0) * (d - x0) / (x1 - x0)
    return 40.0


# Identifying spec per profile. The generic `variante` proves a configuration,
# not an identity.
_SPECS_QUE_IDENTIFICAM = ("chip", "model", "geracao")


def _strong_evidence(listing: Listing, analysis: Analysis) -> bool:
    """Whether the listing proved what it is, unlocking the trusted curve.

    The condition check is negative on purpose: a "like new" menu is one click
    away for a scammer, and honest sellers often say nothing.
    """
    ext = payload(analysis)
    ev = ext.get("evidence") or {}
    return (
        any(ev.get(spec) == "text" for spec in _SPECS_QUE_IDENTIFICAM)
        and listing.shipping is True
        and not ext.get("defects")
        and not ext.get("inconsistencies")
        and (analysis.confidence or 0) >= 0.7
        and analysis.condition not in ("pecas", "defeito_grave", "defeito_leve")
    )


def _bell(d: float, trusted: bool = False) -> float:
    return _interp(_BELL_ANCHORS_TRUSTED if trusted else _BELL_ANCHORS, d)


def trimmed_median(prices: list[float]) -> float | None:
    """Median without the top and bottom 10% (no trimming below 10 prices)."""
    if not prices:
        return None
    prices = sorted(prices)
    k = int(len(prices) * 0.1)
    trimmed = prices[k : len(prices) - k] or prices
    return float(statistics.median(trimmed))


# Latest completed analysis per listing, so price drops do not count it twice
# and queued analyses do not remove it from the sample.
_ULTIMA_ANALISE = (
    select(func.max(Analysis.id))
    .where(Analysis.listing_id == Listing.id, Analysis.is_product.is_not(None))
    .correlate(Listing)
    .scalar_subquery()
)


def reference_prices(
    session: Session,
    cfg: Config,
    key: str,
    key_col,
    exclude_listing_id: str,
    profile_key: str,
    conditions: str | tuple[str, ...],
) -> list[float]:
    """Comparable prices in euros, per profile across all searches."""
    cutoff = utcnow() - timedelta(days=cfg.ref_window_days)
    piso = get_profile(profile_key).ref_price_floor_eur
    if isinstance(conditions, str):
        conditions = (conditions,)
    consulta = (
        select(Listing.price)
        .join(Analysis, Analysis.listing_id == Listing.id)
        .where(
            key_col == key,
            Analysis.id == _ULTIMA_ANALISE,
            # Keys of different profiles could collide; never mix products.
            Analysis.profile_key == profile_key,
            Analysis.is_product.is_(True),
            # Defective devices must not pull down a healthy device's median.
            Analysis.condition.in_(conditions),
            Analysis.condition.not_in(EXCLUDED_CONDITIONS),
            Listing.price.is_not(None),
            Listing.price > piso,  # skip symbolic prices
            Listing.first_seen_at > cutoff,
            Listing.id != exclude_listing_id,
            Listing.discarded.is_(False),
            Listing.lixo.is_(None),
            # Bait prices from suspicious or deleted accounts would drag the median down.
            ~select(Seller.id)
            .where(
                Seller.id == Listing.seller_id,
                or_(Seller.veredito == SUSPEITO, Seller.situacao == "sumiu"),
            )
            .exists(),
        )
    )
    if cfg.ref_max_samples > 0:
        consulta = consulta.order_by(Listing.first_seen_at.desc(), Listing.id.desc()).limit(
            cfg.ref_max_samples
        )
    rows = session.execute(consulta).scalars().all()
    return list(rows)


# `unknown` means the text did not mention condition, not that the device is
# bad. It is the largest group, so excluding it would starve most medians.
_HEALTHY_REFERENCE_CONDITIONS = ("novo", "excelente", "bom", "unknown")


def _reference_conditions(condition: str | None) -> tuple[str, ...]:
    """Healthy conditions share one sample; others compare only with themselves."""
    if condition == "defeito_leve":
        return ("bom",)
    if condition in _HEALTHY_REFERENCE_CONDITIONS or condition is None:
        return _HEALTHY_REFERENCE_CONDITIONS
    return (condition,)


def _set_reference(analysis: Analysis, prices: list[float], kind: str) -> bool:
    """Store a usable reference, net of known defect costs."""
    raw_reference = trimmed_median(prices)
    if raw_reference is None:
        return False

    profile = get_profile(analysis.profile_key)
    discount = max(0.0, float(profile.reference_discount_eur(payload(analysis))))
    # A minor defect with unknown cost cannot inherit the healthy reference.
    if analysis.condition == "defeito_leve" and discount == 0:
        return False

    adjusted = raw_reference - discount
    if adjusted <= 0:
        return False
    analysis.ref_price = round(adjusted, 2)
    analysis.ref_kind = kind
    return True


# Coverage: wait for comparables only if some search keeps feeding the variant.
# Stray listings ("carona") arrive in a single day.
COVERAGE_MIN_DAYS = 2
# Shorter than the reference window, so sparse strays do not count as flow.
COVERAGE_WINDOW_DAYS = 30
# Day-one escape: a new search's baseline brings far more than any stray.
COVERAGE_MIN_ADS = 50


def is_covered(
    session: Session, cfg: Config, profile_key: str, key: str, key_col, analysis_id=None
) -> bool:
    """Whether the variant receives listings continuously.

    `analysis_id` always counts: its new key may not be in the database yet.
    """
    tem_a_chave = key_col == key
    if analysis_id is not None:
        tem_a_chave = or_(tem_a_chave, Analysis.id == analysis_id)
    cutoff_total = utcnow() - timedelta(days=cfg.ref_window_days)
    cutoff_dias = utcnow() - timedelta(days=COVERAGE_WINDOW_DAYS)
    total, dias = session.execute(
        select(
            func.count().filter(Listing.first_seen_at > cutoff_total),
            func.count(func.distinct(func.date(Listing.first_seen_at))).filter(
                Listing.first_seen_at > cutoff_dias
            ),
        )
        .select_from(Listing)
        .join(Analysis, Analysis.listing_id == Listing.id)
        .where(
            tem_a_chave,
            Analysis.id == _ULTIMA_ANALISE,
            Analysis.profile_key == profile_key,
            Analysis.is_product.is_(True),
        )
    ).one()
    return dias >= COVERAGE_MIN_DAYS or total >= COVERAGE_MIN_ADS


def _referencia_exata(session: Session, cfg: Config, analysis: Analysis, conditions) -> bool:
    prices = reference_prices(
        session,
        cfg,
        analysis.variant_key,
        Analysis.variant_key,
        analysis.listing_id,
        analysis.profile_key,
        conditions,
    )
    # Store the partial count too; the panel shows "2 of 5" while waiting.
    analysis.ref_count = len(prices)
    return len(prices) >= cfg.ref_min_samples and _set_reference(analysis, prices, "exact")


def _referencia_aproximada(session: Session, cfg: Config, analysis: Analysis, conditions) -> bool:
    prices = reference_prices(
        session,
        cfg,
        analysis.fallback_key,
        Analysis.fallback_key,
        analysis.listing_id,
        analysis.profile_key,
        conditions,
    )
    analysis.ref_count = max(analysis.ref_count or 0, len(prices))
    if len(prices) < cfg.ref_min_samples:
        return False
    analysis.ref_count = len(prices)
    return _set_reference(analysis, prices, "fallback")


def _tem_cobertura(session: Session, cfg: Config, analysis: Analysis) -> bool:
    """With a variant key only its own flow counts."""
    if analysis.variant_key:
        key, key_col = analysis.variant_key, Analysis.variant_key
    elif analysis.fallback_key:
        key, key_col = analysis.fallback_key, Analysis.fallback_key
    else:
        return False
    return is_covered(session, cfg, analysis.profile_key, key, key_col, analysis.id)


def compute_reference(session: Session, cfg: Config, listing: Listing, analysis: Analysis) -> None:
    """Fill ref_price/ref_count/ref_kind, falling back from variant to coarse key.

    Without a reference, `ref_kind` tells two cases apart:
    - `none`: the variant is fed, comparables are coming; the alert waits.
    - `carona`: nothing feeds the variant; the alert is filtered out.

    The sample is checked before coverage: a ready median is never vetoed.
    """
    analysis.ref_kind = "none"
    analysis.ref_price = None
    analysis.ref_count = 0
    conditions = _reference_conditions(analysis.condition)

    if analysis.variant_key and _referencia_exata(session, cfg, analysis, conditions):
        return

    # The coarse key is only safe when it is the sole identification; otherwise
    # 128 GB would be compared against 512 GB.
    so_aproximada = analysis.fallback_key and not analysis.variant_key
    if so_aproximada and _referencia_aproximada(session, cfg, analysis, conditions):
        return

    # No median: coverage decides whether to wait.
    if not _tem_cobertura(session, cfg, analysis):
        analysis.ref_kind = "carona"


def compute_pre_score(analysis: Analysis, listing: Listing) -> None:
    analysis.score = None
    analysis.discount_pct = None
    # Before the reference: scrap is a verdict on the device, not its price.
    if analysis.condition in EXCLUDED_CONDITIONS:
        analysis.score = 0
        return
    if not listing.price:
        return

    d = 0.0
    if analysis.ref_price:
        d = (analysis.ref_price - listing.price) / analysis.ref_price
        analysis.discount_pct = round(d, 4)

    ext = payload(analysis)
    profile = get_profile(analysis.profile_key)
    if not analysis.ref_price:
        return
    score = _bell(d, trusted=_strong_evidence(listing, analysis))
    if analysis.ref_kind == "fallback":
        score -= 8  # coarse reference, not the exact configuration
    if ext.get("assumed"):
        score -= 4  # assumed base specs
    if ext.get("inconsistencies"):
        score -= 12
    # Defect costs already reduced the reference; these are other adjustments.
    score += profile.score_penalty(ext)
    conf = analysis.confidence if analysis.confidence is not None else 0.5
    score *= 0.6 + 0.4 * max(0.0, min(1.0, conf))

    analysis.score = int(round(max(0.0, min(100.0, score))))


def score_analysis(session: Session, cfg: Config, listing: Listing, analysis: Analysis) -> None:
    """Score an already extracted listing. Deterministic, no LLM. Caller commits."""
    if not analysis.is_product:
        analysis.status = "skipped"
        # Stamp the version here too, or non-products are rescored forever.
        analysis.score_version = SCORE_VERSION
        analysis.scored_at = utcnow()
        return

    # Skip when the variant is too vague or both keys are missing. A coarse key
    # alone still has comparables.
    if (analysis.variant_key is None and analysis.fallback_key is None) or get_profile(
        analysis.profile_key
    ).is_ambiguous(analysis.variant_key):
        analysis.ref_kind = "ambiguous"
        analysis.ref_price = None
        analysis.ref_count = 0
        analysis.discount_pct = None
        analysis.score = None
        # NOT NULL column: empty string.
        analysis.verdict = ""
        analysis.score_version = SCORE_VERSION
        analysis.scored_at = utcnow()
        return

    compute_reference(session, cfg, listing, analysis)
    compute_pre_score(analysis, listing)

    analysis.score_version = SCORE_VERSION
    analysis.scored_at = utcnow()


def rescore(session: Session, cfg: Config, listing: Listing, analysis: Analysis) -> None:
    derive(listing, analysis, get_profile(analysis.profile_key))
    score_analysis(session, cfg, listing, analysis)
