"""Tabelas. Filas persistidas: Analysis(status=pending) e Notification(status=pending)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db import utcnow


class Base(DeclarativeBase):
    pass


class Search(Base):
    __tablename__ = "searches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    url: Mapped[str]
    api_params: Mapped[str]  # JSON dict dos parametros da API
    chat_id: Mapped[str] = mapped_column(default="")
    interval_minutes: Mapped[int] = mapped_column(default=5)
    min_score: Mapped[int] = mapped_column(default=70)
    price_drop_pct: Mapped[int] = mapped_column(default=10)
    active: Mapped[bool] = mapped_column(default=True)
    archived: Mapped[bool] = mapped_column(default=False)
    baseline_done: Mapped[bool] = mapped_column(default=False)
    last_incremental_at: Mapped[datetime | None] = mapped_column(default=None)
    last_full_sweep_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Listing(Base):
    __tablename__ = "listings"

    id: Mapped[str] = mapped_column(primary_key=True)  # id do Wallapop
    title: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    price: Mapped[float]
    currency: Mapped[str] = mapped_column(default="EUR")
    attrs: Mapped[str] = mapped_column(default="{}")  # JSON marca/modelo/etc
    model_key: Mapped[str | None] = mapped_column(default=None)
    condition: Mapped[str | None] = mapped_column(default=None)
    shipping: Mapped[bool | None] = mapped_column(default=None)  # None = desconhecido
    refurbished: Mapped[bool] = mapped_column(default=False)
    reserved: Mapped[bool] = mapped_column(default=False)
    city: Mapped[str | None] = mapped_column(default=None)
    seller_id: Mapped[str | None] = mapped_column(default=None)
    views: Mapped[int] = mapped_column(default=0)
    favorites: Mapped[int] = mapped_column(default=0)
    web_url: Mapped[str] = mapped_column(default="")
    image_url: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="active")  # active | gone
    discarded: Mapped[bool] = mapped_column(default=False)
    detail_fetched: Mapped[bool] = mapped_column(default=False)
    posted_at: Mapped[datetime | None] = mapped_column(default=None)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_listings_status", Listing.status)
Index("ix_listings_model_key", Listing.model_key)


class ListingSearch(Base):
    """Associacao N:N: o mesmo anuncio pode ser coberto por varias buscas.

    O anuncio e global (a extracao e sobre o anuncio, nao sobre a busca) e e
    aqui que mora o que e por busca: quando aquele par nasceu e quando aquela
    busca viu o anuncio pela ultima vez (o que decide o "gone" da varredura
    completa).
    """

    __tablename__ = "listing_searches"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"),
                                            primary_key=True)
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"),
                                           primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_listing_searches_search", ListingSearch.search_id)


class PricePoint(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    price: Mapped[float]
    observed_at: Mapped[datetime] = mapped_column(default=utcnow)


class Analysis(Base):
    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    # perfil da primeira busca que viu o anuncio, nunca reclassificado (a
    # fonte do perfil chega com Search.profile_key na T1.12)
    profile_key: Mapped[str | None] = mapped_column(default=None)
    trigger: Mapped[str]  # new | price_drop
    status: Mapped[str] = mapped_column(default="pending")  # pending | done | failed
    attempts: Mapped[int] = mapped_column(default=0)
    last_provider: Mapped[str | None] = mapped_column(default=None)
    price_at: Mapped[float | None] = mapped_column(default=None)
    model_key: Mapped[str | None] = mapped_column(default=None)
    storage: Mapped[str | None] = mapped_column(default=None)
    condition: Mapped[str | None] = mapped_column(default=None)
    defects: Mapped[str] = mapped_column(default="[]")  # JSON list[str]
    red_flags: Mapped[str] = mapped_column(default="[]")  # JSON list[str]
    fair_price: Mapped[float | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    confirmed: Mapped[bool] = mapped_column(default=False)
    summary: Mapped[str] = mapped_column(default="")
    provider: Mapped[str | None] = mapped_column(default=None)
    error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    analyzed_at: Mapped[datetime | None] = mapped_column(default=None)


Index("ix_analyses_status", Analysis.status)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"), default=None)
    # nulo nas linhas anteriores a N:N (e nos avisos de ops, que nao tem busca)
    search_id: Mapped[int | None] = mapped_column(ForeignKey("searches.id"),
                                                  default=None)
    chat_id: Mapped[str]
    reason: Mapped[str]  # new | price_drop | ops
    text: Mapped[str]
    photo_url: Mapped[str | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    price_at: Mapped[float | None] = mapped_column(default=None)
    attempts: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(default="pending")  # pending | sent | failed
    error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)


Index("ix_notifications_status", Notification.status)


class ProviderState(Base):
    __tablename__ = "provider_state"

    model: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[str]  # YYYY-MM-DD no fuso da cota do provedor (dia_da_cota)
    used: Mapped[int] = mapped_column(default=0)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(default="")
