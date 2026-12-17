"""Daily backup: verification, retention and the hour it runs."""

import os
from datetime import datetime
from pathlib import Path

import pytest

from app.db import MADRID
from app.migrate import create_pre_migration_backup
from app.worker import run_backup
from tests.factories import make_worker


def test_run_backup_cria_e_poda(cfg, sf):
    for i in range(9):
        Path(cfg.backup_dir).mkdir(parents=True, exist_ok=True)
        (Path(cfg.backup_dir) / f"wallapop-2026-01-0{i}.db").write_text("x")
    dest = run_backup(cfg.db_path, cfg.backup_dir, keep=7)
    assert dest.exists()
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"))
    assert len(backups) == 7


def test_backup_pre_migracao_nao_entra_na_retencao_diaria(cfg, sf):
    backup_dir = Path(cfg.backup_dir)
    pre_migracao = create_pre_migration_backup(cfg.db_path, cfg.backup_dir)
    diarios_antigos = [
        backup_dir / "wallapop-2026-01-01.db",
        backup_dir / "wallapop-2026-01-02.db",
    ]
    for diario in diarios_antigos:
        diario.write_text("backup diario")

    atual = run_backup(cfg.db_path, cfg.backup_dir, keep=2)

    assert pre_migracao.exists()
    assert set(backup_dir.glob("wallapop-*.db")) == {
        diarios_antigos[-1],
        atual,
    }


def test_run_backup_preserva_anterior_e_retencao_se_copia_falha(cfg, sf, monkeypatch):
    import app.worker as worker_mod

    backup_dir = Path(cfg.backup_dir)
    backup_dir.mkdir(parents=True)
    anterior = backup_dir / f"wallapop-{worker_mod.today_madrid()}.db"
    antigo = backup_dir / "wallapop-2026-01-01.db"
    anterior.write_text("backup anterior")
    antigo.write_text("backup antigo")

    class _ConexaoQueFalha:
        def execute(self, _sql, params):
            Path(params[0]).write_text("copia incompleta")
            raise OSError("disco cheio")

        def close(self):
            pass

    monkeypatch.setattr(worker_mod.sqlite3, "connect", lambda _path: _ConexaoQueFalha())

    with pytest.raises(OSError, match="disco cheio"):
        run_backup(cfg.db_path, cfg.backup_dir, keep=1)

    assert anterior.read_text() == "backup anterior"
    assert antigo.read_text() == "backup antigo"
    assert not list(backup_dir.glob(".*.tmp"))


def test_run_backup_verifica_temporario_antes_de_trocar_e_podar(cfg, sf, monkeypatch):
    import app.worker as worker_mod

    backup_dir = Path(cfg.backup_dir)
    backup_dir.mkdir(parents=True)
    antigo = backup_dir / "wallapop-2026-01-01.db"
    antigo.write_text("backup antigo")
    destino = backup_dir / f"wallapop-{worker_mod.today_madrid()}.db"
    eventos = []

    class _ResultadoQuickCheck:
        def fetchone(self):
            return ("ok",)

    class _Conexao:
        def __init__(self, path):
            self.path = Path(path)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, sql, params=None):
            if sql == "PRAGMA quick_check":
                eventos.append(("quick_check", self.path))
                return _ResultadoQuickCheck()
            caminho = Path(params[0])
            eventos.append(("vacuum", caminho))
            caminho.write_text("backup novo")

        def close(self):
            pass

    monkeypatch.setattr(worker_mod.sqlite3, "connect", lambda path: _Conexao(path))
    replace_real = os.replace

    def _replace_depois_da_verificacao(origem, alvo):
        eventos.append(("replace", Path(origem), Path(alvo), antigo.exists()))
        replace_real(origem, alvo)

    monkeypatch.setattr(worker_mod.os, "replace", _replace_depois_da_verificacao)

    criado = run_backup(cfg.db_path, cfg.backup_dir, keep=1)

    caminho_temporario = eventos[0][1]
    assert eventos == [
        ("vacuum", caminho_temporario),
        ("quick_check", caminho_temporario),
        ("replace", caminho_temporario, destino, True),
    ]
    assert caminho_temporario.parent == destino.parent
    assert caminho_temporario != destino
    assert criado == destino
    assert destino.read_text() == "backup novo"
    assert not antigo.exists()


def _relogio_de_madri(monkeypatch, hora: int) -> None:
    agora = datetime(2026, 12, 9, hora, 0, tzinfo=MADRID)
    monkeypatch.setattr("app.worker.now_madrid", lambda: agora)
    monkeypatch.setattr("app.worker.today_madrid", lambda: agora.strftime("%Y-%m-%d"))


def test_backup_diario_uma_vez(sf, cfg, monkeypatch):
    _relogio_de_madri(monkeypatch, 10)
    worker, _t = make_worker(sf, cfg)
    worker.loop_once()
    worker.loop_once()

    assert len(list(Path(cfg.backup_dir).glob("wallapop-*.db"))) == 1


def test_backup_espera_a_hora_do_backup(sf, cfg, monkeypatch):
    _relogio_de_madri(monkeypatch, 2)
    worker, _t = make_worker(sf, cfg)
    worker.loop_once()

    assert list(Path(cfg.backup_dir).glob("wallapop-*.db")) == []


def test_backup_novo_nunca_e_podado_mesmo_ordenando_antes_dos_outros(cfg, sf):
    backup_dir = Path(cfg.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    hoje = datetime.now(MADRID).strftime("%Y-%m-%d")
    for hora in ("0000", "0600", "1200"):
        (backup_dir / f"wallapop-{hoje}T{hora}.db").write_text("x")
    dest = run_backup(cfg.db_path, cfg.backup_dir, keep=3, com_hora=True)
    assert dest.exists()
    assert len(list(backup_dir.glob("wallapop-*.db"))) == 3


def test_poda_ordena_pelo_momento_e_mantem_os_nomes_antigos(cfg, sf):
    backup_dir = Path(cfg.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    for nome in (
        "wallapop-2026-01-01.db",
        "wallapop-2026-01-02T0600.db",
        "wallapop-2026-01-02.db",
        "wallapop-2026-01-03.db",
    ):
        (backup_dir / nome).write_text("x")
    dest = run_backup(cfg.db_path, cfg.backup_dir, keep=3)
    restantes = {p.name for p in backup_dir.glob("wallapop-*.db")}
    assert restantes == {"wallapop-2026-01-02T0600.db", "wallapop-2026-01-03.db", dest.name}


def test_dois_backups_no_mesmo_minuto_nao_se_sobrescrevem(cfg, sf):
    primeiro = run_backup(cfg.db_path, cfg.backup_dir, keep=10, com_hora=True)
    segundo = run_backup(cfg.db_path, cfg.backup_dir, keep=10, com_hora=True)
    terceiro = run_backup(cfg.db_path, cfg.backup_dir, keep=10, com_hora=True)
    assert len({primeiro, segundo, terceiro}) == 3
    assert all(p.exists() for p in (primeiro, segundo, terceiro))
