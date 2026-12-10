"""Telegram: alert rendering, the persisted send queue, the sender thread and /status."""

from __future__ import annotations

import html
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError

from app import limites
from app.ai.portao import explica_alvo, teto_e_margem, traseira_trincada
from app.ai.vendedor import (
    DESCONHECIDO,
    SUSPEITO,
    avalia_vendedor,
    data_do_anuncio,
    idade_em_dias,
    precisa_das_vendas,
)
from app.db import today_madrid, utcnow
from app.models import Analysis, Listing, Notification, PricePoint, Search, Seller
from app.preferencias import Avaliacao, avaliar, distancia_km
from app.settings_store import get_setting, set_setting
from app.silencios import MOTIVO_CONTA_APAGADA, registrar_silencio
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


def send_test(token: str, chat_id: str, http=None) -> tuple[bool, str]:
    http = http or httpx.Client(timeout=30)
    data = _api(
        http,
        token,
        "sendMessage",
        {"chat_id": chat_id, "text": "Teste do bot Wallapop: funcionou."},
    )
    if data.get("ok"):
        return True, "mensagem enviada"
    return False, str(data.get("description") or "falha desconhecida")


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


def linha_da_traseira(search: Search, listing: Listing, analysis: Analysis) -> str | None:
    """For an iPhone with cracked back glass, the lower price cap that applies."""
    if search.teto_eur is None or not traseira_trincada(search, listing, analysis):
        return None
    teto, _margem = teto_e_margem(search, listing, analysis)
    return f"⚠️ Traseira trincada: seu teto cai para {teto:.0f}€"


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
        partes.append(f"bateria {bateria:.0f}%")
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
            return "⚠️ Vendedor: conta não existe mais"
        if seller is not None and seller.situacao == "ok":
            if seller.registrado_em is not None:
                return (
                    f"Vendedor: conta criada em {seller.registrado_em:%d/%m/%Y}, "
                    "vendas indisponíveis"
                )
            return "Vendedor: informações incompletas"
        return "Vendedor: não foi possível consultar"
    partes = []
    if veredito == SUSPEITO:
        idade = idade_em_dias(seller.registrado_em, agora)
        dias = max(0, int(idade))
        ha_quanto = "hoje" if dias == 0 else f"ha {dias} dia{'s' if dias > 1 else ''}"
        partes.append(f"conta criada {ha_quanto} ({seller.registrado_em:%d/%m/%Y})")
        if seller.vendas == 0:
            partes.append("nenhuma venda")
        elif seller.vendas is not None:
            partes.append(f"{seller.vendas} venda{'s' if seller.vendas > 1 else ''}")
    else:
        partes.append(f"desde {seller.registrado_em:%m/%Y}")
        if seller.vendas is not None:
            partes.append(f"{seller.vendas} vendas")
        if seller.nota:
            partes.append(f"nota {seller.nota:.1f}")
    prefixo = "⚠️ Vendedor" if veredito == SUSPEITO else "Vendedor"
    return f"{prefixo}: " + ", ".join(partes)


def _linhas_das_regras(score: int | None, regras: Avaliacao) -> list[str]:
    """How the search's score was built, plus mileage and distance."""
    partes = ", ".join(f"{rotulo} {pontos:+d}" for rotulo, pontos in regras.itens)
    ajuste = f"suas regras {regras.ajuste:+d}"
    conta = ajuste if score is None else f"preço {score} · {ajuste}"
    linhas = [html.escape(f"{conta}: {partes}" if partes else conta)]
    fatos = []
    if regras.km_rodados is not None:
        fatos.append(f"{regras.km_rodados:,} km rodados".replace(",", "."))
    if regras.distancia_km is not None:
        fatos.append(f"a {regras.distancia_km} km de você")
    if fatos:
        linhas.append(" · ".join(fatos))
    return linhas


# Condition labels; unknown is omitted, and parts/severe defects never alert.
ESTADOS = {
    "novo": "novo",
    "excelente": "como novo",
    "bom": "bom estado",
    "regular": "estado regular",
    "defeito_leve": "defeito leve",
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
        partes.append(estado)
    ficha = _linha_da_ficha(analysis)
    if ficha:
        partes.append(ficha)
    return " · ".join(partes) or None


def _linha_de_mercado(listing: Listing, analysis: Analysis) -> str:
    """Price and the median it was scored against."""
    linha = f"<b>{listing.price:.0f}€</b>"
    if analysis.ref_price is None or analysis.discount_pct is None:
        return linha
    pct = round(analysis.discount_pct * 100)
    lado = "abaixo" if pct >= 0 else "acima"
    return f"{linha} · {abs(pct)}% {lado} da mediana ({analysis.ref_price:.0f}€)"


def _linha_de_distancia(
    listing: Listing, regras: Avaliacao | None, origem: tuple[float, float] | None
) -> str | None:
    """Invitation to see it in person, unless the rules line already shows the distance."""
    if regras is not None and regras.distancia_km is not None:
        return None
    distancia = _distancia_do_anuncio(listing, origem)
    if distancia is None or distancia > RAIO_PESSOAL_KM:
        return None
    lugar = html.escape(listing.city) + ", " if listing.city else ""
    return f"📍 {lugar}a {distancia} km: dá para ver pessoalmente"


def render_alert(
    listing: Listing,
    analysis: Analysis,
    reason: str,
    search: Search,
    prev_price: float | None = None,
    realert: bool = False,
    seller: Seller | None = None,
    seller_error_kind: str | None = None,
    origem: tuple[float, float] | None = None,
) -> str:
    """Render the alert with only what affects the buying decision.

    Distance appears only within RAIO_PESSOAL_KM, the seller only when suspicious.
    """
    title = html.escape(listing.title)
    regras = avaliar(search, listing, analysis)
    nota = analysis.score if regras is None else regras.nota(analysis.score)
    lines = []
    if realert:
        lines.append("🔻 PRECO CAIU")
    placar = "sem nota" if nota is None else f"{nota}/100"
    lines.append(
        f"{_emoji(nota)} <b>{placar}</b> "
        f'<a href="{html.escape(listing.web_url, quote=True)}">{title}</a>'
    )
    lines.append(_linha_de_mercado(listing, analysis))
    modelo = _linha_do_modelo(listing, analysis)
    if modelo:
        lines.append(modelo)
    if reason == "price_drop" and prev_price:
        lines.append(f"Baixou de {prev_price:.0f}€ para {listing.price:.0f}€")
    traseira = linha_da_traseira(search, listing, analysis)
    if traseira:
        lines.append(traseira)
    if analysis.discount_pct is not None and analysis.discount_pct >= DESCONTO_SUSPEITO:
        lines.append("⚠️ Muito abaixo do mercado: confira defeito escondido ou golpe antes de pagar")
    defects = [str(d) for d in (defeitos_extraidos(analysis) or [])]
    if defects:
        lines.append("Defeitos: " + html.escape("; ".join(defects)))
    if regras is not None:
        lines.extend(_linhas_das_regras(analysis.score, regras))
    distancia = _linha_de_distancia(listing, regras, origem)
    if distancia:
        lines.append(distancia)
    veredito, _motivo = avalia_vendedor(seller, data_do_anuncio(listing))
    if veredito == SUSPEITO:
        lines.append(linha_do_vendedor(seller, quando=data_do_anuncio(listing)))
    return "\n".join(lines)


def origem_do_dono(session) -> tuple[float, float] | None:
    """The home location saved in the panel, or None."""
    try:
        return (
            float(get_setting(session, "center_lat")),
            float(get_setting(session, "center_lon")),
        )
    except (TypeError, ValueError):
        return None


def _distancia_do_anuncio(listing: Listing, origem: tuple[float, float] | None) -> int | None:
    if origem is None:
        return None
    try:
        attrs = json.loads(listing.attrs or "{}")
        ponto = (float(attrs["lat"]), float(attrs["lon"]))
    except (TypeError, ValueError, KeyError):
        return None
    return round(distancia_km(origem, ponto))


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
    if erro_vendedor == "not_found" and existing is None:
        # Deleted account: the listing is dead or a removed scam.
        log.info("Vendedor sumiu; alerta de %s nao enfileirado", listing.id)
        registrar_silencio(session, listing, search, analysis, MOTIVO_CONTA_APAGADA)
        return True
    return False


def _reservar_aviso(
    session, listing: Listing, search: Search, *, chat_id: str, reason: str, text: str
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
    if not reservada and existing.status in ("waiting_seller", "sending", "delivery_unknown"):
        # A rescore must not reset the seller wait or requeue an in-flight or
        # ambiguous delivery.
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
    agora: datetime,
    espera: bool,
    erro_vendedor: str | None,
) -> None:
    """Write the whole alert into the row, resetting any previous delivery."""
    aviso.chat_id = chat_id
    aviso.topic_id = topic_id
    aviso.reason = reason
    aviso.motivo = explica_alvo(search, listing, analysis)[1]
    aviso.text = text
    aviso.photo_url = listing.image_url
    regras = avaliar(search, listing, analysis)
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
    text = render_alert(
        listing,
        analysis,
        reason,
        search,
        prev_price=prev,
        realert=realert,
        seller=vendedor,
        seller_error_kind=erro_vendedor,
        origem=origem_do_dono(session),
    )
    aviso = _reservar_aviso(session, listing, search, chat_id=chat_id, reason=reason, text=text)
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
    searches = session.execute(select(Search).where(Search.archived.is_(False))).scalars().all()
    backlog = session.execute(
        select(func.count()).select_from(Analysis).where(Analysis.status == "pending")
    ).scalar()
    lines = ["<b>Status do bot Wallapop</b>"]
    for search in searches:
        state = "ativa" if search.active else "pausada"
        last = (
            search.last_incremental_at.strftime("%d/%m %H:%M")
            if search.last_incremental_at
            else "nunca"
        )
        lines.append(f"- {html.escape(search.name)}: {state}, ultima varredura {last} UTC")
    lines.append(f"Fila de IA: {backlog} pendentes")
    for quota in quotas:
        lines.append(f"- {quota['model']}: {quota['used']}/{quota['rpd']} hoje")
    freio = limites.estado_freio(session)
    freio_txt = f"Autofreio: {freio['fator']}%"
    if freio["critico"]:
        freio_txt += " (critico)"
    lines.append(freio_txt)
    recusas = session.execute(
        select(func.count()).select_from(Analysis).where(Analysis.is_product.is_(False))
    ).scalar()
    lines.append(f"Recusas da IA: {recusas}")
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
    def __init__(self, sf, http=None, sleep=time.sleep, stop_event=None):
        super().__init__(daemon=True, name="telegram-sender")
        self._sf = sf
        self._http = http or httpx.Client(timeout=30)
        self._sleep = sleep
        self._confirmed_http: dict[int, int | None] = {}
        self.stop_event = stop_event or threading.Event()
        self.last_beat_at = None  # read by the Watchdog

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
                self._sleep(min(float(retry_after), RETRY_AFTER_MAX_S))
                self._bater()
                return sent
            self._sleep(SEND_SPACING_S)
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
                notify_ops(
                    session,
                    f"Telegram recusou {MAX_TENTATIVAS_RECUSADAS} vezes o "
                    f"alerta {row.id} ({erro}); desisti dele.",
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
                self._sleep(delay)
        return False

    def _persist_transport_failure(self, notification_id: int, status: str, exc: Exception) -> None:
        with self._sf() as s:
            row = s.get(Notification, notification_id)
            row.status = status
            row.attempts += 1
            row.error = str(exc)
            transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
            s.commit()
            _log_notification_transition(*transition)

    def _send(self, token: str, notification: NotificationPayload) -> dict:
        if notification.photo_url:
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
            if data.get("ok") or (data.get("parameters") or {}).get("retry_after"):
                return data
        return _api(
            self._http,
            token,
            "sendMessage",
            _com_topico(
                {"chat_id": notification.chat_id, "text": notification.text, "parse_mode": "HTML"},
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
        notify_ops(
            session,
            (
                f"O topico {notification.topic_id} do chat {notification.chat_id} "
                f"nao aceita mensagem (fechado ou apagado): os alertas que iam "
                f"para la estao sendo descartados. As outras buscas do mesmo grupo "
                f"seguem normais. Reabra o topico no Telegram, ou aponte a busca "
                f"para outro no painel."
            ),
        )


class CommandPoller(threading.Thread):
    def __init__(self, sf, quotas_fn=None, http=None, stop_event=None):
        super().__init__(daemon=True, name="telegram-commands")
        self._sf = sf
        self._quotas_fn = quotas_fn or (lambda: [])
        self._http = http or httpx.Client(timeout=40)
        self.stop_event = stop_event or threading.Event()

    def run(self) -> None:
        while not self.stop_event.wait(1.0):
            try:
                self.step()
            except Exception:
                log.exception("erro no poller de comandos do telegram")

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
            {"offset": int(offset) + 1, "timeout": 25, "allowed_updates": ["message"]},
        )
        if not data.get("ok"):
            return
        updates = data.get("result") or []
        if not updates:
            return
        with self._sf() as s:
            for update in updates:
                message = update.get("message") or {}
                text = (message.get("text") or "").strip()
                chat_id = str((message.get("chat") or {}).get("id") or "")
                # Reply in the topic where the command was typed (none for General).
                topic_id = message.get("message_thread_id")
                if text.startswith("/status") and chat_id:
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
