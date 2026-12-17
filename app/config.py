"""Configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace

MAX_HORAS_DE_BACKUP = 8760
MAX_COPIAS = 100


def limitar_backup(cfg: Config) -> Config:
    """Clamp the backup fields to the same limits the panel enforces."""
    horas = min(max(cfg.backup_intervalo_horas, 1), MAX_HORAS_DE_BACKUP)
    copias = min(max(cfg.backup_keep, 1), MAX_COPIAS)
    if (horas, copias) == (cfg.backup_intervalo_horas, cfg.backup_keep):
        return cfg
    return replace(cfg, backup_intervalo_horas=horas, backup_keep=copias)


@dataclass(frozen=True)
class Config:
    db_path: str = "data/wallapop.db"
    backup_dir: str = "data/backups"
    backup_keep: int = 3
    # Hours between backups; the panel can override it.
    backup_intervalo_horas: int = 24
    request_delay_min: float = 2.0
    request_delay_max: float = 4.0
    max_pages: int = 100
    detail_budget_per_cycle: int = 20
    full_sweep_hour: int = 7
    ai_budget_per_cycle: int = 10
    # Listings per extraction call. Provider quotas are per request, so batching
    # stretches them; keeping batches around 5-6 avoids truncation and missed
    # items on lite models with structured schemas.
    ai_batch_size: int = 6
    ai_backlog_alert: int = 50
    gemini_api_key: str = ""
    # Chain format: model:requests_per_day:interval_s[:reasoning]. The interval
    # keeps each model under its per-minute quota. A model name that does not
    # exist still spends a unit of the daily quota before the 404, so names are
    # checked against the API by a test. Extraction is a simple task, so
    # reasoning is set to `minimal`.
    gemini_analyze_models: str = (
        "gemini-3.5-flash-lite:500:4:minimal,gemini-3.1-flash-lite:500:4:minimal"
    )
    # Search center (Madrid). Wallapop returns odd results without lat/lon.
    centro_nome: str = ""
    center_lat: str = "40.4168"
    center_lon: str = "-3.7038"
    # Disk space and retention
    teto_banco_mb: int = 5000
    alerta_banco_mb: int = 4000
    retencao_dias: int = 120
    retencao_pulados_dias: int = 14
    poda_payload_dias: int = 7
    # Lower bound for retention; env only, so the price reference window cannot
    # be wiped from the panel.
    piso_retencao_dias: int = 90
    ref_window_days: int = 90
    ref_min_samples: int = 5
    # Cap per-variant sample size to the newest observations so active markets
    # stay current and queries stay bounded.
    ref_max_samples: int = 150
    log_level: str = "INFO"
    # HTTP proxy for every Wallapop request (API and image CDN), e.g.
    # http://100.x.y.z:8888. Wallapop answers 403 to datacenter IP ranges, so a
    # host on a residential line can relay the traffic. Empty means direct.
    wallapop_proxy: str = ""
    # Panel login. `AUTH=off` is for panels reachable only by VPN or localhost.
    auth: bool = True
    # Signs the session cookie; empty means a key generated beside the database.
    secret_key: str = ""
    # Sent/Silenced/Summary review pages; off by default.
    revisao: bool = False


def _get(name: str, default, cast):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return cast(raw)


def load_config() -> Config:
    return limitar_backup(_ler_config())


def _ler_config() -> Config:
    return Config(
        db_path=_get("DB_PATH", "data/wallapop.db", str),
        backup_dir=_get("BACKUP_DIR", "data/backups", str),
        backup_keep=_get("BACKUP_KEEP", 3, int),
        backup_intervalo_horas=_get("BACKUP_INTERVALO_HORAS", 24, int),
        request_delay_min=_get("REQUEST_DELAY_MIN", 2.0, float),
        request_delay_max=_get("REQUEST_DELAY_MAX", 4.0, float),
        max_pages=_get("MAX_PAGES", 100, int),
        detail_budget_per_cycle=_get("DETAIL_BUDGET_PER_CYCLE", 20, int),
        full_sweep_hour=_get("FULL_SWEEP_HOUR", 7, int),
        ai_budget_per_cycle=_get("AI_BUDGET_PER_CYCLE", 10, int),
        ai_batch_size=_get("AI_BATCH_SIZE", 6, int),
        ai_backlog_alert=_get("AI_BACKLOG_ALERT", 50, int),
        gemini_api_key=_get("GEMINI_API_KEY", "", str),
        gemini_analyze_models=_get("GEMINI_ANALYZE_MODELS", Config.gemini_analyze_models, str),
        centro_nome=_get("CENTRO_NOME", "", str),
        center_lat=_get("CENTER_LAT", "40.4168", str),
        center_lon=_get("CENTER_LON", "-3.7038", str),
        teto_banco_mb=_get("TETO_BANCO_MB", 5000, int),
        alerta_banco_mb=_get("ALERTA_BANCO_MB", 4000, int),
        retencao_dias=_get("RETENCAO_DIAS", 120, int),
        retencao_pulados_dias=_get("RETENCAO_PULADOS_DIAS", 14, int),
        poda_payload_dias=_get("PODA_PAYLOAD_DIAS", 7, int),
        piso_retencao_dias=_get("PISO_RETENCAO_DIAS", 90, int),
        ref_window_days=_get("REF_WINDOW_DAYS", 90, int),
        ref_min_samples=_get("REF_MIN_SAMPLES", 5, int),
        ref_max_samples=_get("REF_MAX_SAMPLES", 150, int),
        log_level=_get("LOG_LEVEL", "INFO", str),
        wallapop_proxy=_get("WALLAPOP_PROXY", "", str),
        auth=os.environ.get("AUTH", "").strip().lower() != "off",
        secret_key=_get("SECRET_KEY", "", str),
        revisao=os.environ.get("REVISAO", "").strip().lower() in ("on", "1", "true"),
    )
