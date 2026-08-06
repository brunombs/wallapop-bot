"""Migracoes. Banco pre-Alembic (create_all puro) e carimbado, nunca recriado."""
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import inspect

BASELINE = "001"
HEAD = "head"


def _cfg(engine) -> AlembicConfig:
    root = Path(__file__).resolve().parent.parent
    cfg = AlembicConfig(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.attributes["engine"] = engine
    return cfg


def _carimbo_do_banco_sem_versao(insp) -> str:
    """Revisao que descreve um banco pre-Alembic (criado por create_all puro).

    O banco da VPS nasceu do create_all da versao que rodava la, e aquela
    versao ainda tinha listings.search_id: e o schema da 002, entao carimbar
    a baseline e deixar as revisoes seguintes rodarem esta certo. Um banco
    criado pelo create_all de hoje ja e o da N:N (sem search_id, com
    listing_searches); carimbar 001 nele mandaria a 003 recriar o que ja
    existe, entao ele e carimbado direto no topo.
    """
    if not insp.has_table("listings"):
        return BASELINE
    colunas = {c["name"] for c in insp.get_columns("listings")}
    return BASELINE if "search_id" in colunas else HEAD


def run_migrations(engine) -> None:
    cfg = _cfg(engine)
    insp = inspect(engine)
    if not insp.has_table("alembic_version") and insp.has_table("searches"):
        command.stamp(cfg, _carimbo_do_banco_sem_versao(insp))
    command.upgrade(cfg, HEAD)
