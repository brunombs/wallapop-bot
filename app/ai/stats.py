"""Chave de modelo normalizada e estatistica de comparaveis. Mediana e codigo, nao IA."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Listing

_STORAGE_RE = re.compile(r"(\d+)\s?(gb|tb)\b", re.IGNORECASE)
_WITH_STORAGE = {"iphone", "ipad"}
_FAMILIES = (
    re.compile(r"\b(iphone\s?\d{1,2}[a-z]?(?:\s?(?:pro\s?max|pro|plus|mini))?)\b", re.I),
    re.compile(r"\b(macbook(?:\s?(?:air|pro))?(?:\s?m\d)?)\b", re.I),
    re.compile(r"\b(ipad(?:\s?(?:pro|air|mini))?)\b", re.I),
    re.compile(r"\b(apple\s?watch(?:\s?(?:ultra|se|series\s?\d+))?)\b", re.I),
    re.compile(r"\b(ps5|playstation\s?5)\b", re.I),
    re.compile(r"\b(gopro(?:\s?hero)?\s?\d+)\b", re.I),
    re.compile(r"\b(nintendo\s?switch(?:\s?oled)?)\b", re.I),
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _storage_suffix(title: str, attrs: dict[str, str], family: str | None = None) -> str:
    attrs_storage = attrs.get("storage_capacity") or ""
    match = _STORAGE_RE.search(attrs_storage)
    if match:
        return f"|{match.group(1)}{match.group(2).lower()}"
    if family and not any(f in family.lower() for f in _WITH_STORAGE):
        return ""
    match = _STORAGE_RE.search(title)
    if not match:
        return ""
    return f"|{match.group(1)}{match.group(2).lower()}"


def model_key_heuristic(title: str, attrs: dict[str, str]) -> str | None:
    base: str | None = None
    family: str | None = None
    if attrs.get("model"):
        base = _clean(f"{attrs.get('brand', '')} {attrs['model']}")
        family = base
    else:
        for pattern in _FAMILIES:
            match = pattern.search(title)
            if match:
                base = _clean(match.group(1))
                if base == "playstation 5":
                    base = "ps5"
                family = base
                break
    if not base:
        return None
    return base + _storage_suffix(title, attrs, family)


@dataclass(frozen=True)
class Stats:
    median: float | None
    n: int
    percentile: int | None
    pct_below: int | None
    median_gone: float | None
    n_gone: int


def _prices(session: Session, model_key: str, status: str) -> list[float]:
    rows = session.execute(
        select(Listing.price).where(
            Listing.model_key == model_key,
            Listing.status == status,
            Listing.discarded.is_(False),
        )
    ).scalars().all()
    return list(rows)


def comparables(session: Session, model_key: str | None, price: float) -> Stats:
    """Amostra global do model_key, nunca por busca.

    O anuncio deixou de pertencer a uma busca (associacao N:N), e duas buscas
    sobrepostas descreviam o mesmo mercado: agregar por busca fatiava a
    amostra e dava medianas diferentes para o mesmo modelo.
    """
    if not model_key:
        return Stats(None, 0, None, None, None, 0)
    active = _prices(session, model_key, "active")
    gone = _prices(session, model_key, "gone")
    median = statistics.median(active) if len(active) >= 3 else None
    median_gone = statistics.median(gone) if len(gone) >= 3 else None
    percentile = None
    pct_below = None
    if active:
        percentile = round(100 * sum(1 for p in active if p <= price) / len(active))
    if median:
        pct_below = round(100 * (median - price) / median)
    return Stats(median, len(active), percentile, pct_below, median_gone, len(gone))
