"""Migracoes. Banco pre-Alembic (create_all puro) e carimbado, nunca recriado."""
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import inspect

BASELINE = "001"


def _cfg(engine) -> AlembicConfig:
    root = Path(__file__).resolve().parent.parent
    cfg = AlembicConfig(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.attributes["engine"] = engine
    return cfg


def run_migrations(engine) -> None:
    cfg = _cfg(engine)
    insp = inspect(engine)
    if not insp.has_table("alembic_version") and insp.has_table("searches"):
        command.stamp(cfg, BASELINE)
    command.upgrade(cfg, "head")
