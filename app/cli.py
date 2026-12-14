"""Maintenance commands: `python -m app.cli redefinir-senha`."""

from __future__ import annotations

import argparse
import getpass
import sys

from app import auth
from app.config import load_config
from app.db import make_engine, make_session_factory
from app.migrate import run_migrations


def redefinir_senha() -> int:
    cfg = load_config()
    engine = make_engine(cfg.db_path)
    run_migrations(engine, cfg.backup_dir)
    with make_session_factory(engine)() as s:
        linha = auth.dono(s)
        if linha is None:
            print("Ainda não há conta: abra /setup/conta no painel.")
            return 1
        senha = getpass.getpass(f"Nova senha de '{linha.usuario}': ")
        if len(senha) < auth.SENHA_MINIMA:
            print(f"A senha precisa de pelo menos {auth.SENHA_MINIMA} caracteres.")
            return 1
        if getpass.getpass("Repita a senha: ") != senha:
            print("As duas senhas são diferentes.")
            return 1
        auth.trocar_senha(s, senha)
    print("Senha trocada. As sessões abertas foram encerradas.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    parser.add_argument("comando", choices=["redefinir-senha"])
    parser.parse_args(argv)
    return redefinir_senha()


if __name__ == "__main__":
    sys.exit(main())
