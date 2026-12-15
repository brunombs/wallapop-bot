"""Alert gate: does this listing matter to this search? Pure, no database."""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase

from app.aparelho import (
    PERFIS_APPLE,
    bloqueio,
    camera_ou_face_id,
    titulo_contradiz_modelo,
    vidro_sem_lado,
    vidro_trincado,
)
from app.filtros_busca import filtros_efetivos
from app.golpe import contato_externo, idioma_estrangeiro
from app.i18n import N_
from app.lixo import motivo_de_lixo
from app.preferencias import avaliar
from app.products.rayban import veto_de_oculos
from app.teclado import falha_de_teclado
from app.tela import PERFIS_COM_TELA, problema_de_tela

# Reasons are constants because `app/simulacao.py` groups by them.
MOTIVO_FORA_DA_VARIANTE = N_("variante fora da lista da busca")
MOTIVO_SUCATA = N_("sucata: score 0")
MOTIVO_SEM_PRECO = N_("anuncio sem preco utilizavel")
MOTIVO_TELA = N_("tela trincada, com defeito ou trocada")
MOTIVO_LIXO = N_("pecas, conserto, so foto ou procura")
MOTIVO_VIDRO = N_("vidro trincado sem dizer o lado (iPhone)")
MOTIVO_CAMERA = N_("Face ID ou camera com defeito (iPhone)")
MOTIVO_TRASEIRA_ABAIXO = N_("traseira trincada, abaixo do teto reduzido")
MOTIVO_TRASEIRA_BANDA = N_("traseira trincada, na banda reduzida")
MOTIVO_TRASEIRA_ACIMA = N_("traseira trincada, acima do teto reduzido")
MOTIVO_TRASEIRA_BLOQUEADA = N_("traseira trincada (bloqueada na busca)")
MOTIVO_BATERIA_TROCADA = N_("bateria trocada nao original")
MOTIVO_BATERIA_BAIXA = N_("saude da bateria abaixo do minimo da busca")
MOTIVO_GOLPE = N_("preco de golpe: menos da metade da mediana (iPhone caro)")
MOTIVO_CONTATO_EXTERNO = N_("contato fora da plataforma (WhatsApp ou telefone)")
MOTIVO_IDIOMA_ESTRANGEIRO = N_("anuncio em outro idioma (nao espanhol)")
MOTIVO_BLOQUEIO = N_("iCloud, operadora, IMEI ou MDM bloqueado")
MOTIVO_TECLADO = N_("MacBook com teclado, trackpad ou Touch ID com falha")
MOTIVO_OCULOS = N_("Ray-Ban Meta sem estojo, com lente, haste ou funcao com defeito")
MOTIVO_ABAIXO_DO_PISO = N_("preco simbolico: abaixo de 10% do teto")
MOTIVO_SEM_DADOS = N_("sem busca, anuncio ou analise")
MOTIVO_DESCARTADO = N_("descartado pelas regras da busca")
MOTIVO_SEM_TETO_ACIMA = N_("sem teto: score no limiar ou acima")
MOTIVO_SEM_TETO_ABAIXO = N_("sem teto: score abaixo do limiar")
MOTIVO_ABAIXO_DO_TETO = N_("preco abaixo do teto")
MOTIVO_BANDA_OK = N_("na banda de negociacao, score confirmou")
MOTIVO_BANDA_NAO = N_("na banda de negociacao, score nao confirmou")
MOTIVO_BANDA_SEM_NOTA = N_("na banda de negociacao, sem mediana para dar nota")
MOTIVO_ACIMA_DA_BANDA = N_("preco acima do teto mais a margem")


# Below this fraction of the ceiling the price is symbolic ("1 EUR, message me").
PISO_DO_TETO = 0.10

# A cracked iPhone back lowers the ceiling 10% and halves the margin.
DESCONTO_TRASEIRA = 0.10

# Scam: iPhone with median >= 400 EUR priced 45%+ below it. Cheaper models are
# excluded, where a low price may just be a quick sale.
GOLPE_DESCONTO = 0.45
GOLPE_MEDIANA_MINIMA = 400


_BATERIA_TROCADA_RX = re.compile(
    r"bater[íi]a\s+(?:reci[ée]n\s+)?(?:cambiad|sustituid|reemplazad|no\s+original"
    r"|gen[ée]ric|compatib|nueva\s+compatib)"
    r"|aviso\s+de\s+pieza\s+desconocida[^.\n]{0,25}bater[íi]a"
)


def _extraido(analysis) -> dict:
    try:
        dados = json.loads(analysis.extracted or "{}")
    except (AttributeError, TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _bateria_trocada(ext: dict, textos: tuple) -> bool:
    if ext.get("bateria_trocada") is True:
        return True
    if "bateria_cambiada" in (ext.get("flags") or ()):
        return True
    return any(_BATERIA_TROCADA_RX.search((t or "").lower()) for t in textos)


def traseira_trincada(search, listing, analysis) -> str | None:
    if listing is None or analysis is None:
        return None
    perfil = analysis.profile_key or getattr(search, "profile_key", None)
    if perfil != "iphone":
        return None
    ext = _extraido(analysis)
    if ext.get("traseira_trincada") is True:
        return "traseira_trincada"
    return vidro_trincado(listing.title, listing.description, *_defeitos_extraidos(analysis))


def teto_e_margem(search, listing, analysis) -> tuple[float | None, float]:
    """(ceiling, margin %) for this listing, discounted when the back is cracked."""
    teto = search.teto_eur
    margem = search.margem_pct if search.margem_pct is not None else 0
    if teto is not None and traseira_trincada(search, listing, analysis):
        return teto * (1 - DESCONTO_TRASEIRA), margem / 2
    return teto, margem


def _defeitos_extraidos(analysis) -> list[str]:
    """`defects` the LLM copied verbatim from the listing."""
    try:
        defeitos = json.loads(analysis.extracted or "{}").get("defects")
    except (AttributeError, TypeError, ValueError):
        return []
    if not isinstance(defeitos, list):
        return []
    return [d for d in defeitos if isinstance(d, str)]


def padroes_de_variante(texto: str | None) -> tuple[list[str], list[str]]:
    """Comma or newline patterns -> (positive, negative); `!` negates."""
    positivos: list[str] = []
    negativos: list[str] = []
    for pedaco in (texto or "").replace("\n", ",").split(","):
        p = pedaco.strip().lower()
        if not p:
            continue
        if p.startswith("!"):
            resto = p[1:].strip()
            if resto:
                negativos.append(resto)
        else:
            positivos.append(p)
    return positivos, negativos


def casa_variante(texto: str | None, variant_key, fallback_key) -> bool:
    """Whether the variant matches the search's list (empty accepts all).

    Falls back to `fallback_key`; with a list, a listing without keys is rejected.
    """
    positivos, negativos = padroes_de_variante(texto)
    if not positivos and not negativos:
        return True
    chave = variant_key if variant_key is not None else fallback_key
    if not chave:
        return False
    chave = str(chave).lower()
    # Negatives always win, so "the whole family except these" needs no enumeration.
    if any(fnmatchcase(chave, n) for n in negativos):
        return False
    if not positivos:
        return True  # exclusions only: accept the rest
    return any(fnmatchcase(chave, p) for p in positivos)


def _motivo_do_aparelho(search, perfil, listing, ext, defeitos, traseira, filtros) -> str | None:
    """Declared damage or lock that rules the device out at any price."""
    textos = (listing.title, listing.description, *defeitos)
    tela_ia = ext.get("tela")

    # A damaged or replaced front screen is blocked unless disabled per search.
    if perfil in PERFIS_COM_TELA and filtros["bloquear_tela"]:
        if tela_ia in ("danificada", "trocada_terceiros"):
            return MOTIVO_TELA
        if tela_ia != "trocada_apple" and problema_de_tela(*textos):
            return MOTIVO_TELA

    # iPhone: cracked glass without a side may be the screen. A declared cracked
    # back can be blocked outright or lower the ceiling (when a ceiling exists).
    if perfil == "iphone":
        if filtros["bloquear_tela"] and (
            ext.get("vidro_trincado_sem_lado") is True or vidro_sem_lado(*textos)
        ):
            return MOTIVO_VIDRO
        if traseira:
            if filtros["bloquear_traseira"]:
                return MOTIVO_TRASEIRA_BLOQUEADA
            if search.teto_eur is None:
                return MOTIVO_VIDRO

    if (
        perfil == "iphone"
        and filtros["bloquear_camera_face_id"]
        and (ext.get("camera_ou_face_id") is True or camera_ou_face_id(*textos))
    ):
        return MOTIVO_CAMERA

    # Apple devices locked to an account, carrier or MDM cannot be resold.
    if (
        perfil in PERFIS_APPLE
        and filtros["bloquear_bloqueio_apple"]
        and (ext.get("bloqueado") is True or bloqueio(*textos))
    ):
        return MOTIVO_BLOQUEIO

    if perfil == "iphone" and filtros["bloquear_bateria_trocada"] and _bateria_trocada(ext, textos):
        return MOTIVO_BATERIA_TROCADA

    bateria_min = filtros["bateria_min_pct"]
    if perfil == "iphone" and bateria_min is not None:
        saude = ext.get("battery_health_pct")
        if (
            isinstance(saude, (int, float))
            and not isinstance(saude, bool)
            and 0 < saude < bateria_min
        ):
            return MOTIVO_BATERIA_BAIXA

    # MacBook keyboard, trackpad and Touch ID are tied to the chassis or board:
    # no cheap repair.
    if (
        perfil == "macbook"
        and filtros["bloquear_teclado"]
        and (ext.get("teclado_com_falha") is True or falha_de_teclado(*textos))
    ):
        return MOTIVO_TECLADO

    if perfil == "rayban" and veto_de_oculos(*textos):
        return MOTIVO_OCULOS

    return None


def _motivo_da_variante(search, perfil, listing, analysis) -> str | None:
    if not casa_variante(search.variantes_permitidas, analysis.variant_key, analysis.fallback_key):
        return MOTIVO_FORA_DA_VARIANTE

    # iPhone: the model in the title beats the LLM, which sometimes misreads it.
    if (
        perfil == "iphone"
        and padroes_de_variante(search.variantes_permitidas)[0]
        and titulo_contradiz_modelo(listing.title, analysis.variant_key or analysis.fallback_key)
    ):
        return MOTIVO_FORA_DA_VARIANTE

    return None


def _preco_de_golpe(analysis) -> bool:
    return (
        analysis.ref_price is not None
        and analysis.ref_price >= GOLPE_MEDIANA_MINIMA
        and analysis.discount_pct is not None
        and analysis.discount_pct >= GOLPE_DESCONTO
    )


def _motivo_dos_numeros(search, perfil, listing, analysis, traseira) -> str | None:
    """Rejections based on score and price alone."""
    # score == 0 is a verdict on the device (scrap); score None means "no market
    # price known". They are handled differently.
    if analysis.score == 0:
        return MOTIVO_SUCATA

    if not listing.price or listing.price <= 0:
        return MOTIVO_SEM_PRECO

    if search.teto_eur is not None and listing.price < search.teto_eur * PISO_DO_TETO:
        return MOTIVO_ABAIXO_DO_PISO

    # A declared cracked back explains a low price, so it is not a scam.
    if perfil == "iphone" and not traseira and _preco_de_golpe(analysis):
        return MOTIVO_GOLPE

    return None


def _julgar_pelo_teto(search, listing, analysis, limiar_ok, traseira) -> tuple[bool, str]:
    teto, margem = teto_e_margem(search, listing, analysis)

    # Below the ceiling price alone decides, with no median needed.
    if listing.price <= teto:
        return True, (MOTIVO_TRASEIRA_ABAIXO if traseira else MOTIVO_ABAIXO_DO_TETO)

    # Negotiation band: below the median or a good score. Score alone would
    # reject the deepest discounts, where the curve drops.
    if listing.price <= teto * (1 + margem / 100):
        abaixo_da_mediana = analysis.discount_pct is not None and analysis.discount_pct > 0
        # Without a median there is nothing to judge by, so alert and let the
        # user decide; a missed deal is worse than an extra alert. Defective
        # items with unknown repair cost do not get this free pass.
        sem_mediana = analysis.score is None and analysis.discount_pct is None
        if sem_mediana and not traseira and analysis.condition != "defeito_leve":
            return True, MOTIVO_BANDA_SEM_NOTA
        if not (limiar_ok or abaixo_da_mediana):
            return False, MOTIVO_BANDA_NAO
        return True, MOTIVO_TRASEIRA_BANDA if traseira else MOTIVO_BANDA_OK

    return False, (MOTIVO_TRASEIRA_ACIMA if traseira else MOTIVO_ACIMA_DA_BANDA)


def explica_alvo(search, listing, analysis, centro=None) -> tuple[bool, str]:
    """Return (alert?, reason), so the rule is never duplicated."""
    if search is None or listing is None or analysis is None:
        return False, MOTIVO_SEM_DADOS

    # Per-search vetoes come first: below the ceiling, price alone decides later.
    regras = avaliar(search, listing, analysis, centro)
    if regras is not None and regras.vetos:
        return False, MOTIVO_DESCARTADO

    perfil = analysis.profile_key or search.profile_key
    ext = _extraido(analysis)
    defeitos = _defeitos_extraidos(analysis)
    traseira = traseira_trincada(search, listing, analysis)
    filtros = filtros_efetivos(search, perfil)

    # The order matters: the first reason found is the one reported.
    motivo = _motivo_do_aparelho(search, perfil, listing, ext, defeitos, traseira, filtros)
    if motivo is None and (
        ext.get("para_pecas") is True or motivo_de_lixo(listing.title, listing.description)
    ):
        motivo = MOTIVO_LIXO
    if (
        motivo is None
        and filtros["bloquear_contato_externo"]
        and (
            ext.get("contato_externo") is True
            or contato_externo(listing.title, listing.description)
        )
    ):
        motivo = MOTIVO_CONTATO_EXTERNO
    if (
        motivo is None
        and filtros["bloquear_outro_idioma"]
        and (
            ext.get("idioma") not in (None, "", "es")
            or idioma_estrangeiro(listing.title, listing.description)
        )
    ):
        motivo = MOTIVO_IDIOMA_ESTRANGEIRO
    motivo = (
        motivo
        or _motivo_da_variante(search, perfil, listing, analysis)
        or _motivo_dos_numeros(search, perfil, listing, analysis, traseira)
    )
    if motivo is not None:
        return False, motivo

    nota = analysis.score if regras is None else regras.nota(analysis.score)
    limiar_ok = nota is not None and nota >= search.min_score

    if search.teto_eur is None:
        return (True, MOTIVO_SEM_TETO_ACIMA) if limiar_ok else (False, MOTIVO_SEM_TETO_ABAIXO)

    return _julgar_pelo_teto(search, listing, analysis, limiar_ok, traseira)
