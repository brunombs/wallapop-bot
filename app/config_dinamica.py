"""Effective configuration: values saved from the panel override the env.

Only fields that are safe to change at runtime belong here. Infrastructure
fields (`db_path`, `backup_dir`, `log_level`) are read before the database
exists, so they stay env only.
"""

from __future__ import annotations

import logging
import os
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Config, limitar_backup, load_config
from app.models import Setting

log = logging.getLogger(__name__)

# Config field -> (settings key, converter)
CAMPOS_NO_BANCO: dict[str, tuple[str, type]] = {
    "gemini_api_key": ("gemini_api_key", str),
    "gemini_analyze_models": ("gemini_analyze_models", str),
    "centro_nome": ("centro_nome", str),
    "center_lat": ("center_lat", str),
    "center_lon": ("center_lon", str),
    # `piso_retencao_dias` is left out on purpose: it guards `ref_window_days`.
    "teto_banco_mb": ("teto_banco_mb", int),
    "alerta_banco_mb": ("alerta_banco_mb", int),
    "retencao_dias": ("retencao_dias", int),
    "poda_payload_dias": ("poda_payload_dias", int),
    # Read when the Wallapop client is built, so a change needs a restart.
    "wallapop_proxy": ("wallapop_proxy", str),
    "backup_keep": ("backup_keep", int),
    "backup_intervalo_horas": ("backup_intervalo_horas", int),
}

# `telegram_token` and `error_chat_id` also live in `settings`, but
# `app/telegram.py` reads them directly on each send.

# Changing any of these requires rebuilding the worker's provider pool.
CAMPOS_DE_IA = (
    "gemini_api_key",
    "gemini_analyze_models",
)

# Env variable per field, used to show where each value comes from.
ENV_DE_CAMPO: dict[str, str] = {
    "gemini_api_key": "GEMINI_API_KEY",
    "gemini_analyze_models": "GEMINI_ANALYZE_MODELS",
    "centro_nome": "CENTRO_NOME",
    "center_lat": "CENTER_LAT",
    "center_lon": "CENTER_LON",
    "teto_banco_mb": "TETO_BANCO_MB",
    "alerta_banco_mb": "ALERTA_BANCO_MB",
    "retencao_dias": "RETENCAO_DIAS",
    "poda_payload_dias": "PODA_PAYLOAD_DIAS",
    "wallapop_proxy": "WALLAPOP_PROXY",
    "backup_keep": "BACKUP_KEEP",
    "backup_intervalo_horas": "BACKUP_INTERVALO_HORAS",
}


def chave_de(campo: str) -> str:
    return CAMPOS_NO_BANCO[campo][0]


def valores_no_banco(session: Session) -> dict[str, str]:
    """Non-empty fields saved from the panel, in a single query."""
    chaves = [chave for chave, _conv in CAMPOS_NO_BANCO.values()]
    linhas = session.execute(
        select(Setting.key, Setting.value).where(Setting.key.in_(chaves))
    ).all()
    por_chave = {k: v.strip() for k, v in linhas if v and v.strip()}
    return {
        campo: por_chave[chave]
        for campo, (chave, _conv) in CAMPOS_NO_BANCO.items()
        if chave in por_chave
    }


def config_efetiva(session: Session, cfg: Config | None = None) -> Config:
    """The env `Config` with the database values on top."""
    cfg = cfg or load_config()
    guardados = valores_no_banco(session)
    mudancas: dict[str, object] = {}
    for campo, bruto in guardados.items():
        conversor = CAMPOS_NO_BANCO[campo][1]
        try:
            mudancas[campo] = conversor(bruto)
        except (TypeError, ValueError):
            # A bad stored value falls back to the env instead of failing.
            log.warning(
                "config: valor invalido em settings.%s (%r), usando o do .env",
                chave_de(campo),
                bruto,
            )
    return limitar_backup(replace(cfg, **mudancas) if mudancas else cfg)


def cfg_do_cliente(sf, cfg: Config) -> Config:
    """Config for a Wallapop client, so a proxy saved in the database counts."""
    with sf() as s:
        return config_efetiva(s, cfg)


def origens(session: Session, cfg: Config | None = None) -> dict[str, str | None]:
    """Source of each field: "painel", "env", "padrao" or None.

    Reads `os.environ` directly, since a filled `Config` field may just be the
    code default.
    """
    guardados = valores_no_banco(session)
    efetiva = config_efetiva(session, cfg)
    out: dict[str, str | None] = {}
    for campo in CAMPOS_NO_BANCO:
        if campo in guardados:
            out[campo] = "painel"
        elif (os.environ.get(ENV_DE_CAMPO[campo]) or "").strip():
            out[campo] = "env"
        elif str(getattr(efetiva, campo, "") or "").strip():
            out[campo] = "padrao"
        else:
            out[campo] = None
    return out


def assinatura_de_config(cfg: Config) -> tuple:
    """Snapshot of the AI fields of a `Config`."""
    return tuple(getattr(cfg, campo) for campo in CAMPOS_DE_IA)
