"""Configuracao por variaveis de ambiente com padroes seguros."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    db_path: str = "data/wallapop.db"
    backup_dir: str = "data/backups"
    backup_keep: int = 7
    request_delay_min: float = 2.0
    request_delay_max: float = 4.0
    max_pages: int = 100
    detail_budget_per_cycle: int = 20
    default_interval_minutes: int = 5
    full_sweep_hour: int = 7
    confirm_margin: int = 10
    ai_budget_per_cycle: int = 10
    ai_backlog_alert: int = 50
    block_alert_minutes: int = 30
    gemini_api_key: str = ""
    gemini_analyze_models: str = "gemini-3.1-flash-lite:500:15,gemma-4-31b-it:14400:30"
    gemini_confirm_models: str = "gemini-3.5-flash:20:5,gemini-2.5-flash:20:5"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    groq_daily_budget: int = 900
    groq_min_interval: float = 2.5
    log_level: str = "INFO"


def _get(name: str, default, cast):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return cast(raw)


def load_config() -> Config:
    return Config(
        db_path=_get("DB_PATH", "data/wallapop.db", str),
        backup_dir=_get("BACKUP_DIR", "data/backups", str),
        backup_keep=_get("BACKUP_KEEP", 7, int),
        request_delay_min=_get("REQUEST_DELAY_MIN", 2.0, float),
        request_delay_max=_get("REQUEST_DELAY_MAX", 4.0, float),
        max_pages=_get("MAX_PAGES", 100, int),
        detail_budget_per_cycle=_get("DETAIL_BUDGET_PER_CYCLE", 20, int),
        default_interval_minutes=_get("DEFAULT_INTERVAL_MINUTES", 5, int),
        full_sweep_hour=_get("FULL_SWEEP_HOUR", 7, int),
        confirm_margin=_get("CONFIRM_MARGIN", 10, int),
        ai_budget_per_cycle=_get("AI_BUDGET_PER_CYCLE", 10, int),
        ai_backlog_alert=_get("AI_BACKLOG_ALERT", 50, int),
        block_alert_minutes=_get("BLOCK_ALERT_MINUTES", 30, int),
        gemini_api_key=_get("GEMINI_API_KEY", "", str),
        gemini_analyze_models=_get(
            "GEMINI_ANALYZE_MODELS",
            "gemini-3.1-flash-lite:500:15,gemma-4-31b-it:14400:30", str),
        gemini_confirm_models=_get(
            "GEMINI_CONFIRM_MODELS",
            "gemini-3.5-flash:20:5,gemini-2.5-flash:20:5", str),
        groq_api_key=_get("GROQ_API_KEY", "", str),
        groq_model=_get("GROQ_MODEL", "llama-3.3-70b-versatile", str),
        groq_daily_budget=_get("GROQ_DAILY_BUDGET", 900, int),
        groq_min_interval=_get("GROQ_MIN_INTERVAL", 2.5, float),
        log_level=_get("LOG_LEVEL", "INFO", str),
    )
