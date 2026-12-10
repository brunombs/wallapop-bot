"""Every regex guard against real listings from the collection.

Each line of `fixtures/anuncios_reais.jsonl` is a real listing (no seller
contact), checked by hand:

- `dispara`: guards that must fire; all others must not;
- `sinais`: the profile's text signals (except lens type, informative only);
- `divergencias`: guards the code currently gets wrong, with the reason.
  `dispara` and `sinais` hold the right answer; when the regex is fixed the test
  fails so the mark gets removed;
- `modelo`: model key the profile extracts from text alone.

New patterns and new false positives go in as lines here.
"""

import json
from pathlib import Path

import pytest

from app.aparelho import bloqueio, camera_ou_face_id, vidro_trincado
from app.lixo import motivo_de_lixo
from app.products import get_profile
from app.products.base import texto_forte
from app.products.rayban import veto_de_oculos
from app.teclado import falha_de_teclado
from app.tela import problema_de_tela

CASOS = [
    json.loads(linha)
    for linha in (Path(__file__).parent / "fixtures" / "anuncios_reais.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
    if linha.strip()
]

TRAVAS = {
    "lixo": motivo_de_lixo,
    "tela": problema_de_tela,
    "teclado": falha_de_teclado,
    "bloqueio": bloqueio,
    "vidro": vidro_trincado,
    "camera": camera_ou_face_id,
    "oculos": veto_de_oculos,
}


def _sinais(caso) -> set[str]:
    perfil = get_profile(caso["perfil"])
    if perfil.text_flags is None:
        return set()
    texto = texto_forte(caso["titulo"], caso["descricao"]).lower()
    return {
        f
        for f in perfil.text_flags(texto)
        if not f.startswith("lente_") or f in ("lente_rayada", "lente_rota")
    }


@pytest.mark.parametrize(
    "caso", CASOS, ids=[f"{n:02d}-{c['perfil']}-{c['titulo'][:40]}" for n, c in enumerate(CASOS, 1)]
)
def test_travas_no_anuncio_real(caso):
    divergencias = caso.get("divergencias", {})
    assert set(caso["dispara"]) <= set(TRAVAS)
    assert set(divergencias) <= set(TRAVAS) | {"sinais"}

    errado = []
    for nome, trava in TRAVAS.items():
        if nome == "oculos" and caso["perfil"] != "rayban":
            continue
        disparou = trava(caso["titulo"], caso["descricao"])
        certo = bool(disparou) == (nome in caso["dispara"])
        if certo == (nome in divergencias):
            errado.append(f"{nome}: devolveu {disparou!r}")
    sinais = _sinais(caso)
    if (sinais == set(caso["sinais"])) == ("sinais" in divergencias):
        errado.append(f"sinais: devolveu {sorted(sinais)}")

    assert not errado, (
        "trava mudou (se o conserto foi de proposito, apague a divergencia): " + "; ".join(errado)
    )

    if "modelo" in caso:
        perfil = get_profile(caso["perfil"])
        efetivo, _ = perfil.corroborate(
            {}, texto_forte(caso["titulo"], caso["descricao"]).lower(), ""
        )
        assert perfil.build_keys(efetivo)[1] == caso["modelo"]
