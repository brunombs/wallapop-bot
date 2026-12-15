"""Database tables. Analysis and Notification rows with status=pending act as queues."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, Text, func, text
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db import utcnow


def _params(api_params: str | None) -> dict:
    """`api_params` as a dict; empty or invalid JSON gives `{}`."""
    try:
        dados = json.loads(api_params or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


class Base(DeclarativeBase):
    pass


class Search(Base):
    __tablename__ = "searches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    url: Mapped[str]
    api_params: Mapped[str]  # JSON dict of API params
    chat_id: Mapped[str] = mapped_column(default="")
    # Forum topic for this search's alerts:
    #   NULL: inherit the global topic (only when `chat_id` is also empty);
    #         the only state that allows creating a topic automatically.
    #   0:    the group root, outside any topic.
    #   N:    topic N.
    # 0 and None are both falsy: always compare with `is None`.
    telegram_topic_id: Mapped[int | None] = mapped_column(default=None)
    interval_minutes: Mapped[int] = mapped_column(default=5)
    min_score: Mapped[int] = mapped_column(default=70)
    # --- Buying target (read by app.ai.portao) --------------------------------
    # Price ceiling in whole euros. NULL means no ceiling (score decides);
    # 0 means nothing passes on price. Compare with `is None`.
    teto_eur: Mapped[int | None] = mapped_column(default=None)
    # Negotiation margin, % over the ceiling. Between ceiling and ceiling+margin
    # the score must confirm. Only used with a ceiling.
    margem_pct: Mapped[int] = mapped_column(default=25)
    # Accepted variant key patterns, comma or newline separated. `*` is a
    # wildcard; a `!` prefix excludes and wins over includes. Empty accepts all.
    #     gen_*playstation_5_slim*, !*digital*, !*lector_sin*
    variantes_permitidas: Mapped[str] = mapped_column(Text, default="")
    # Parent search when this is a local variant (`app/busca_local.py`). A
    # family alerts each listing only once. No foreign key.
    origem_id: Mapped[int | None] = mapped_column(default=None)
    # Rule set key from `app/preferencias.py`. Empty means no rules.
    regras: Mapped[str] = mapped_column(String(30), default="", server_default="")
    # City of this search (see `app.centro`). Without coordinates the instance's is used.
    centro_nome: Mapped[str] = mapped_column(String(120), default="", server_default="")
    centro_lat: Mapped[float | None] = mapped_column(default=None)
    centro_lon: Mapped[float | None] = mapped_column(default=None)

    # Shipping requirement, derived from the `is_shippable` API param so it
    # cannot disagree with the search URL.
    @hybrid_property
    def exige_envio(self) -> bool:
        return _params(self.api_params).get("is_shippable") == "true"

    @exige_envio.inplace.setter
    def _exige_envio_setter(self, valor: bool) -> None:
        params = _params(self.api_params)
        if valor:
            params["is_shippable"] = "true"
        else:
            params.pop("is_shippable", None)
        self.api_params = json.dumps(params, ensure_ascii=False)

    @exige_envio.inplace.expression
    @classmethod
    def _exige_envio_expression(cls):
        return func.coalesce(func.json_extract(cls.api_params, "$.is_shippable"), "") == "true"

    # Silence listings from suspicious sellers (`app.ai.vendedor`). Per search,
    # since the risk depends on the product.
    bloquear_vendedor_suspeito: Mapped[bool] = mapped_column(default=True)
    price_drop_pct: Mapped[int] = mapped_column(default=10)
    # False makes a sensor search: swept and scored but never alerts. Keeps the
    # price median broad when alerting searches are narrow.
    notify_enabled: Mapped[bool] = mapped_column(default=True)
    # Whether listings found during the initial baseline also alert.
    notify_backlog: Mapped[bool] = mapped_column(default=False)
    # Product profile (app/products). A listing takes the profile of the first
    # search that saw it and keeps it.
    profile_key: Mapped[str] = mapped_column(String(12), default="generico")
    active: Mapped[bool] = mapped_column(default=True)
    archived: Mapped[bool] = mapped_column(default=False)
    baseline_done: Mapped[bool] = mapped_column(default=False)
    last_incremental_at: Mapped[datetime | None] = mapped_column(default=None)
    # Start of the last full sweep, used to decide which listings are gone,
    # and its end, used for scheduling. One field cannot serve both.
    last_full_sweep_at: Mapped[datetime | None] = mapped_column(default=None)
    full_sweep_done_at: Mapped[datetime | None] = mapped_column(default=None)
    # Per-search block cooldown (see `app.limites.bloquear_busca`).
    blocked_until: Mapped[datetime | None] = mapped_column(default=None)
    block_level: Mapped[int] = mapped_column(default=0)
    # JSON state of an unfinished full sweep: API cursor, start time and pages
    # read. NULL when none is in progress.
    full_sweep_cursor: Mapped[str | None] = mapped_column(Text, default=None)
    # Pending incremental sweep state, separate from the full sweep.
    incremental_sweep_cursor: Mapped[str | None] = mapped_column(Text, default=None)
    # Listing count reported by Wallapop on the last full sweep. None is unknown.
    total_remoto: Mapped[int | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Listing(Base):
    __tablename__ = "listings"

    id: Mapped[str] = mapped_column(primary_key=True)  # Wallapop id
    title: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    price: Mapped[float]
    currency: Mapped[str] = mapped_column(default="EUR")
    attrs: Mapped[str] = mapped_column(default="{}")  # JSON brand/model/etc
    # Raw API payloads, kept for reprocessing: `raw` is the search item
    # (written once) and `detail_raw` the detail response.
    raw: Mapped[str | None] = mapped_column(Text, default=None)
    detail_raw: Mapped[str | None] = mapped_column(Text, default=None)
    detail_fetched_at: Mapped[datetime | None] = mapped_column(default=None)
    model_key: Mapped[str | None] = mapped_column(default=None)
    condition: Mapped[str | None] = mapped_column(default=None)
    shipping: Mapped[bool | None] = mapped_column(default=None)  # None = unknown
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
    # Why the text itself is junk (parts, wanted ad, broken screen...), set when
    # an analysis is scored; NULL when clean or not yet analyzed.
    lixo: Mapped[str | None] = mapped_column(default=None)
    detail_fetched: Mapped[bool] = mapped_column(default=False)
    posted_at: Mapped[datetime | None] = mapped_column(default=None)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_listings_status", Listing.status)
Index("ix_listings_model_key", Listing.model_key)
# The partial indexes cover only rows that still have raw payloads to prune.
Index("ix_listings_status_first_seen", Listing.status, Listing.first_seen_at)
Index("ix_listings_first_seen", Listing.first_seen_at)
Index("ix_listings_raw_pendente", Listing.first_seen_at, sqlite_where=text("raw IS NOT NULL"))
Index(
    "ix_listings_detail_raw_pendente",
    Listing.detail_fetched_at,
    sqlite_where=text("detail_raw IS NOT NULL"),
)


class Seller(Base):
    """Seller profile, cached per seller rather than per listing.

    Used to flag scams, such as accounts created minutes before posting with
    no sales.
    """

    __tablename__ = "sellers"

    id: Mapped[str] = mapped_column(primary_key=True)  # Wallapop user_id
    # NULL means not fetched, 0 means the API reported zero. Mixing them up
    # flags sellers that were never measured, so compare with `is None`.
    registrado_em: Mapped[datetime | None] = mapped_column(default=None)
    vendas: Mapped[int | None] = mapped_column(default=None)
    avaliacoes: Mapped[int | None] = mapped_column(default=None)
    denuncias: Mapped[int | None] = mapped_column(default=None)
    nota: Mapped[float | None] = mapped_column(default=None)
    tipo: Mapped[str | None] = mapped_column(default=None)  # normal | professional
    # ok | sumiu | erro. `sumiu` is a 404 on /users/{id}: the account was
    # deleted or banned, which is a signal, not a failure.
    situacao: Mapped[str] = mapped_column(default="ok")
    # Stored result of `app.ai.vendedor.avalia_vendedor`, so the price median
    # SQL can exclude suspicious sellers. Code holding a Seller should call
    # `avalia_vendedor` instead; this value is only as fresh as `visto_em`.
    veredito: Mapped[str | None] = mapped_column(default=None)
    # Raw payloads, kept for rules that may need fields not normalized today.
    perfil_raw: Mapped[str | None] = mapped_column(Text, default=None)
    stats_raw: Mapped[str | None] = mapped_column(Text, default=None)
    # Fetch time, used as the cache TTL.
    visto_em: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_sellers_visto_em", Seller.visto_em)
Index("ix_sellers_veredito", Seller.veredito)


class ListingSearch(Base):
    """Many-to-many link: one listing can be covered by several searches.

    `last_seen_at` here decides when a full sweep marks a listing as gone.
    """

    __tablename__ = "listing_searches"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), primary_key=True)
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"), primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Link created during the search's baseline; never turns a sensor analysis
    # into a backlog alert.
    discovered_in_baseline: Mapped[bool] = mapped_column(default=False)


Index("ix_listing_searches_search", ListingSearch.search_id)


class PricePoint(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    price: Mapped[float]
    observed_at: Mapped[datetime] = mapped_column(default=utcnow)


# Without it, deleting a listing scans the whole table for the foreign key.
Index("ix_price_history_listing_id", PricePoint.listing_id)


class Analysis(Base):
    """What the LLM extracted from a listing and what code derived from it.

    `extracted` holds the raw LLM payload and is never recomputed; derived
    columns come from it deterministically and can be rebuilt without quota.
    """

    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    trigger: Mapped[str]  # new | price_drop | sensor_baseline
    # pending | done | failed | skipped (out of profile scope or refused; not
    # retried)
    status: Mapped[str] = mapped_column(default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    last_provider: Mapped[str | None] = mapped_column(default=None)
    price_at: Mapped[float | None] = mapped_column(default=None)
    profile_key: Mapped[str | None] = mapped_column(String(12), default=None)
    # None until extracted; False when the LLM says it is another product.
    is_product: Mapped[bool | None] = mapped_column(default=None)
    # JSON: raw LLM payload plus `evidence`, `assumed`, `unknown`, `flags`
    # and `refused_reason`
    extracted: Mapped[str] = mapped_column(Text, default="{}")
    variant_key: Mapped[str | None] = mapped_column(String(80), default=None)
    fallback_key: Mapped[str | None] = mapped_column(String(60), default=None)
    condition: Mapped[str | None] = mapped_column(default=None)
    confidence: Mapped[float | None] = mapped_column(default=None)
    # Reference price: median, sample size and kind
    # (exact | fallback | none | carona | ambiguous)
    ref_price: Mapped[float | None] = mapped_column(default=None)
    ref_count: Mapped[int | None] = mapped_column(default=None)
    ref_kind: Mapped[str | None] = mapped_column(String(12), default=None)
    discount_pct: Mapped[float | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    score_version: Mapped[int | None] = mapped_column(default=None)
    # Unused manual review fields, kept for compatibility.
    human_verdict: Mapped[str | None] = mapped_column(String(4), default=None)
    human_note: Mapped[str | None] = mapped_column(Text, default=None)
    evaluated_at: Mapped[datetime | None] = mapped_column(default=None)
    evaluation_score: Mapped[int | None] = mapped_column(default=None)
    evaluation_min_score: Mapped[int | None] = mapped_column(default=None)
    # Unused; kept so an older image can run without a migration.
    deal_confirmed: Mapped[bool | None] = mapped_column(default=None)
    confirm_reason: Mapped[str | None] = mapped_column(Text, default=None)
    confirm_model: Mapped[str | None] = mapped_column(default=None)
    confirmed_at: Mapped[datetime | None] = mapped_column(default=None)
    confirm_count: Mapped[int] = mapped_column(default=0)
    verdict: Mapped[str] = mapped_column(Text, default="")
    risk_flags: Mapped[str] = mapped_column(Text, default="[]")  # JSON list[str]
    provider: Mapped[str | None] = mapped_column(default=None)
    error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    analyzed_at: Mapped[datetime | None] = mapped_column(default=None)
    scored_at: Mapped[datetime | None] = mapped_column(default=None)


Index("ix_analyses_status", Analysis.status)
# Rescoring queue. Starts with `status` so SQLite picks it without ANALYZE.
Index(
    "ix_analyses_repontuacao",
    Analysis.status,
    Analysis.score_version,
    Analysis.score,
    Analysis.ref_kind,
    Analysis.scored_at,
)
# Latest analysis per listing, used by the price reference.
Index("ix_analyses_listing_id", Analysis.listing_id, Analysis.id)
# Latest finished analysis in the listings page. Without `status` in the middle
# SQLite picks `ix_analyses_status` instead.
Index("ix_analyses_listing_status_id", Analysis.listing_id, Analysis.status, Analysis.id)
# The two grouping keys of the price median.
Index("ix_analyses_variant_key", Analysis.variant_key)
Index("ix_analyses_fallback_key", Analysis.fallback_key)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"), default=None)
    # NULL for ops alerts and for rows older than the many-to-many link.
    search_id: Mapped[int | None] = mapped_column(ForeignKey("searches.id"), default=None)
    chat_id: Mapped[str]
    # Topic captured at enqueue time, so later panel changes do not move
    # queued or sent alerts.
    topic_id: Mapped[int | None] = mapped_column(default=None)
    reason: Mapped[str]  # new | price_drop | ops
    text: Mapped[str]
    photo_url: Mapped[str | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    price_at: Mapped[float | None] = mapped_column(default=None)
    attempts: Mapped[int] = mapped_column(default=0)
    # waiting_seller | pending | sending | sent | delivery_unknown | failed | filtered
    status: Mapped[str] = mapped_column(default="pending")
    error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)
    seller_deadline_at: Mapped[datetime | None] = mapped_column(default=None)
    seller_next_attempt_at: Mapped[datetime | None] = mapped_column(default=None)
    seller_attempts: Mapped[int] = mapped_column(default=0)
    seller_error_kind: Mapped[str | None] = mapped_column(String(32), default=None)
    telegram_message_id: Mapped[int | None] = mapped_column(default=None)
    # Unused (see `Analysis.deal_confirmed`).
    juiz_no_envio: Mapped[str | None] = mapped_column(String(12), default=None)
    # Manual review in the panel. `motivo` is why the alert passed (`explica_alvo`).
    motivo: Mapped[str | None] = mapped_column(default=None)
    comentario: Mapped[str | None] = mapped_column(Text, default=None)
    comentado_em: Mapped[datetime | None] = mapped_column(default=None)
    # None (not tried) | ok | falhou | apagada. See app/fotos.py.
    foto_status: Mapped[str | None] = mapped_column(String(8), default=None)


Index("ix_notifications_status", Notification.status)
# One row per (listing, search): `enqueue_alert` upserts, so a price drop
# re-alerts without duplicates. NULLs never collide in SQLite.
Index(
    "ix_notifications_listing_search", Notification.listing_id, Notification.search_id, unique=True
)


class Silencio(Base):
    """A listing in the price range that did not alert, and why.

    One row per (listing, search), see `app/silencios.py`.
    """

    __tablename__ = "silencios"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"))
    motivo: Mapped[str]
    price_at: Mapped[float | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    criado_em: Mapped[datetime] = mapped_column(default=utcnow)
    atualizado_em: Mapped[datetime] = mapped_column(default=utcnow)
    comentario: Mapped[str | None] = mapped_column(Text, default=None)
    devia_avisar: Mapped[bool | None] = mapped_column(default=None)
    comentado_em: Mapped[datetime | None] = mapped_column(default=None)


Index("ix_silencios_par", Silencio.listing_id, Silencio.search_id, unique=True)
Index("ix_silencios_search_id", Silencio.search_id)
Index("ix_silencios_atualizado_em", Silencio.atualizado_em)


class ProviderState(Base):
    __tablename__ = "provider_state"

    model: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[str]  # YYYY-MM-DD in the provider's quota timezone
    used: Mapped[int] = mapped_column(default=0)


class AiUso(Base):
    """AI call outcomes aggregated by day, model, chain and result.

    `provider_state` counts quota spent; this shows what each request returned
    ("ok", "timeout", "http_503", ...) and the tokens used.
    """

    __tablename__ = "ai_uso"

    dia: Mapped[str] = mapped_column(primary_key=True)  # dia_da_cota
    modelo: Mapped[str] = mapped_column(primary_key=True)
    cadeia: Mapped[str] = mapped_column(primary_key=True)
    resultado: Mapped[str] = mapped_column(primary_key=True)
    n: Mapped[int] = mapped_column(default=0)
    tokens_entrada: Mapped[int] = mapped_column(default=0)
    tokens_saida: Mapped[int] = mapped_column(default=0)
    tokens_pensamento: Mapped[int] = mapped_column(default=0)
    # Input tokens served from cache, and listings sent. `cadeia` is
    # "analyze/<profile>".
    tokens_cache: Mapped[int] = mapped_column(default=0)
    anuncios: Mapped[int] = mapped_column(default=0)
    segundos: Mapped[float] = mapped_column(default=0.0)
    # Slowest call in the group, used to size the timeout.
    segundos_max: Mapped[float] = mapped_column(default=0.0)
    ultimo_detalhe: Mapped[str | None] = mapped_column(default=None)
    ultimo_em: Mapped[datetime | None] = mapped_column(default=None)


class SegundaOlhada(Base):
    """Unused table, kept so an older image can run without a migration.

    The purge still deletes its rows. `analysis_id` has no FK so rows can be
    deleted in any order.
    """

    __tablename__ = "segunda_olhada"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    analysis_id: Mapped[int]
    status: Mapped[str] = mapped_column(String(8))
    tentativas: Mapped[int] = mapped_column(default=0)
    modelo: Mapped[str | None] = mapped_column(default=None)
    fotos: Mapped[int] = mapped_column(default=0)
    achados: Mapped[str] = mapped_column(Text, default="[]")  # JSON
    motivos: Mapped[str] = mapped_column(default="")
    resumo: Mapped[str] = mapped_column(Text, default="")
    versao: Mapped[int] = mapped_column(server_default=text("1"))
    olhado_at: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_segunda_olhada_analysis_id", SegundaOlhada.analysis_id, unique=True)
Index("ix_segunda_olhada_listing_id", SegundaOlhada.listing_id)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(default="")


class Owner(Base):
    """The panel account; there is only the row with id 1."""

    __tablename__ = "owner"

    id: Mapped[int] = mapped_column(primary_key=True)
    usuario: Mapped[str]
    senha_hash: Mapped[str]
    criado_em: Mapped[datetime] = mapped_column(default=utcnow)
    senha_trocada_em: Mapped[datetime] = mapped_column(default=utcnow)


class CustomProfile(Base):
    """Unused table of panel-defined profiles; stays empty."""

    __tablename__ = "custom_profiles"

    key: Mapped[str] = mapped_column(String(12), primary_key=True)
    display_name: Mapped[str]
    display_name_plural: Mapped[str | None] = mapped_column(default=None)
    noun: Mapped[str | None] = mapped_column(default=None)
    prompt_rules: Mapped[str | None] = mapped_column(Text, default=None)
    sinonimos: Mapped[str | None] = mapped_column(Text, default=None)
    ruido: Mapped[str | None] = mapped_column(Text, default=None)
    acompanha: Mapped[str | None] = mapped_column(Text, default=None)
    ref_price_floor_eur: Mapped[int | None] = mapped_column(default=None)
    example_url: Mapped[str | None] = mapped_column(Text, default=None)
    ativo: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str | None] = mapped_column(default=None)


class ProfileOverride(Base):
    """Unused table of profile overrides; stays empty."""

    __tablename__ = "profile_overrides"

    profile_key: Mapped[str] = mapped_column(String(12), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(default=None)
    display_name_plural: Mapped[str | None] = mapped_column(default=None)
    example_url: Mapped[str | None] = mapped_column(Text, default=None)
    prompt_rules: Mapped[str | None] = mapped_column(Text, default=None)
    ref_price_floor_eur: Mapped[int | None] = mapped_column(default=None)
    prompt_blocks: Mapped[str | None] = mapped_column(Text, default=None)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str | None] = mapped_column(default=None)
