"""Telegram: alert rendering, the persisted send queue, the sender thread and /status."""

from __future__ import annotations

import html
import json
import logging
import re
import threading
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError

from app import i18n, limites
from app.ai.portao import explica_alvo, teto_e_margem, traseira_trincada
from app.ai.vendedor import (
    DESCONHECIDO,
    SUSPEITO,
    avalia_vendedor,
    data_do_anuncio,
    idade_em_dias,
    precisa_das_vendas,
)
from app.assistente import no_idioma_do_dono
from app.centro import Centro, centro_efetivo
from app.db import today_madrid, utcnow
from app.i18n import N_, _, ngettext
from app.models import Analysis, Listing, Notification, PricePoint, Search, Seller
from app.preferencias import Avaliacao, avaliar, distancia_km
from app.settings_store import get_setting, set_setting
from app.silencios import MOTIVO_CONTA_APAGADA, registrar_silencio
from app.telegram_setup import anotar_chats
from app.vendedores import VALIDADE_DIAS

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org/bot{token}/{method}"
SEND_SPACING_S = 3.0
# cap on Telegram's retry_after, below the watchdog limit
RETRY_AFTER_MAX_S = 300

# Permanent topic errors. Kept apart from chat errors: in a forum, treating a
# closed topic as a dead chat would mute every search in the group.
FALHAS_DE_TOPICO = (
    "message thread not found",
    "topic_closed",
    "topic_deleted",
)

# A rejected request (400/403) fails the same way on retry; give up after this.
MAX_TENTATIVAS_RECUSADAS = 3
_CODIGOS_DE_RECUSA = (400, 403)

# Bot API errors for a chat that will not come back.
FALHAS_PERMANENTES_DE_CHAT = (
    "chat not found",
    "bot was blocked by the user",
    "bot was kicked from the group chat",
    "bot was kicked from the supergroup chat",
    "bot was removed from the group chat",
    "bot is deactivated",
    "user is deactivated",
    "group chat was deactivated",
)


def _log_notification_transition(
    notification_id: int, status: str, seller_result: str | None, telegram_message_id: int | None
) -> None:
    """Log a state transition with identifiers only (no message text)."""
    log.info(
        "notification transition notification_id=%s status=%s "
        "seller_result=%s telegram_message_id=%s",
        notification_id,
        status,
        seller_result,
        telegram_message_id,
    )


def _falha_e_do_topico(erro: str | None) -> bool:
    return bool(erro) and any(t in erro.lower() for t in FALHAS_DE_TOPICO)


def _falha_e_permanente_de_chat(erro: str | None) -> bool:
    return bool(erro) and any(t in erro.lower() for t in FALHAS_PERMANENTES_DE_CHAT)


def _api(http, token: str, method: str, payload: dict, *, strict=False) -> dict:
    resp = http.post(API_BASE.format(token=token, method=method), json=payload)
    try:
        data = resp.json()
    except Exception:
        if strict:
            raise ValueError("resposta ilegivel do Telegram") from None
        return {"ok": False, "description": f"HTTP {resp.status_code}"}
    if strict and (
        not isinstance(data, dict)
        or not isinstance(data.get("ok"), bool)
        or (data.get("parameters") is not None and not isinstance(data["parameters"], dict))
    ):
        raise ValueError("resposta ilegivel do Telegram")
    return data


def _topico_de_setting(session, chave: str) -> int | None:
    """Topic id stored under this settings key, or None (group root) if missing or invalid."""
    bruto = (get_setting(session, chave) or "").strip()
    try:
        valor = int(bruto)
    except ValueError:
        return None
    # 0 means "group root" and negatives are garbage: both become None.
    return valor if valor > 0 else None


def _topico_global(session) -> int | None:
    return _topico_de_setting(session, "telegram_topic_id")


def resolve_route(session, search: Search) -> tuple[str | None, int | None]:
    """Return (chat_id, topic_id) for this search.

    The topic falls back to the global one only when the chat does too: a
    `message_thread_id` exists only inside its own chat, and sending it to
    another chat fails permanently with "message thread not found".
    """
    if search.chat_id:
        return search.chat_id, search.telegram_topic_id or None
    chat = get_setting(session, "telegram_chat_id") or None
    # `is None`, not `or`: 0 explicitly means the group root and must not
    # inherit the global topic.
    topico = search.telegram_topic_id
    if topico is None:
        topico = _topico_global(session)
    return chat, topico or None


def _com_topico(payload: dict, topico) -> dict:
    """Return a new payload with `message_thread_id`, only when there is a topic.

    The key must be absent for the group root: a null value makes a non-forum
    group reject the whole message. Invalid values fall back to the root.
    """
    if topico in (None, ""):
        return payload
    try:
        thread = int(str(topico).strip())
    except ValueError:
        log.warning("Topico do Telegram invalido (%r) — enviando na raiz", topico)
        return payload
    return {**payload, "message_thread_id": thread} if thread else payload


_TOKEN_NA_URL_RE = re.compile(r"/bot[^/\s'\"]+/")


def _limpar_token(texto) -> str:
    """Strip any Telegram bot token that httpx error messages may embed in a URL."""
    return _TOKEN_NA_URL_RE.sub("/bot***/", str(texto or ""))[:300]


_TAG_HTML_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)\b[^>]*>")


def _cortar_html(texto: str, limite: int) -> str:
    """Truncate Telegram HTML to `limite` chars without splitting or leaving tags open."""
    if len(texto) <= limite:
        return texto
    # Prefer a line break only when it keeps most of the message.
    corte = texto[:limite]
    quebra = corte.rfind("\n")
    if quebra > limite // 2:
        corte = corte[:quebra]
    while True:
        # Strip a half-cut tag (`<a href=...`) or HTML entity (`&am`) at the tail.
        corte = re.sub(r"<[^>]*$", "", corte)
        corte = re.sub(r"&[a-zA-Z0-9#]*$", "", corte)
        abertas: list[str] = []
        for m in _TAG_HTML_RE.finditer(corte):
            fechando, nome = m.group(1), m.group(2).lower()
            if not fechando:
                abertas.append(nome)
            elif nome in abertas:
                # Close back to the matching opening tag.
                idx = len(abertas) - 1 - abertas[::-1].index(nome)
                del abertas[idx:]
        fecho = "".join(f"</{t}>" for t in reversed(abertas))
        if len(corte) + len(fecho) <= limite:
            return corte + fecho
        sobra = len(corte) + len(fecho) - limite
        if sobra >= len(corte):
            return ""
        corte = corte[:-sobra]


def send_test(token: str, chat_id: str, http=None) -> tuple[bool, str]:
    ctx = nullcontext(http) if http is not None else httpx.Client(timeout=30)
    with ctx as client:
        data = _api(
            client,
            token,
            "sendMessage",
            {"chat_id": chat_id, "text": _("Teste do bot Wallapop: funcionou.")},
        )
    if data.get("ok"):
        return True, _("mensagem enviada")
    return False, str(data.get("description") or _("falha desconhecida"))


def defeitos_extraidos(analysis: Analysis) -> list:
    """The `defects` list from the extraction payload, or []."""
    from app.ai.extract import payload

    defeitos = payload(analysis).get("defects") or []
    return defeitos if isinstance(defeitos, list) else [defeitos]


def _emoji(score: int | None) -> str:
    value = score or 0
    if value >= 85:
        return "🔥"
    if value >= 70:
        return "✨"
    return "ℹ️"


# Discount below the median that adds a warning line (it never mutes).
DESCONTO_SUSPEITO = 0.40


def _preco(valor: float) -> str:
    return _("%(valor)s€", valor=f"{valor:.0f}")


def linha_da_traseira(search: Search, listing: Listing, analysis: Analysis) -> str | None:
    """For an iPhone with cracked back glass, the lower price cap that applies."""
    if search.teto_eur is None or not traseira_trincada(search, listing, analysis):
        return None
    teto, _margem = teto_e_margem(search, listing, analysis)
    return _("⚠️ Traseira trincada: seu teto cai para %(teto)s", teto=_preco(teto))


def _linha_da_ficha(analysis: Analysis) -> str | None:
    """Storage and battery health, when the seller stated them."""
    from app.ai.extract import payload

    dados = payload(analysis)
    partes = []
    gb = dados.get("storage_gb")
    if isinstance(gb, (int, float)) and gb > 0:
        partes.append(f"{gb / 1024:.0f} TB" if gb >= 1024 else f"{gb:.0f} GB")
    bateria = dados.get("battery_health_pct")
    if isinstance(bateria, (int, float)) and 0 < bateria <= 100:
        partes.append(_("bateria %(pct)s%%", pct=f"{bateria:.0f}"))
    return " · ".join(partes) or None


def linha_do_vendedor(
    seller: Seller | None, agora: datetime | None = None, quando: datetime | None = None
) -> str:
    """Seller line; always says when the lookup was inconclusive.

    The verdict is measured at `quando` (the listing date); `agora` is only
    used for the "N days ago" text.
    """
    agora = agora or utcnow()
    veredito, _motivo = avalia_vendedor(seller, quando or agora)
    if veredito == DESCONHECIDO:
        if seller is not None and seller.situacao == "sumiu":
            return _("⚠️ Vendedor: conta não existe mais")
        if seller is not None and seller.situacao == "ok":
            if seller.registrado_em is not None:
                return _(
                    "Vendedor: conta criada em %(data)s, vendas indisponíveis",
                    data=i18n.data_dia(seller.registrado_em),
                )
            return _("Vendedor: informações incompletas")
        return _("Vendedor: não foi possível consultar")
    partes = []
    if veredito == SUSPEITO:
        dias = max(0, int(idade_em_dias(seller.registrado_em, agora)))
        data = i18n.data_dia(seller.registrado_em)
        if dias == 0:
            partes.append(_("conta criada hoje (%(data)s)", data=data))
        else:
            partes.append(
                ngettext(
                    "conta criada ha %(num)s dia (%(data)s)",
                    "conta criada ha %(num)s dias (%(data)s)",
                    dias,
                    data=data,
                )
            )
        if seller.vendas == 0:
            partes.append(_("nenhuma venda"))
        elif seller.vendas is not None:
            partes.append(_vendas(seller.vendas))
        modelo = _("⚠️ Vendedor: %(detalhes)s")
    else:
        partes.append(_("desde %(mes)s", mes=f"{seller.registrado_em:%m/%Y}"))
        if seller.vendas is not None:
            partes.append(_vendas(seller.vendas))
        if seller.nota:
            nota = f"{seller.nota:.1f}"
            if i18n.idioma_atual() == "es":
                nota = i18n.decimal(seller.nota)
            partes.append(_("nota %(nota)s", nota=nota))
        modelo = _("Vendedor: %(detalhes)s")
    return modelo % {"detalhes": ", ".join(partes)}


def _vendas(quantas: int) -> str:
    return ngettext("%(num)s venda", "%(num)s vendas", quantas)


def _linhas_das_regras(score: int | None, regras: Avaliacao) -> list[str]:
    """How the search's score was built, plus mileage and distance."""
    partes = ", ".join(f"{rotulo} {pontos:+d}" for rotulo, pontos in regras.itens)
    ajuste = _("suas regras %(ajuste)s", ajuste=f"{regras.ajuste:+d}")
    conta = (
        ajuste if score is None else _("preço %(score)s · %(ajuste)s", score=score, ajuste=ajuste)
    )
    linhas = [html.escape(f"{conta}: {partes}" if partes else conta)]
    fatos = []
    if regras.km_rodados is not None:
        fatos.append(_("%(km)s km rodados", km=i18n.inteiro(regras.km_rodados)))
    if regras.distancia_km is not None:
        fatos.append(_("a %(km)s km de você", km=regras.distancia_km))
    if fatos:
        linhas.append(" · ".join(fatos))
    return linhas


# Condition labels; unknown is omitted, and parts/severe defects never alert.
ESTADOS = {
    "novo": N_("novo"),
    "excelente": N_("como novo"),
    "bom": N_("bom estado"),
    "regular": N_("estado regular"),
    "defeito_leve": N_("defeito leve"),
}

# Close enough to see in person; beyond this, distance is not shown.
RAIO_PESSOAL_KM = 50


def _linha_do_modelo(listing: Listing, analysis: Analysis) -> str | None:
    """Model, condition, storage and battery on one line."""
    from app.products import get_profile

    partes = []
    chave = (
        analysis.variant_key if analysis.ref_kind == "exact" else analysis.fallback_key
    ) or analysis.variant_key
    if chave:
        rotulo = get_profile(analysis.profile_key).label(chave)
        # Skip the model when the title already says it.
        if rotulo and rotulo.lower() not in (listing.title or "").lower():
            partes.append(html.escape(rotulo))
    estado = ESTADOS.get(analysis.condition or "")
    if estado:
        partes.append(_(estado))
    ficha = _linha_da_ficha(analysis)
    if ficha:
        partes.append(ficha)
    return " · ".join(partes) or None


def _linha_de_mercado(listing: Listing, analysis: Analysis) -> str:
    """Price and the median it was scored against."""
    linha = f"<b>{_preco(listing.price)}</b>"
    if analysis.ref_price is None or analysis.discount_pct is None:
        return linha
    pct = round(analysis.discount_pct * 100)
    modelo = (
        _("%(preco)s · %(pct)s%% abaixo do preço de comparação (%(mediana)s)")
        if pct >= 0
        else _("%(preco)s · %(pct)s%% acima do preço de comparação (%(mediana)s)")
    )
    return modelo % {"preco": linha, "pct": abs(pct), "mediana": _preco(analysis.ref_price)}


def _linha_de_distancia(
    listing: Listing, regras: Avaliacao | None, centro: Centro | None
) -> str | None:
    """Invitation to see it in person, unless the rules line already shows the distance."""
    if regras is not None and regras.distancia_km is not None:
        return None
    distancia = _distancia_do_anuncio(listing, centro)
    if distancia is None or distancia > RAIO_PESSOAL_KM:
        return None
    lugar = html.escape(listing.city) + ", " if listing.city else ""
    return _("📍 %(lugar)sa %(km)s km: dá para ver pessoalmente", lugar=lugar, km=distancia)


def render_alert(
    listing: Listing,
    analysis: Analysis,
    reason: str,
    search: Search,
    prev_price: float | None = None,
    realert: bool = False,
    seller: Seller | None = None,
    seller_error_kind: str | None = None,
    centro: Centro | None = None,
) -> str:
    """Render the alert with only what affects the buying decision.

    Distance appears only within RAIO_PESSOAL_KM, the seller only when suspicious.
    """
    title = html.escape(listing.title)
    regras = avaliar(search, listing, analysis, centro)
    nota = analysis.score if regras is None else regras.nota(analysis.score)
    lines = []
    if realert:
        lines.append(_("🔻 PRECO CAIU"))
    placar = _("sem nota") if nota is None else f"{nota}/100"
    lines.append(
        f"{_emoji(nota)} <b>{placar}</b> "
        f'<a href="{html.escape(listing.web_url, quote=True)}">{title}</a>'
    )
    lines.append(_linha_de_mercado(listing, analysis))
    modelo = _linha_do_modelo(listing, analysis)
    if modelo:
        lines.append(modelo)
    if reason == "price_drop" and prev_price:
        antes, agora = _preco(prev_price), _preco(listing.price)
        lines.append(_("Baixou de %(antes)s para %(agora)s", antes=antes, agora=agora))
    traseira = linha_da_traseira(search, listing, analysis)
    if traseira:
        lines.append(traseira)
    if analysis.discount_pct is not None and analysis.discount_pct >= DESCONTO_SUSPEITO:
        lines.append(
            _("⚠️ Muito abaixo do mercado: confira defeito escondido ou golpe antes de pagar")
        )
    defects = [str(d) for d in (defeitos_extraidos(analysis) or [])]
    if defects:
        lines.append(_("Defeitos: %(lista)s", lista=html.escape("; ".join(defects))))
    if regras is not None:
        lines.extend(_linhas_das_regras(analysis.score, regras))
    distancia = _linha_de_distancia(listing, regras, centro)
    if distancia:
        lines.append(distancia)
    veredito, _motivo = avalia_vendedor(seller, data_do_anuncio(listing))
    if veredito == SUSPEITO:
        lines.append(linha_do_vendedor(seller, quando=data_do_anuncio(listing)))
    return "\n".join(lines)


def _distancia_do_anuncio(listing: Listing, centro: Centro | None) -> int | None:
    # The invitation to go and see it only makes sense from a place someone chose.
    if centro is None or not centro.definido:
        return None
    try:
        attrs = json.loads(listing.attrs or "{}")
        ponto = (float(attrs["lat"]), float(attrs["lon"]))
    except (TypeError, ValueError, KeyError):
        return None
    return round(distancia_km(centro.ponto, ponto))


# States where a sibling's alert was or will be delivered.
_AVISO_VIVO = ("waiting_seller", "pending", "sending", "sent", "delivery_unknown")


def _irma_ja_avisou(
    session, listing: Listing, search: Search, propria: Notification | None
) -> bool:
    """True if another search in the same family owns this listing's alerts.

    The owner is the search that alerted last. If it is paused or archived, a
    sibling takes over once the drop since that alert reaches `price_drop_pct`.
    """
    familia = search.origem_id or search.id
    linhas = session.execute(
        select(Notification, Search)
        .join(Search, Search.id == Notification.search_id)
        .where(
            Notification.listing_id == listing.id,
            Notification.status.in_(_AVISO_VIVO),
            Search.id != search.id,
            or_(Search.id == familia, Search.origem_id == familia),
        )
    ).all()
    for linha, irma in linhas:
        if (
            propria is not None
            and propria.status in _AVISO_VIVO
            and propria.created_at >= linha.created_at
        ):
            continue
        if irma.active and not irma.archived:
            return True
        if not linha.price_at:
            return True
        queda = 100 * (linha.price_at - listing.price) / linha.price_at
        if queda < search.price_drop_pct:
            return True
    return False


def _previous_price(session, listing_id: str) -> float | None:
    rows = (
        session.execute(
            select(PricePoint.price)
            .where(PricePoint.listing_id == listing_id)
            .order_by(PricePoint.observed_at.desc(), PricePoint.id.desc())
            .limit(2)
        )
        .scalars()
        .all()
    )
    return rows[1] if len(rows) == 2 else None


def _situacao_do_vendedor(
    listing: Listing, vendedor: Seller | None, agora: datetime
) -> tuple[bool, str | None]:
    """Whether the alert must wait for the seller lookup, and the lookup error kind."""
    fresco = vendedor is not None and vendedor.visto_em >= agora - timedelta(days=VALIDADE_DIAS)
    pronto = fresco and (
        vendedor.situacao == "sumiu"
        or not precisa_das_vendas(vendedor.registrado_em, agora)
        or vendedor.vendas is not None
    )
    espera = bool(listing.seller_id) and not pronto
    if not listing.seller_id:
        return espera, "missing_id"
    if fresco and vendedor.situacao == "sumiu":
        return espera, "not_found"
    return espera, None


def _aviso_do_par(
    session, listing: Listing, search: Search, *, recarregar: bool = False
) -> Notification | None:
    consulta = select(Notification).where(
        Notification.listing_id == listing.id, Notification.search_id == search.id
    )
    if recarregar:
        consulta = consulta.execution_options(populate_existing=True)
    return session.execute(consulta).scalars().first()


def _barrar_alerta(
    session,
    listing: Listing,
    analysis: Analysis,
    search: Search,
    existing: Notification | None,
    realert: bool,
    erro_vendedor: str | None,
) -> bool:
    """True if nothing should be queued; records the silence of a deleted account."""
    if _irma_ja_avisou(session, listing, search, existing):
        return True
    if existing is not None and existing.status == "sent" and not realert:
        # Already sent: only a real price drop (`realert`) speaks again.
        return True
    if erro_vendedor == "not_found":
        # Deleted account: the listing is dead or a removed scam.
        log.info("Vendedor sumiu; alerta de %s nao enfileirado", listing.id)
        registrar_silencio(session, listing, search, analysis, MOTIVO_CONTA_APAGADA)
        return True
    return False


def _reservar_aviso(
    session,
    listing: Listing,
    search: Search,
    *,
    chat_id: str,
    reason: str,
    text: str,
    realert: bool = False,
) -> Notification | None:
    """The pair's row, ready to be filled, or None if it must be left alone."""
    # Reserve the row first: the AI loop and the sweep run in separate threads
    # and may queue the same pair at once. ON CONFLICT DO NOTHING waits for
    # SQLite's write lock, and the re-read below then finds the other row. The
    # provisional status is never visible: no return happens before it is filled.
    session.flush()
    reservada = (
        session.execute(
            sqlite_insert(Notification.__table__)
            .values(
                listing_id=listing.id,
                search_id=search.id,
                chat_id=chat_id,
                reason=reason,
                text=text,
                status="filtered",
            )
            .on_conflict_do_nothing(index_elements=["listing_id", "search_id"])
        ).rowcount
        == 1
    )
    existing = _aviso_do_par(session, listing, search, recarregar=True)
    if not reservada:
        if existing.status in ("waiting_seller", "sending", "delivery_unknown"):
            # A rescore must not reset the seller wait or requeue an in-flight or
            # ambiguous delivery.
            return None
        if existing.status == "sent" and not realert:
            return None
    return existing


def _preencher_aviso(
    aviso: Notification,
    listing: Listing,
    analysis: Analysis,
    search: Search,
    *,
    chat_id: str,
    topic_id: int | None,
    reason: str,
    text: str,
    centro: Centro,
    agora: datetime,
    espera: bool,
    erro_vendedor: str | None,
) -> None:
    """Write the whole alert into the row, resetting any previous delivery."""
    aviso.chat_id = chat_id
    aviso.topic_id = topic_id
    aviso.reason = reason
    aviso.motivo = explica_alvo(search, listing, analysis, centro)[1]
    aviso.text = text
    aviso.photo_url = listing.image_url
    regras = avaliar(search, listing, analysis, centro)
    aviso.score = analysis.score if regras is None else regras.nota(analysis.score)
    aviso.price_at = listing.price
    aviso.status = "waiting_seller" if espera else "pending"
    aviso.created_at = agora
    aviso.seller_deadline_at = agora + timedelta(seconds=120) if espera else None
    aviso.seller_next_attempt_at = agora if espera else None
    aviso.seller_attempts = 0
    aviso.seller_error_kind = erro_vendedor
    aviso.attempts = 0
    aviso.error = None
    aviso.sent_at = None
    aviso.telegram_message_id = None


def enqueue_alert(
    session,
    listing: Listing,
    analysis: Analysis,
    reason: str,
    search: Search,
    realert: bool = False,
) -> None:
    """Queue an alert, upserting the single row per (listing, search) pair.

    This is the one entry point for every alert.
    """
    chat_id, topic_id = resolve_route(session, search)
    if not chat_id:
        # Undeliverable; the next trigger queues it once a chat is configured.
        log.info("Sem chat de destino p/ busca %s — alerta nao enfileirado", search.id)
        return
    prev = _previous_price(session, listing.id) if reason == "price_drop" else None
    vendedor = session.get(Seller, listing.seller_id) if listing.seller_id else None
    agora = utcnow()
    espera, erro_vendedor = _situacao_do_vendedor(listing, vendedor, agora)
    # Early returns must happen before the row reservation below.
    existing = _aviso_do_par(session, listing, search)
    if _barrar_alerta(session, listing, analysis, search, existing, realert, erro_vendedor):
        return
    centro = centro_efetivo(session, search)
    with no_idioma_do_dono(session):
        text = render_alert(
            listing,
            analysis,
            reason,
            search,
            prev_price=prev,
            realert=realert,
            seller=vendedor,
            seller_error_kind=erro_vendedor,
            centro=centro,
        )
    aviso = _reservar_aviso(
        session, listing, search, chat_id=chat_id, reason=reason, text=text, realert=realert
    )
    if aviso is None:
        return
    _preencher_aviso(
        aviso,
        listing,
        analysis,
        search,
        chat_id=chat_id,
        topic_id=topic_id,
        reason=reason,
        text=text,
        centro=centro,
        agora=agora,
        espera=espera,
        erro_vendedor=erro_vendedor,
    )


def notify_ops(session, text: str, rotina: bool = False) -> bool:
    """Queue a message for the ops chat. The text is HTML-escaped here; the
    System page relies on that (it renders with `| safe`).

    Alarms (something broken now, and the message saying it recovered) go to
    the alarm topic; `rotina=True` sends routine messages to their own topic.
    """
    chat = get_setting(session, "error_chat_id")
    if not chat:
        return False
    topico = _topico_de_setting(session, "rotina_topic_id" if rotina else "error_topic_id")
    session.add(
        Notification(chat_id=chat, topic_id=topico, reason="ops", text=html.escape(text)[:3900])
    )
    return True


def build_status_text(session, quotas: list[dict]) -> str:
    with no_idioma_do_dono(session):
        return _texto_do_status(session, quotas)


def _texto_do_status(session, quotas: list[dict]) -> str:
    searches = session.execute(select(Search).where(Search.archived.is_(False))).scalars().all()
    backlog = session.execute(
        select(func.count()).select_from(Analysis).where(Analysis.status == "pending")
    ).scalar()
    lines = [f"<b>{_('Status do bot Wallapop')}</b>"]
    for search in searches:
        last = (
            i18n.data_curta(search.last_incremental_at)
            if search.last_incremental_at
            else _("nunca")
        )
        lines.append(
            _(
                "- %(nome)s: %(estado)s, ultima varredura %(quando)s UTC",
                nome=html.escape(search.name),
                estado=_("ativa") if search.active else _("pausada"),
                quando=last,
            )
        )
    lines.append(_("Fila de IA: %(num)s pendentes", num=backlog))
    for quota in quotas:
        lines.append(
            _(
                "- %(modelo)s: %(usado)s/%(limite)s hoje",
                modelo=quota["model"],
                usado=quota["used"],
                limite=quota["rpd"],
            )
        )
    freio = limites.estado_freio(session)
    freio_txt = _("Autofreio: %(fator)s%%", fator=freio["fator"])
    if freio["critico"]:
        freio_txt += " " + _("(critico)")
    lines.append(freio_txt)
    recusas = session.execute(
        select(func.count()).select_from(Analysis).where(Analysis.is_product.is_(False))
    ).scalar()
    lines.append(_("Recusas da IA: %(num)s", num=recusas))
    return "\n".join(lines)


@dataclass(frozen=True)
class NotificationPayload:
    id: int
    chat_id: str
    topic_id: int | None
    text: str
    photo_url: str | None

    @classmethod
    def from_row(cls, row: Notification) -> NotificationPayload:
        return cls(row.id, row.chat_id, row.topic_id, row.text, row.photo_url)


def recover_interrupted_deliveries(sf) -> int:
    with sf() as s:
        rows = (
            s.execute(select(Notification).where(Notification.status == "sending")).scalars().all()
        )
        for row in rows:
            row.status = "delivery_unknown"
            row.error = "processo reiniciado durante o envio"
        transitions = [
            (row.id, row.status, row.seller_error_kind, row.telegram_message_id) for row in rows
        ]
        s.commit()
        for transition in transitions:
            _log_notification_transition(*transition)
        return len(rows)


class TelegramSender(threading.Thread):
    def __init__(self, sf, http=None, sleep=None, stop_event=None):
        super().__init__(daemon=True, name="telegram-sender")
        self._sf = sf
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=30)
        self._sleep = sleep
        self._confirmed_http: dict[int, int | None] = {}
        self.stop_event = stop_event or threading.Event()
        self.last_beat_at = None  # read by the Watchdog

    def fechar(self) -> None:
        if self._owns_http:
            self._http.close()

    def _aguardar(self, segundos: float) -> None:
        if self._sleep is None:
            self.stop_event.wait(segundos)
        else:
            self._sleep(segundos)

    def _bater(self) -> None:
        self.last_beat_at = utcnow()

    def run(self) -> None:
        while not self.stop_event.is_set():
            self._bater()
            try:
                recover_interrupted_deliveries(self._sf)
                break
            except Exception:
                log.exception("erro ao recuperar envios interrompidos do telegram")
                if self.stop_event.wait(2.0):
                    return
        while not self.stop_event.wait(2.0):
            try:
                self.step()
            except Exception:
                log.exception("erro no remetente do telegram")

    def step(self) -> int:
        self._bater()
        # A confirmed send is never resent; only its commit is retried.
        for notification_id, message_id in list(self._confirmed_http.items()):
            self._persist_sent(notification_id, message_id)
        token, ids = self._proximos_pendentes()
        sent = 0
        for notification_id in ids:
            self._bater()
            notification = self._reserve(notification_id)
            if notification is None:
                continue
            enviado, retry_after = self._entregar(token, notification)
            sent += enviado
            if retry_after:
                # Capped so a long retry_after cannot trip the watchdog.
                self._aguardar(min(float(retry_after), RETRY_AFTER_MAX_S))
                self._bater()
                return sent
            self._aguardar(SEND_SPACING_S)
        return sent

    def _proximos_pendentes(self) -> tuple[str | None, list[int]]:
        """The bot token and the next batch of ids; no ids without a token."""
        with self._sf() as s:
            token = get_setting(s, "telegram_token")
            if not token:
                return None, []
            ids = (
                s.execute(
                    select(Notification.id)
                    .where(Notification.status == "pending")
                    # Failed rows go last so a poisoned row cannot block new alerts.
                    .order_by(
                        Notification.attempts,
                        Notification.score.desc().nullslast(),
                        Notification.created_at,
                    )
                    .limit(5)
                )
                .scalars()
                .all()
            )
        return token, ids

    def _entregar(self, token: str, notification: NotificationPayload) -> tuple[bool, float | None]:
        """Send one reserved row and persist the outcome: (sent, retry_after)."""
        try:
            data = self._send(token, notification)
        except (httpx.ConnectError, httpx.PoolTimeout) as exc:
            # The request was never sent.
            self._persist_transport_failure(notification.id, "pending", exc)
            return False, None
        except (httpx.TransportError, ValueError) as exc:
            self._persist_transport_failure(notification.id, "delivery_unknown", exc)
            return False, None
        if data["ok"]:
            result = data.get("result")
            message_id = result.get("message_id") if isinstance(result, dict) else None
            self._persist_sent(notification.id, message_id)
            return True, None
        retry_after = (data.get("parameters") or {}).get("retry_after")
        self._persist_refusal(notification.id, data, retry_after)
        return False, retry_after

    def _persist_refusal(self, notification_id: int, data: dict, retry_after) -> None:
        with self._sf() as s:
            row = s.get(Notification, notification_id)
            if row is None:
                return
            if retry_after:
                row.status = "pending"
            else:
                self._registrar_recusa(s, row, data)
            transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
            s.commit()
            _log_notification_transition(*transition)

    def _registrar_recusa(self, session, row: Notification, data: dict) -> None:
        """Count the refusal and decide between giving up and trying again."""
        row.attempts += 1
        erro = str(data.get("description") or "falha")
        row.error = erro
        if _falha_e_do_topico(erro) and row.topic_id is not None:
            row.status = "failed"
            self._alarme_de_topico(session, row)
        elif _falha_e_permanente_de_chat(erro):
            row.status = "failed"
        elif (
            data.get("error_code") in _CODIGOS_DE_RECUSA
            and row.attempts >= MAX_TENTATIVAS_RECUSADAS
        ):
            row.status = "failed"
            if row.reason != "ops":
                # No ops alert for an ops row, to avoid a loop.
                with no_idioma_do_dono(session):
                    notify_ops(
                        session,
                        _(
                            "Telegram recusou %(vezes)s vezes o alerta %(id)s (%(erro)s); "
                            "desisti dele.",
                            vezes=MAX_TENTATIVAS_RECUSADAS,
                            id=row.id,
                            erro=erro,
                        ),
                    )
        else:
            row.status = "pending"

    def _reserve(self, notification_id: int) -> NotificationPayload | None:
        with self._sf() as s:
            row = s.get(Notification, notification_id)
            if row is None or row.status != "pending":
                return None
            row.status = "sending"
            payload = NotificationPayload.from_row(row)
            transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
            s.commit()
            _log_notification_transition(*transition)
            return payload

    def _commit_sent_once(self, notification_id: int, message_id: int | None) -> None:
        with self._sf() as s:
            row = s.get(Notification, notification_id)
            if row is None:
                return
            row.status = "sent"
            row.telegram_message_id = message_id
            row.sent_at = utcnow()
            row.error = None
            transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
            s.commit()
            _log_notification_transition(*transition)

    def _persist_sent(self, notification_id: int, message_id: int | None) -> bool:
        self._confirmed_http[notification_id] = message_id
        delays = (0.05, 0.1, 0.2, 0.4, 0.8)
        for delay in delays:
            try:
                self._commit_sent_once(notification_id, message_id)
                self._confirmed_http.pop(notification_id, None)
                return True
            except OperationalError as exc:
                if "database is locked" not in str(exc).lower():
                    raise
                self._aguardar(delay)
        return False

    def _persist_transport_failure(self, notification_id: int, status: str, exc: Exception) -> None:
        with self._sf() as s:
            row = s.get(Notification, notification_id)
            if row is None:
                return
            row.status = status
            row.attempts += 1
            row.error = _limpar_token(exc)
            transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
            s.commit()
            _log_notification_transition(*transition)

    def _send(self, token: str, notification: NotificationPayload) -> dict:
        if notification.photo_url and len(notification.text) <= 1024:
            data = _api(
                self._http,
                token,
                "sendPhoto",
                _com_topico(
                    {
                        "chat_id": notification.chat_id,
                        "photo": notification.photo_url,
                        "caption": notification.text,
                        "parse_mode": "HTML",
                    },
                    notification.topic_id,
                ),
                strict=True,
            )
            erro = str(data.get("description") or "")
            if (
                data.get("ok")
                or (data.get("parameters") or {}).get("retry_after")
                or _falha_e_do_topico(erro)
                or _falha_e_permanente_de_chat(erro)
            ):
                return data
        return _api(
            self._http,
            token,
            "sendMessage",
            _com_topico(
                {
                    "chat_id": notification.chat_id,
                    "text": _cortar_html(notification.text, 4096),
                    "parse_mode": "HTML",
                },
                notification.topic_id,
            ),
            strict=True,
        )

    def _alarme_de_topico(self, session, notification: Notification) -> None:
        """Tell ops a topic stopped accepting messages, once a day per (chat, topic).

        The chat itself is not marked: other searches in the same forum keep sending.
        """
        chat_ops = get_setting(session, "error_chat_id")
        topico_ops = _topico_de_setting(session, "error_topic_id")
        if str(notification.chat_id) == str(chat_ops) and notification.topic_id == topico_ops:
            # The alarm topic itself is broken; logging is all that is left.
            log.error(
                "O proprio topico de alarmes (%s/%s) nao aceita mensagem", chat_ops, topico_ops
            )
            return
        chave = f"alarme_topico:{notification.chat_id}:{notification.topic_id}"
        if get_setting(session, chave) == today_madrid():
            return
        set_setting(session, chave, today_madrid())
        with no_idioma_do_dono(session):
            notify_ops(
                session,
                _(
                    "O topico %(topico)s do chat %(chat)s nao aceita mensagem (fechado ou "
                    "apagado): os alertas que iam para la estao sendo descartados. As outras "
                    "buscas do mesmo grupo seguem normais. Reabra o topico no Telegram, ou "
                    "aponte a busca para outro no painel.",
                    topico=notification.topic_id,
                    chat=notification.chat_id,
                ),
            )


class CommandPoller(threading.Thread):
    def __init__(self, sf, quotas_fn=None, http=None, stop_event=None):
        super().__init__(daemon=True, name="telegram-commands")
        self._sf = sf
        self._quotas_fn = quotas_fn or (lambda: [])
        self._owns_http = http is None
        self._http = http or httpx.Client(timeout=40)
        self.stop_event = stop_event or threading.Event()

    def fechar(self) -> None:
        if self._owns_http:
            self._http.close()

    def run(self) -> None:
        while not self.stop_event.wait(1.0):
            try:
                self.step()
            except Exception:
                log.exception("erro no poller de comandos do telegram")

    def _chats_autorizados(self, session) -> set[str]:
        """Chats allowed to query /status (configured alert/ops/search chats)."""
        permitidos = {
            get_setting(session, "telegram_chat_id").strip(),
            get_setting(session, "error_chat_id").strip(),
        }
        buscas = session.execute(
            select(Search.chat_id).where(Search.archived.is_(False), Search.chat_id != "")
        ).scalars()
        permitidos.update(c.strip() for c in buscas if c)
        return {c for c in permitidos if c}

    def step(self) -> None:
        with self._sf() as s:
            token = get_setting(s, "telegram_token")
            offset = get_setting(s, "tg_offset", "0")
        if not token:
            return
        data = _api(
            self._http,
            token,
            "getUpdates",
            {
                "offset": int(offset) + 1,
                "timeout": 25,
                "allowed_updates": ["message", "my_chat_member"],
            },
        )
        if not data.get("ok"):
            return
        updates = data.get("result") or []
        if not updates:
            return
        with self._sf() as s:
            anotar_chats(s, updates)
            autorizados = self._chats_autorizados(s)
            for update in updates:
                message = update.get("message") or {}
                text = (message.get("text") or "").strip()
                chat_id = str((message.get("chat") or {}).get("id") or "")
                # Reply in the topic where the command was typed (none for General).
                topic_id = message.get("message_thread_id")
                if (
                    text.startswith("/status")
                    and chat_id
                    and (not autorizados or chat_id in autorizados)
                ):
                    s.add(
                        Notification(
                            chat_id=chat_id,
                            topic_id=topic_id,
                            reason="ops",
                            text=build_status_text(s, self._quotas_fn()),
                        )
                    )
            set_setting(s, "tg_offset", str(updates[-1]["update_id"]))
            s.commit()
