"""Text normalization and key building shared by the product profiles."""

from __future__ import annotations

import re
import unicodedata


def bruto(texto: object) -> str:
    """Free text to `_`-separated tokens, no accents or punctuation, no synonyms."""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", t)).strip("_")


def para_inteiro(valor) -> int | None:
    """Defensive coercion: the LLM sometimes returns numbers as strings."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        return int(float(valor))
    except (ValueError, TypeError, OverflowError):
        return None


def texto_comparavel(valor: str | None) -> str:
    """Comparable listing text, space separated. NFKD turns the ordinal "2ª" into "2a"."""
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def compilar_sinonimos(sinonimos: dict[str, str]) -> re.Pattern[str]:
    """Alternation, longest key first, with "not a letter or digit" boundaries."""
    return re.compile(
        r"(?<![a-z0-9])("
        + "|".join(re.escape(k) for k in sorted(sinonimos, key=len, reverse=True))
        + r")(?![a-z0-9])"
    )


def tem_eco(token: str, texto_canon: str) -> bool:
    """Whole-token match, so "256gb" does not match inside "1256gb"."""
    return f"_{token}_" in f"_{texto_canon}_"


# Both Portuguese and Spanish negations, since the AI may answer in either.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Max distance between a catalog mention and a denial for it to refer to the mention.
_PERTO_NEGACAO = 40


def negado_perto(texto: str, inicio: int, fim: int, perto: int = _PERTO_NEGACAO) -> bool:
    """True when any model-denial phrase sits within `perto` chars of `[inicio, fim]`."""
    return any(
        min(abs(inicio - neg.end()), abs(neg.start() - fim)) <= perto
        for neg in _NEGACAO_DE_MODELO_RX.finditer(texto)
    )


class Vocabulario:
    """Synonyms, rules and noise words of one profile."""

    def __init__(
        self,
        sinonimos: dict[str, str],
        regras: tuple,
        ruido: frozenset[str],
    ) -> None:
        self.sinonimos = dict(sinonimos)
        self.regras = tuple(regras)
        self.ruido = frozenset(ruido)
        self.sin_rx = compilar_sinonimos(self.sinonimos)

    def _aplicar_sinonimos(self, texto: str) -> str:
        """Apply synonyms up to a fixed point, with a cap against cycles."""
        t = texto
        for _ in range(3):
            trocado = self.sin_rx.sub(lambda m: self.sinonimos[m.group(1)], t)
            if trocado == t:
                break
            t = trocado
        return t

    def canon(self, texto: object, ordenar: bool = False, filtrar_ruido: bool = True) -> str:
        """Canonical form used in keys, not truncated.

        `ordenar` sorts tokens: only for configuration, never for the identity ("air 5").
        """
        t = bruto(texto)
        if not t:
            return ""
        # Synonyms run to a fixed point because one replacement can create the spelling
        # another entry expects. The pass limit guards against cycles.
        t = self._aplicar_sinonimos(t)
        for rx, para in self.regras:
            t = rx.sub(para, t)
        tokens = [tk for tk in t.split("_") if tk and (not filtrar_ruido or tk not in self.ruido)]
        sem_ruido = "_".join(tokens)
        if filtrar_ruido and sem_ruido != t:
            # Removing noise can join words into a new synonym ("serie 1 ... f20").
            sem_ruido = self._aplicar_sinonimos(sem_ruido)
            for rx, para in self.regras:
                sem_ruido = rx.sub(para, sem_ruido)
            tokens = [tk for tk in sem_ruido.split("_") if tk and tk not in self.ruido]
        if ordenar:
            tokens = sorted(set(tokens))
        return "_".join(tokens)


def cortar_cauda(tokens: list[str], limite: int) -> str:
    """Join tokens within the limit, cutting from the tail. For the fine key only."""
    chave = "_".join(tokens)
    while len(chave) > limite and len(tokens) > 1:
        tokens = tokens[:-1]
        chave = "_".join(tokens)
    return chave[:limite].rstrip("_")


def cortar_com_prioridade(
    prefixo: str, cede_primeiro: list[str], protegido: list[str], limite: int
) -> str:
    """Build the coarse key. Context is cut first, then the middle of the identity.

    The last 2 identity tokens usually tell products apart (65 vs 85 inches).
    """
    prefixo_tokens = [prefixo]
    marca = list(cede_primeiro)
    modelo = list(protegido)

    def montar(modelo_atual: list[str]) -> str:
        return "_".join(prefixo_tokens + marca + modelo_atual)

    chave = montar(modelo)
    while len(chave) > limite and marca:
        marca = marca[:-1]
        chave = montar(modelo)

    # Keep the last 2 identity tokens when there are 3 or more; `meio` is the
    # disposable head, cut from the side nearest the tail.
    cauda_n = min(2, len(modelo) - 1) if len(modelo) >= 3 else len(modelo)
    cauda = modelo[len(modelo) - cauda_n :]
    meio = modelo[: len(modelo) - cauda_n]
    while len(chave) > limite and meio:
        meio = meio[:-1]
        chave = montar(meio + cauda)
    modelo = meio + cauda

    while len(chave) > limite and len(modelo) > 1:
        # Still too long: drop tail tokens one at a time, keeping at least one.
        modelo = modelo[1:]
        chave = montar(modelo)

    if len(chave) > limite:
        # A truncated token still tells products apart; a bare prefix would not.
        base = "_".join(prefixo_tokens + marca)
        espaco = max(limite - len(base) - 1, 1)
        chave = (base + "_" + modelo[0][:espaco]).rstrip("_")
    return chave
