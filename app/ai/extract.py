"""Batch extraction and deterministic derivation of listing attributes.

Generic over product profiles. Several listings go in one call because quotas
count requests. The raw LLM payload is stored; derived columns are recomputed
by code on every rescore.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence

from sqlalchemy import func, select, union_all
from sqlalchemy.orm import Session

from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.config import Config
from app.db import utcnow
from app.i18n import N_
from app.models import Analysis, Listing
from app.products import ProductProfile, get_profile
from app.products.base import CONDITIONS, declarou_defeito, texto_forte

logger = logging.getLogger(__name__)

# Attempts before a listing leaves the queue, so a poison item cannot loop forever.
MAX_ATTEMPTS = 4

# Wait after the nth failure, in minutes. The first retry is immediate; the
# others are spread out so a short outage does not use up every attempt.
ESPERA_ENTRE_TENTATIVAS_MIN = {2: 1, 3: 30}

# Output cap: a looping model once produced tens of thousands of tokens.
_SAIDA_FIXA, _SAIDA_POR_ANUNCIO = 1024, 256

# Fields shared by every product, merged with the profile's `extra_fields`.
_COMMON_FIELDS = {
    # Ids are strings; an integer type makes the model truncate or null them.
    "id": {"type": "string"},
    "is_target": {"type": "boolean"},
    "condition": {"type": "string", "enum": CONDITIONS},
    "defects": {"type": "array", "items": {"type": "string"}},
    "inconsistencies": {"type": "array", "items": {"type": "string"}},
    "confidence": {"type": "number"},
    "contato_externo": {"type": "boolean"},
    "idioma": {"type": "string", "enum": ["es", "it", "en", "pt", "fr", "outro"]},
    "para_pecas": {"type": "boolean"},
}

_SYSTEM_PROMPT = "Voce responde exclusivamente com JSON valido, sem texto fora dele."

_COMMON_RULES = """\
- `condition`: julgue SO pelo que o vendedor ESCREVEU no titulo e na descricao. \
Nao ha menu de estado confiavel: o do Wallapop e declaracao de um clique, custa \
nada ao vendedor e ninguem confere, entao ele nao entra aqui. Texto que nao fala \
de conservacao = `unknown`, e `unknown` NAO e erro. \
"pecas" = vendido para pecas / nao funciona. \
`defects`: liste defeitos citados (pantalla rota, bateria degradada, no enciende...).
- `confidence` (0 a 1): quao confiavel e a identificacao do modelo/configuracao \
como um todo.
- Registre em `inconsistencies` apenas CONTRADICAO de verdade: duas fontes que \
nao podem estar certas ao mesmo tempo (titulo "1TB" e descricao "825GB"). Campo \
estruturado MENOS ESPECIFICO que o titulo NAO e divergencia: "PlayStation 5" no \
campo com "PlayStation 5 Slim" no titulo e o titulo REFINANDO o campo, e o certo e \
ficar calado. Nunca escreva aqui que voce conseguiu decidir entre as fontes: se voce \
decidiu, nao havia contradicao. Havendo contradicao real, reduza tambem a `confidence`.
- `contato_externo`: true somente se o vendedor pedir contato ou pagamento fora do Wallapop \
(numero de WhatsApp/telefone, Telegram, Bizum, site externo). Mencao normal a uso do aparelho \
("funciona WhatsApp") e false.
- `idioma`: idioma principal do texto do anuncio ("es", "it", "en", "pt", "fr" ou "outro").
- `para_pecas`: true se for vendido para pecas/despiece, nao ligar/nao funcionar, for so foto/caixa \
vazia, replica/clone ou anuncio de quem quer comprar ("compro/busco").
- NAO invente valores. Omita campos que nao conseguir determinar."""


def extraction_schema(profile: ProductProfile) -> dict:
    props = {**_COMMON_FIELDS, **profile.extra_fields}
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": props,
            "required": ["id", "is_target", "confidence"],
        },
    }


def sanitize_for_prompt(texto: str | None, limite: int = 700) -> str:
    """Neutralize untrusted seller text before it enters the prompt.

    A newline plus `### id=` could inject a block claiming another listing in
    the batch. The other half of the defense is `_index_by_id`.
    """
    limpo = " ".join((texto or "").split())
    limpo = limpo.replace("###", "#")
    return limpo[:limite] + "…" if len(limpo) > limite else limpo


def _cabeca_e_rabo(texto: str | None, limite: int) -> str:
    """Cut the middle of a long description: defects and battery % come at the end."""
    limpo = sanitize_for_prompt(texto, len(texto or ""))
    if len(limpo) <= limite:
        return limpo
    cabeca = limite * 5 // 7
    return f"{limpo[:cabeca]} … {limpo[-(limite - cabeca) :]}"


def _tri(valor: bool | None) -> str:
    """Shipping tri-state: None means unknown, not no."""
    if valor is None:
        return "desconocido"
    return "si" if valor else "no"


def _attrs(listing: Listing) -> dict:
    try:
        dados = json.loads(listing.attrs or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _valor_do_attr(valor) -> str:
    """Attribute text, flattening the API's `{"value", "title", "text"}` dict."""
    if isinstance(valor, dict):
        valor = valor.get("text") or valor.get("title") or valor.get("value")
    return "" if valor is None else str(valor)


# Neither reading of the condition menu goes into the prompt, see `_ad_block`.
_CAMPOS_DE_ESTADO = ("condition", "condition_value")
# Coordinates are prompt noise and a stray number could match a spec.
_CAMPOS_DE_COORDENADA = ("lat", "lon")


def _ad_block(listing: Listing, limite_descricao: int = 700) -> str:
    """Prompt block for one listing.

    The condition menu is left out: cheap models obeyed it over the text.
    """
    props = "; ".join(
        f"{sanitize_for_prompt(str(chave), 60)}={sanitize_for_prompt(_valor_do_attr(valor), 120)}"
        for chave, valor in _attrs(listing).items()
        if chave not in _CAMPOS_DE_ESTADO + _CAMPOS_DE_COORDENADA and _valor_do_attr(valor)
    )
    desc = _cabeca_e_rabo(listing.description, limite_descricao)
    return (
        f"### id={listing.id}\n"
        f"Titulo: {sanitize_for_prompt(listing.title, 200)}\n"
        f"Precio: {listing.price:.0f} EUR\n"
        f"Envio: {_tri(listing.shipping)}\n"
        f"Campos estruturados: {props or '(vacio)'}\n"
        f"Descripcion: {desc or '(sin descripcion)'}\n"
    )


def chaves_conhecidas(session: Session, profile_key: str) -> list[str]:
    """Most used fine and coarse keys of a profile.

    No time window, so a returning product finds its old key.
    """

    def por_nivel(coluna):
        return select(coluna.label("chave")).where(
            Analysis.profile_key == profile_key, coluna.is_not(None)
        )

    uniao = union_all(por_nivel(Analysis.variant_key), por_nivel(Analysis.fallback_key)).subquery()
    return list(
        session.execute(
            select(uniao.c.chave)
            .group_by(uniao.c.chave)
            .order_by(func.count().desc(), uniao.c.chave)
            .limit(40)
        )
        .scalars()
        .all()
    )


def blocos_do_lote(profile: ProductProfile, listings: Sequence[Listing]) -> str:
    """Profile prompt blocks triggered by this batch's titles, or ""."""
    if not profile.prompt_blocks:
        return ""
    titulos = "\n".join(sanitize_for_prompt(lst.title, 200) or "" for lst in listings).lower()
    ativos = [texto for gatilho, texto in profile.prompt_blocks if gatilho.search(titulos)]
    return "\n" + "\n".join(ativos) + "\n" if ativos else ""


def build_extraction_prompt(
    profile: ProductProfile, listings: list[Listing], chaves: Sequence[str] = ()
) -> str:
    afirmacao = ""
    if chaves:
        # Already canonicalized in app/products/canon.py; sanitize anyway.
        chaves_seguras = [sanitize_for_prompt(c, 80) for c in chaves]
        afirmacao = (
            "\nChaves de variante que este perfil JA produziu:\n"
            + ", ".join(chaves_seguras)
            + "\nSe o anuncio for um destes itens, descreva os atributos de modo "
            "a reproduzir EXATAMENTE a mesma chave, com a mesma grafia. So "
            "descreva de outro jeito se for realmente outro item.\n"
            "Esta lista e sugestao de grafia, nao autorizacao para forcar "
            "encaixe: so reutilize a chave quando o anuncio realmente bater com "
            "ela. Na duvida, descreva o que o anuncio diz e deixe nascer uma "
            "chave nova. Qualquer atributo que a chave carregue e que o anuncio "
            "contradiga (geracao, capacidade, tamanho, ano, versao) significa "
            "item diferente, e item diferente e chave nova.\n"
        )
    header = (
        f"Voce e um especialista em {profile.noun}s usados vendidos no Wallapop "
        f"(Espanha). Os anuncios estao em espanhol. Para CADA anuncio abaixo, "
        f"extraia os atributos em JSON (siga o schema).\n\n"
        f"Regras gerais:\n{_COMMON_RULES}\n\n"
        f"Regras especificas de {profile.noun}:\n{profile.prompt_rules}\n"
        f"{blocos_do_lote(profile, listings)}"
        f"{afirmacao}\n"
        f"Anuncios:\n"
    )
    return header + "\n".join(_ad_block(lst, profile.limite_descricao) for lst in listings)


# --- derivation ---------------------------------------------------------------


def payload(analysis: Analysis) -> dict:
    """`extracted` as a dict; malformed or empty becomes `{}`."""
    try:
        dados = json.loads(analysis.extracted or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _guardar(analysis: Analysis, dados: dict) -> None:
    analysis.extracted = json.dumps(dados, ensure_ascii=False)


# The prompt is Portuguese and listings Spanish, so "sim" and "si" show up too.
_VERDADEIROS = {"true", "yes", "si", "sim", "1", "y", "s", "verdadeiro"}
_FALSOS = {"false", "no", "nao", "não", "0", "n", "falso"}


def _para_bool(valor):
    """A bool, or None when unclear (safe: not the product for `is_target`)."""
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)) and valor in (0, 1):
        return bool(valor)
    if isinstance(valor, str):
        texto = valor.strip().lower()
        if texto in _VERDADEIROS:
            return True
        if texto in _FALSOS:
            return False
    return None


def _para_numero(valor):
    """A number, or None. Bools are excluded: True is not 1 here."""
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return valor
    if isinstance(valor, str):
        try:
            return float(valor.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def _para_inteiro(valor):
    numero = _para_numero(valor)
    return None if numero is None else int(numero)


_ESCALARES = {"boolean": _para_bool, "number": _para_numero, "integer": _para_inteiro}


def _coagir(valor, tipo):
    """`valor` in the schema type; the same object when nothing had to change."""
    if tipo == "array":
        return valor if isinstance(valor, list) else [valor]
    if isinstance(valor, (list, tuple)):
        unico = len(valor) == 1 and not isinstance(valor[0], (list, tuple, dict))
        valor = valor[0] if unico else None
    elif isinstance(valor, dict):
        valor = None
    # Applied after unwrapping, so `["no"]` is handled too.
    coator = _ESCALARES.get(tipo)
    if coator is None or valor is None:
        return valor
    return coator(valor)


def _normalizar_tipos(data: dict, profile: ProductProfile) -> dict:
    """Coerce the LLM payload to the schema types, or drop the field.

    The model may ignore `responseSchema`, and a wrong type would sink a paid
    batch. `bool("no")` is True, so boolean text is parsed explicitly. Runs
    inside `derive` so stored payloads are fixed on rescore too.
    """
    if not isinstance(data, dict):
        return {}
    out = dict(data)
    ajustados: list[str] = []
    for campo, regra in {**_COMMON_FIELDS, **profile.extra_fields}.items():
        if not isinstance(regra, dict) or out.get(campo) is None:
            continue
        corrigido = _coagir(out[campo], regra.get("type"))
        if corrigido is not out[campo]:
            out[campo] = corrigido
            ajustados.append(campo)
    if ajustados:
        logger.warning(
            "Payload do LLM fora do tipo declarado em %s, normalizado", ", ".join(ajustados)
        )
    return out


def _condicao_do_vocabulario(bruto) -> str:
    """Anything outside `CONDITIONS` becomes `unknown`.

    The schema enum is not guaranteed, and free text would keep defective items
    in the price reference.
    """
    if isinstance(bruto, str) and bruto.strip().lower() in CONDITIONS:
        return bruto.strip().lower()
    return "unknown"


def _reconciled_condition(data: dict, profile: ProductProfile) -> str:
    """LLM `condition` corrected by its own `defects`, using the profile's grave regex."""
    condition = _condicao_do_vocabulario(data.get("condition"))
    defects = data.get("defects") or []
    if not defects:
        return condition
    joined = " | ".join(str(d).lower() for d in defects)
    grave_rx = profile.grave_defect_rx
    if (
        grave_rx is not None
        and grave_rx.search(joined)
        and condition not in ("pecas", "defeito_grave")
    ):
        return "defeito_grave"
    if condition in ("novo", "excelente", "bom", "unknown"):
        return "defeito_leve"
    return condition


def _strong_text(listing: Listing) -> str:
    """Seller's own words: title + description with the boundary preserved.

    A plain join would turn "Apple Watch Ultra" + "2 cargadores..." into
    "ultra 2", read as the generation.
    """
    return texto_forte(listing.title, listing.description).lower()


def _weak_text(listing: Listing) -> str:
    """Wallapop structured fields: auto-filled and sometimes wrong."""
    return " ".join(
        _valor_do_attr(v) for k, v in _attrs(listing).items() if k not in _CAMPOS_DE_COORDENADA
    ).lower()


# Explicit marker for a refusal without a reason, so silence can be counted.
SEM_MOTIVO_DECLARADO = N_("sem motivo declarado")


def _refusal_reason(data: dict, profile: ProductProfile) -> str:
    """Why the LLM rejected the listing: catalog contradiction first, then its
    declared inconsistencies, else `SEM_MOTIVO_DECLARADO`.
    """
    negado = profile.denied_spec(data)
    if negado:
        return f"contradiz o catalogo: {negado}"
    citadas = [str(x).strip() for x in (data.get("inconsistencies") or []) if str(x).strip()]
    if citadas:
        return "; ".join(citadas)[:300]
    return SEM_MOTIVO_DECLARADO


def _flags_do_texto(listing: Listing, data: dict, profile: ProductProfile) -> list[str]:
    # Text regexes see what the prompt misses (the cut middle of a long
    # description); the LLM catches phrasing regexes miss. Deduplicated.
    if profile.text_flags is None:
        return []
    flags = profile.text_flags(_strong_text(listing))
    for d in data.get("defects") or []:
        for f in profile.text_flags(str(d).lower()):
            if f not in flags:
                flags.append(f)
    return flags


def _condicao_final(listing: Listing, data: dict, profile: ProductProfile, flags: list[str]) -> str:
    condition = _reconciled_condition(data, profile)
    # Grave flags found in the text also downgrade. The flag name becomes a
    # phrase so the profile's single grave-defect regex decides.
    grave_rx = profile.grave_defect_rx
    if (
        grave_rx is not None
        and condition not in ("pecas", "defeito_grave")
        and any(grave_rx.search(f.replace("_", " ")) for f in flags)
    ):
        condition = "defeito_grave"
    # Third path: the menu says "lo ha dado todo" and the full text confirms a
    # defect the LLM missed. The menu alone proves nothing.
    if (
        condition in ("novo", "excelente", "bom", "unknown")
        and declarou_defeito(_attrs(listing))
        and (flags or data.get("defects"))
    ):
        condition = "defeito_leve"
    return condition


def _confianca(data: dict, evidence: dict) -> float:
    """LLM confidence clamped to 0..1 and capped by the profile's evidence."""
    try:
        conf = max(0.0, min(1.0, float(data.get("confidence") or 0.0)))
    except (ValueError, TypeError):
        conf = 0.0
    cap = evidence.get("confidence_cap")
    return conf if cap is None else min(conf, cap)


def derive(listing: Listing, analysis: Analysis, profile: ProductProfile) -> None:
    """Recompute derived columns from the raw payload. Deterministic, no LLM."""
    data = _normalizar_tipos(payload(analysis), profile)
    if not analysis.is_product:
        analysis.variant_key = None
        analysis.fallback_key = None
        # A refusal means no key, no score and no alert, so record why.
        _guardar(analysis, {**data, "refused_reason": _refusal_reason(data, profile)})
        return

    if profile.corroborate is not None:
        effective, evidence = profile.corroborate(data, _strong_text(listing), _weak_text(listing))
    else:
        effective, evidence = dict(data), {}

    flags = _flags_do_texto(listing, data, profile)
    analysis.condition = _condicao_final(listing, data, profile, flags)
    analysis.confidence = _confianca(data, evidence)

    variant, fallback, assumed = profile.build_keys(effective)
    analysis.variant_key = variant
    analysis.fallback_key = fallback
    # Record models unknown to the catalog (no key means no alert). Uses the
    # effective payload, not the raw one.
    unknown = profile.unknown_spec(effective) if variant is None and fallback is None else None
    if unknown:
        logger.warning("Spec fora do catalogo no anuncio %s: %s", listing.id, unknown)
    # Reassign: mutating the loaded dict would not be persisted.
    _guardar(
        analysis,
        {
            **data,
            "evidence": evidence,
            "assumed": assumed or [],
            "unknown": unknown,
            "flags": flags,
        },
    )


def _apply_extraction(
    listing: Listing, analysis: Analysis, profile: ProductProfile, data: dict, model: str
) -> None:
    # Normalize before reading `is_target`: `bool([False])` is True.
    data = _normalizar_tipos(data, profile)
    analysis.is_product = bool(data.get("is_target"))
    _guardar(analysis, data)
    analysis.provider = model
    analysis.error = None
    analysis.analyzed_at = utcnow()
    derive(listing, analysis, profile)
    # Re-read, so an earlier non-LLM closing reason no longer applies.
    analysis.verdict = ""


def _index_by_id(results, esperados: set[str]) -> dict[str, dict]:
    """Index by id, only ids from the batch; the first duplicate wins (anti-injection)."""
    by_id: dict[str, dict] = {}
    for r in results or []:
        if not isinstance(r, dict):
            continue
        item_id = r.get("id")
        if item_id is None:
            continue
        item_id = str(item_id)
        if item_id not in esperados:
            logger.warning("LLM devolveu o id %s, que nao estava no lote, descartado", item_id)
            continue
        if item_id in by_id:
            logger.warning("LLM devolveu o id %s duas vezes, a 2a ignorada", item_id)
            continue
        by_id[item_id] = r
    return by_id


def _conta_tentativa(analysis: Analysis, motivo: str | None = None) -> None:
    """Record a failed attempt; retire listings that failed too often."""
    analysis.attempts += 1
    analysis.error = motivo
    analysis.analyzed_at = utcnow()
    if analysis.attempts >= MAX_ATTEMPTS:
        analysis.status = "failed"


def _pendentes_por_anuncio(session: Session, ids: list[str]) -> dict[str, Analysis]:
    linhas = (
        session.execute(
            select(Analysis)
            .where(Analysis.listing_id.in_(ids), Analysis.status == "pending")
            .order_by(Analysis.id)
        )
        .scalars()
        .all()
    )
    # The first id wins so a batch never analyzes the same listing twice.
    por_anuncio: dict[str, Analysis] = {}
    for linha in linhas:
        por_anuncio.setdefault(linha.listing_id, linha)
    return por_anuncio


def extract_batch(sf, pool, cfg: Config, listings: list[Listing], heartbeat=None) -> int:
    """Extract a batch of same-profile listings in one call; return the count.

    `AllProvidersExhausted` propagates and no attempt is counted.
    """
    return _extrair(sf, pool, cfg, [lst.id for lst in listings], heartbeat=heartbeat)


def _extrair(
    sf, pool, cfg: Config, ids: list[str], pode_fatiar: bool = True, heartbeat=None
) -> int:
    if not ids:
        return 0
    try:
        return _uma_chamada(sf, pool, cfg, ids, heartbeat=heartbeat)
    except MalformedResponse as exc:
        if heartbeat is not None:
            heartbeat()
        if len(ids) < 2 or not pode_fatiar:
            with sf() as s:
                for analysis in _pendentes_por_anuncio(s, ids).values():
                    if heartbeat is not None:
                        heartbeat()
                    analysis.last_provider = exc.model or analysis.last_provider
                    _conta_tentativa(analysis, str(exc))
                s.commit()
            return 0
        # Broken JSON is usually truncated output: split once and retry. Only
        # once, since unbounded splitting would spend 2N-1 requests.
        meio = len(ids) // 2
        logger.info(
            "Resposta malformada com %d anuncios, fatiando em %d + %d",
            len(ids),
            meio,
            len(ids) - meio,
        )
        feitos = _extrair(sf, pool, cfg, ids[:meio], pode_fatiar=False, heartbeat=heartbeat)
        try:
            return feitos + _extrair(
                sf, pool, cfg, ids[meio:], pode_fatiar=False, heartbeat=heartbeat
            )
        except AllProvidersExhausted:
            # Keep the paid first half; the second returns to the queue.
            logger.info(
                "Segunda metade do lote nao foi tentada; %d anuncios extraidos ficam salvos", feitos
            )
            return feitos


def _pedir_extracao(
    session: Session,
    pool,
    profile: ProductProfile,
    listings: list[Listing],
    analises: dict[str, Analysis],
) -> tuple:
    """Call the LLM for one batch; return (raw results, model)."""
    chaves = chaves_conhecidas(session, profile.key) if profile.afirma_chaves_conhecidas else ()
    prompt = build_extraction_prompt(profile, listings, chaves)
    # A retry skips the model that just failed.
    exclude = {a.last_provider for a in analises.values() if a.last_provider}
    pedido = dict(
        response_schema=extraction_schema(profile),
        rotulo=profile.key,
        anuncios=len(listings),
        max_saida=_SAIDA_FIXA + _SAIDA_POR_ANUNCIO * len(listings),
    )
    try:
        return pool.complete_json(
            pool.chain_analyze, _SYSTEM_PROMPT, prompt, exclude=exclude, **pedido
        )
    except AllProvidersExhausted:
        if not exclude:
            raise
        # The exclusions may cover the whole chain; retrying a failed
        # model beats rebuilding the same batch forever.
        logger.info("exclude cobriu os modelos vivos; repetindo sem exclude")
        return pool.complete_json(
            pool.chain_analyze, _SYSTEM_PROMPT, prompt, exclude=frozenset(), **pedido
        )


def _devolver_recusa_negada(
    listing: Listing, analysis: Analysis, profile: ProductProfile, data: dict
) -> bool:
    """Requeue a refusal that denies a catalog spec; True if requeued."""
    # Catalog-contradicting refusals tend to hit whole batches; requeue a
    # limited number of times.
    negado = profile.denied_spec(data)
    if not negado:
        return False
    if analysis.attempts < 2:
        analysis.attempts += 1
        analysis.status = "pending"
        logger.warning(
            "IA negou %s, que esta no catalogo, ao recusar o anuncio "
            "%s (tentativa %d), devolvido a fila",
            negado,
            listing.id,
            analysis.attempts,
        )
        return True
    logger.error("IA insistiu em negar %s no anuncio %s; recusa mantida", negado, listing.id)
    return False


def _gravar_resultado(
    session: Session,
    listing: Listing,
    analysis: Analysis,
    profile: ProductProfile,
    data: dict | None,
    model: str,
) -> bool:
    """Apply one listing's answer; False if it did not leave with a result."""
    analysis.last_provider = model
    if data is None:
        _conta_tentativa(analysis, "omitido pelo modelo no lote")
        logger.warning(
            "LLM omitiu o anuncio %s (tentativa %d/%d)",
            listing.id,
            analysis.attempts,
            MAX_ATTEMPTS,
        )
        return False
    try:
        if _devolver_recusa_negada(listing, analysis, profile, data):
            return False
        _apply_extraction(listing, analysis, profile, data, model)
    except Exception:  # noqa: BLE001
        # One bad payload must not sink the paid batch.
        logger.exception("Derivacao do anuncio %s quebrou; o resto do lote segue", listing.id)
        # Discard this row's half-written state only.
        session.expire(analysis)
        _conta_tentativa(analysis, "derivacao quebrou")
        return False
    analysis.status = "done" if analysis.is_product else "skipped"
    return True


def _uma_chamada(sf, pool, cfg: Config, ids: list[str], heartbeat=None) -> int:
    with sf() as s:
        vivos = [lst for lst in (s.get(Listing, i) for i in ids) if lst is not None]
        analises = _pendentes_por_anuncio(s, [lst.id for lst in vivos])
        vivos = [lst for lst in vivos if lst.id in analises]
        if not vivos:
            return 0
        profile = get_profile(analises[vivos[0].id].profile_key)
        results, model = _pedir_extracao(s, pool, profile, vivos, analises)

        if isinstance(results, dict):
            results = [results]
        by_id = _index_by_id(results, set(analises))

        feitos = 0
        for listing in vivos:
            if heartbeat is not None:
                heartbeat()
            analysis = analises[listing.id]
            if _gravar_resultado(s, listing, analysis, profile, by_id.get(listing.id), model):
                feitos += 1
        s.commit()
        return feitos
