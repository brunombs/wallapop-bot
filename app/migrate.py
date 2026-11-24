"""Migracoes. Banco pre-Alembic (create_all puro) e carimbado, nunca recriado."""
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

BASELINE = "001"
HEAD = "head"
PRE_MIGRATION_BACKUP_KEEP = 3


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


def _verify_backup(path: Path) -> None:
    with closing(sqlite3.connect(path)) as con:
        result = con.execute("PRAGMA quick_check").fetchone()
    if result != ("ok",):
        raise RuntimeError(f"Backup SQLite invalido: {path}")


def create_pre_migration_backup(db_path: str, backup_dir: str) -> Path:
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    token = uuid4().hex
    temporary = directory / f".pre-migration-{token}.tmp"
    final = directory / f"pre-migration-wallapop-{stamp}-{token}.db"
    try:
        # `closing`, e nao o `with` da conexao: o do sqlite3 so faz commit e
        # deixa a conexao aberta. O banco de producao e WAL e a copia herda o
        # modo; aberta, ela mantinha `.tmp-wal`/`.tmp-shm` ao lado e eles
        # sobravam na pasta depois do rename. Voltar a copia para DELETE
        # (checkpoint e apaga os dois) faz do backup um arquivo so.
        with closing(sqlite3.connect(db_path)) as source, \
                closing(sqlite3.connect(temporary)) as target:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
        _verify_backup(temporary)
        os.replace(temporary, final)
        backups = sorted(directory.glob("pre-migration-wallapop-*.db"))
        for old in backups[:-PRE_MIGRATION_BACKUP_KEEP]:
            old.unlink()
        return final
    except Exception:
        for resto in (temporary, Path(f"{temporary}-wal"),
                      Path(f"{temporary}-shm")):
            resto.unlink(missing_ok=True)
        raise


def run_migrations(engine: Engine,
                   backup_dir: str | None = None) -> Path | None:
    cfg = _cfg(engine)
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    scripts = ScriptDirectory.from_config(cfg)
    head = scripts.get_current_head()
    if current is not None:
        try:
            scripts.get_revision(current)
        except CommandError as exc:
            # Uma imagem antiga diante de um banco mais novo nao tem migracao
            # alguma a executar. Falhar antes do backup evita copiar o banco
            # inteiro a cada reinicio automatico do container.
            raise RuntimeError(
                "Banco usa revisao Alembic desconhecida por esta versao "
                f"do aplicativo: {current}"
            ) from exc
    insp = inspect(engine)
    has_schema = insp.has_table("searches")
    backup = None
    if has_schema and current != head:
        db_path = engine.url.database
        if not db_path:
            raise RuntimeError("Caminho do banco SQLite indisponivel")
        destination = backup_dir or str(Path(db_path).parent / "backups")
        backup = create_pre_migration_backup(db_path, destination)

    try:
        if not insp.has_table("alembic_version") and has_schema:
            command.stamp(cfg, _carimbo_do_banco_sem_versao(insp))
        command.upgrade(cfg, HEAD)
    except Exception as exc:
        if backup is not None:
            raise RuntimeError(
                f"Migracao interrompida; backup preservado em {backup}"
            ) from exc
        raise
    return backup
