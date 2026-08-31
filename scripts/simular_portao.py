"""Portao de confianca, na linha de comando. So imprime; nao escreve nada.

    python -m scripts.simular_portao --db data/wallapop.db
    python -m scripts.simular_portao --db data/wallapop.db --historico

Rode contra uma COPIA do banco por higiene, embora o modulo so leia.
"""
from __future__ import annotations

import argparse

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.simulacao import resumo, revisar_historico, simular


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True, help="caminho do arquivo .db")
    ap.add_argument("--historico", action="store_true",
                    help="mede os alertas ja enviados contra a config de hoje")
    args = ap.parse_args()

    sf = sessionmaker(create_engine(f"sqlite:///{args.db}"))
    with sf() as s:
        if args.historico:
            linhas = revisar_historico(s)
            mortos = [l for l in linhas if not l.ainda_alertaria]
            print(f"{len(linhas)} alertas enviados; "
                  f"{len(mortos)} NAO sairiam com a configuracao de hoje\n")
            for l in mortos:
                print(f"  {l.price:>7.0f}EUR  {l.variant_key or '?':<28} "
                      f"score {l.score if l.score is not None else '-':>4}  "
                      f"{l.title[:50]}")
            return

        for _id, linhas in simular(s).items():
            if not linhas:
                continue
            alertaria = [l for l in linhas if l.alerta]
            print(f"\n=== {linhas[0].search_name} — {len(alertaria)} de "
                  f"{len(linhas)} anuncios alertariam ===")
            for l in alertaria:
                print(f"  {l.price:>7.0f}EUR  {l.variant_key or l.fallback_key or '?':<28} "
                      f"score {l.score if l.score is not None else '-':>4}  "
                      f"{l.motivo}")
                print(f"           {l.title[:70]}")
            print("  calados por motivo:")
            for motivo, n in sorted(resumo([l for l in linhas if not l.alerta]).items(),
                                    key=lambda kv: -kv[1]):
                print(f"    {n:>5}  {motivo}")


if __name__ == "__main__":
    main()
