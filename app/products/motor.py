"""Key engine for open-catalog profiles."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.products.canon import (
    Vocabulario,
    bruto,
    cortar_cauda,
    cortar_com_prioridade,
    tem_eco,
)

# Board makers sell the same GPU at similar prices, so for GPUs the chip vendor
# replaces the brand.
_GPU_CHIP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![a-z0-9])(?:rx|radeon)_?\d{3,4}(?![a-z0-9])"), "amd"),
    (re.compile(r"(?<![a-z0-9])(?:rtx|gtx|geforce)_?\d{3,4}(?![a-z0-9])"), "nvidia"),
    (re.compile(r"(?<![a-z0-9])arc_?a\d{3,4}(?![a-z0-9])"), "intel"),
)

# Memory token after vocabulary rules ("8 gb" -> "8gb", "1tb" -> "1024gb").
_MEMORIA_RX = re.compile(r"\d{1,5}gb")

# Not noise ("1tb sin lector" differs from "1tb con lector"), but meaningless
# without the token that follows.
_PREPOSICOES = ("con", "sin")


@dataclass(frozen=True)
class Motor:
    """What varies between open-catalog profiles."""

    # Key prefix ("gen_"): avoids cross-profile collisions; `_label` strips it.
    prefixo: str
    vocabulario: Vocabulario
    # Bundled items, barred from the variant. See `_limpar_variante`.
    acompanha: frozenset[str]
    # Column sizes in `app/models.py`. Postgres errors instead of truncating, which
    # would fail the whole extraction batch.
    max_fina: int = 80
    max_grossa: int = 60

    def bruto(self, texto: object) -> str:
        return bruto(texto)

    def canon(self, texto: object, ordenar: bool = False) -> str:
        return self.vocabulario.canon(texto, ordenar)

    def _cortar_grossa(self, marca_tokens: list[str], modelo_tokens: list[str]) -> str:
        return cortar_com_prioridade(
            self.prefixo.rstrip("_"), marca_tokens, modelo_tokens, self.max_grossa
        )

    def _chip_de_gpu(self, modelo: str) -> str | None:
        """Canonical model -> GPU chip vendor, or None if not a GPU."""
        for padrao, chip in _GPU_CHIP:
            if padrao.search(modelo):
                return chip
        return None

    def _resto_do_modelo(self, token: str, tokens_da_grossa: set[str]) -> bool:
        """Leftover number from the model name? ("3" in the variant of an "mx master 3s")."""
        if not token.isdigit():
            return False
        return any(t != token and t.startswith(token) for t in tokens_da_grossa)

    def _limpar_variante(self, variante: str, tokens_da_grossa: set[str]) -> str:
        """Variant without noise, then sorted. "con"/"sin" survive only with their next token."""
        tokens = variante.split("_")
        mantidos = [
            t not in tokens_da_grossa
            and t not in self.acompanha
            and not self._resto_do_modelo(t, tokens_da_grossa)
            for t in tokens
        ]
        for i, token in enumerate(tokens):
            if token in _PREPOSICOES and not any(mantidos[i + 1 : i + 2]):
                mantidos[i] = False
        return "_".join(sorted({t for t, ok in zip(tokens, mantidos, strict=True) if ok}))

    def build_keys(self, data: dict) -> tuple[str | None, str | None, list[str]]:
        """Extracted payload -> (fine key, coarse key, assumed specs)."""
        marca = self.canon(data.get("marca"))
        modelo = self.canon(data.get("modelo"))
        if not modelo:
            return None, None, []

        # First brand token only, so store or legal names do not split keys.
        chip = self._chip_de_gpu(modelo)
        memoria_do_modelo: list[str] = []
        if chip is not None:
            # The extracted brand is the board maker; use the chip vendor.
            marca = chip
            # Memory in the model would fragment the coarse key, so move it to the variant.
            memoria_do_modelo = [t for t in modelo.split("_") if _MEMORIA_RX.fullmatch(t)]
            if memoria_do_modelo:
                resto = [t for t in modelo.split("_") if not _MEMORIA_RX.fullmatch(t)]
                # Only if a model remains: a bare `gen_amd` would merge every AMD GPU.
                if resto:
                    modelo = "_".join(resto)
                else:
                    memoria_do_modelo = []
        marca_tokens = marca.split("_")[:1] if marca else []

        grossa = self._cortar_grossa(marca_tokens, modelo.split("_"))
        assumidas = ["variante"] if data.get("_variante_parcial") else []

        # Sort later: `_limpar_variante` needs the original adjacency for "con"/"sin".
        variante = self.canon(data.get("variante"), ordenar=False)
        # The variant must not repeat the coarse key: the AI sometimes returns the whole
        # key in this field, splitting one product into many tiny variants.
        if variante and self.prefixo.rstrip("_") in variante.split("_"):
            # It carries the profile prefix, so it is a copied key, possibly of another
            # variant. Drop it whole and fall back to the coarse level.
            variante = ""
        if variante:
            variante = self._limpar_variante(variante, set(grossa.split("_")))
        if memoria_do_modelo:
            variante = "_".join(
                sorted({*memoria_do_modelo, *(variante.split("_") if variante else [])})
            )
        if not variante:
            # No level above brand_model.
            return None, grossa, assumidas

        fina = cortar_cauda([*grossa.split("_"), *variante.split("_")], self.max_fina)
        if fina == grossa:
            # Truncation removed the whole variant, same as having none.
            return None, grossa, assumidas
        return fina, grossa, assumidas

    def label(self, vk: str | None) -> str:
        if not vk:
            return "sem chave"
        return vk.removeprefix(self.prefixo).replace("_", " ")

    def corroborate(self, data: dict, strong: str, weak: str) -> tuple[dict, dict]:
        """Keep only variant tokens backed by the seller's text; `weak` would be circular.

        Never record evidence under `chip`: it triggers the patient curve in `app/ai/score.py`.
        """
        eff = dict(data)
        ev: dict = {}
        # Unsorted: `build_keys` needs the original order for "con"/"sin", otherwise a
        # partial echo and a full one give different keys.
        variante = self.canon(data.get("variante"), ordenar=False)
        if not variante:
            return eff, ev

        texto = self.canon(strong)
        pedacos = variante.split("_")
        com_eco = [tk for tk in pedacos if tem_eco(tk, texto)]
        if len(com_eco) == len(pedacos):
            ev["variante"] = "text"
            return eff, ev

        eff["variante"] = "_".join(com_eco)
        # Private marker read by `build_keys`; `derive` does not persist it.
        eff["_variante_parcial"] = True
        if com_eco:
            ev["variante"] = "text_parcial"
        else:
            ev["variante"] = "none"
            # A fully invented variant lowers confidence, which scales the score.
            ev["confidence_cap"] = 0.5
        return eff, ev
