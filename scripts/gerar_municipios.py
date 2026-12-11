"""Regenerate `app/data/municipios_es.csv` from the GeoNames dump for Spain.

Source: https://download.geonames.org/export/dump/ES.zip (CC BY 4.0).
Usage: python scripts/gerar_municipios.py path/to/ES.zip
"""

from __future__ import annotations

import csv
import io
import re
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

SAIDA = Path(__file__).resolve().parent.parent / "app" / "data" / "municipios_es.csv"
SEDES = ("PPLC", "PPLA", "PPLA2", "PPLA3")
_ARTIGO = re.compile(r"^(.+), (el|la|los|las|els|les|es|sa|ses|o|a|os|as|l')$", re.IGNORECASE)


def _nome(bruto: str) -> str:
    """ "Ejido, El" -> "El Ejido", in each language of a bilingual name."""
    partes = []
    for parte in bruto.split("/"):
        parte = " ".join(parte.split())
        if achado := _ARTIGO.match(parte):
            nome, artigo = achado.groups()
            artigo = artigo[0].upper() + artigo[1:]
            parte = f"{artigo}{'' if artigo.endswith(chr(39)) else ' '}{nome}"
        partes.append(parte)
    return " / ".join(partes)


def _provincia(bruto: str) -> str:
    if bruto == "Provincia da Coruña":
        return "A Coruña"
    sem_prefixo = re.sub(r"^(Provincia de|Província de|Province of) ", "", bruto)
    return sem_prefixo.removeprefix("Araba / ")


def _ponto_do_municipio(area: list[str], lugares: list[list[str]]) -> list[str]:
    """The town itself, not the middle of its territory, which can be far off."""
    sedes = [r for r in lugares if r[7] in SEDES]
    mesmo_nome = [r for r in lugares if r[1] == area[1]]
    candidatos = sedes or mesmo_nome or lugares
    return max(candidatos, key=lambda r: int(r[14] or 0), default=area)


def gerar(zip_do_geonames: str) -> list[tuple[str, str, str, str]]:
    with zipfile.ZipFile(zip_do_geonames) as z, z.open("ES.txt") as bruto:
        linhas = [x.rstrip("\n").split("\t") for x in io.TextIOWrapper(bruto, "utf-8")]
    # columns: 1 name, 4 lat, 5 lon, 6 class, 7 code, 10-12 admin1-3, 14 population
    provincias = {(r[10], r[11]): _provincia(r[1]) for r in linhas if r[7] == "ADM2"}
    lugares = defaultdict(list)
    for r in linhas:
        if r[6] == "P" and r[12]:
            lugares[r[12]].append(r)
    saida = []
    for area in (r for r in linhas if r[7] == "ADM3"):
        ponto = _ponto_do_municipio(area, lugares[area[12]])
        lat, lon = (f"{float(v):.4f}" for v in ponto[4:6])
        saida.append((_nome(area[1]), provincias[area[10], area[11]], lat, lon))
    return sorted(saida, key=lambda x: (x[1], x[0]))


def main(argv: list[str]) -> None:
    if len(argv) != 1:
        sys.exit(__doc__)
    municipios = gerar(argv[0])
    SAIDA.parent.mkdir(exist_ok=True)
    with SAIDA.open("w", encoding="utf-8", newline="") as arquivo:
        escritor = csv.writer(arquivo, lineterminator="\n")
        escritor.writerow(("nome", "provincia", "lat", "lon"))
        escritor.writerows(municipios)
    print(f"{len(municipios)} municipios em {SAIDA}")


if __name__ == "__main__":
    main(sys.argv[1:])
