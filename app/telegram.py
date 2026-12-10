"""Telegram: renderizacao dos alertas, fila persistida no banco, remetente e /status."""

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
# teto da espera pedida pelo Telegram, abaixo do limite do watchdog
RETRY_AFTER_MAX_S = 300

# Erros que são do TÓPICO, e não do chat. A distinção existe porque o RAIO da
# consequência é outro: um fórum concentra num chat só o que antes eram N
# grupos, então tratar tópico fechado como chat morto calaria TODAS as buscas
# do grupo. Estes três são permanentes — o tópico não reabre sozinho.
FALHAS_DE_TOPICO = (
    "message thread not found",
    "topic_closed",
    "topic_deleted",
)

# Pedido que o Telegram recusa (400/403) e repetido igual, recusa igual: depois
# desse numero de tentativas a linha desiste em vez de girar para sempre.
MAX_TENTATIVAS_RECUSADAS = 3
_CODIGOS_DE_RECUSA = (400, 403)

# Destino de chat removido ou inacessivel nao se recupera com espera. As frases
# sao as respostas especificas do Bot API, mantidas separadas das falhas de
# topico porque um topico fechado ainda merece o alarme proprio abaixo.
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
    """Registra somente os identificadores operacionais de uma transicao."""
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
    """O tópico gravado nesta chave do painel, ou None se não houver/for lixo.

    Guardado como texto (`settings.value` é texto e quem escreve é o painel) e
    convertido aqui, uma vez só. Valor impossível vira None em vez de exceção:
    o efeito é o alerta sair na raiz do grupo — visível e inofensivo — enquanto
    levantar aqui derrubaria o enfileiramento da varredura inteira.
    """
    bruto = (get_setting(session, chave) or "").strip()
    try:
        valor = int(bruto)
    except ValueError:
        return None
    # `> 0` e não `or None`: 0 é o pedido de raiz e negativo é lixo — os dois
    # viram None, que é a raiz do grupo, visível e inofensiva.
    return valor if valor > 0 else None


def _topico_global(session) -> int | None:
    return _topico_de_setting(session, "telegram_topic_id")


def resolve_route(session, search: Search) -> tuple[str | None, int | None]:
    """Destino desta busca: (chat_id, topic_id).

    O tópico é o único dos dois que NÃO herda o global de forma independente, e
    a exceção é o ponto mais fácil de errar deste arquivo: um
    `message_thread_id` só existe dentro do chat em que nasceu. Busca com chat
    PRÓPRIO que herdasse o tópico global mandaria o id de um grupo para dentro
    de outro, e o Telegram responde "message thread not found" — falha de
    destino PERMANENTE, que cala aquela busca para sempre.

    Por isso o tópico só cai para o global quando o CHAT também cai: os dois
    andam juntos ou nenhum anda.
    """
    if search.chat_id:
        return search.chat_id, search.telegram_topic_id or None
    chat = get_setting(session, "telegram_chat_id") or None
    # `is None`, e não `or`: a coluna com 0 é o pedido EXPLÍCITO de falar na
    # raiz, e `or` o trataria como ausente, herdando o tópico global — o
    # oposto do que o dono pediu. `0` significa raiz em todo o resto do
    # código (`_topico_de_setting`, `_com_topico`), e tem de significar aqui
    # também. O `or None` no fim normaliza o 0 para o None que os
    # chamadores esperam.
    topico = search.telegram_topic_id
    if topico is None:
        topico = _topico_global(session)
    return chat, topico or None


def _com_topico(payload: dict, topico) -> dict:
    """Acrescenta `message_thread_id` ao payload — e só quando há tópico.

    A chave TEM que ficar AUSENTE na raiz do grupo: `message_thread_id: null`
    não é o mesmo que não mandar nada, e num grupo comum (sem fórum) o Telegram
    recusa a mensagem inteira.

    A conversão para inteiro mora aqui, na única borda que fala com a API. O
    valor chega de três origens com formatos diferentes — coluna Integer do
    banco, texto de `settings` e texto de formulário — e centralizar impede que
    o "42 " com espaço de um campo colado no painel vire destino inválido.
    Lixo irrecuperável vira raiz do grupo, que é visível e inofensivo, em vez de
    exceção no meio do laço de envio.

    Devolve um dicionário NOVO: `_send` monta o payload do `sendPhoto` e o do
    `sendMessage` a partir da mesma base, e mutar contaminaria o segundo.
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
    """A lista `defects` do payload da extracao, ou vazia."""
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


# Desconto sobre a mediana a partir do qual o aviso pede cuidado. Nao cala:
# so avisa. Caso real (01/12/2026): iPhone 15 Pro Max "como nuevo" a 50% da
# mediana, que horas depois virou "para piezas" no titulo.
DESCONTO_SUSPEITO = 0.40


def linha_da_traseira(search: Search, listing: Listing, analysis: Analysis) -> str | None:
    """iPhone com a traseira trincada: o teto que vale para ele.

    Substitui o "Pedir X EUR para chegar ao teto" (06/12/2026): o dono achou
    a conta dispensavel. O que muda a decisao e saber que, com o defeito, ele
    paga menos.
    """
    if search.teto_eur is None or not traseira_trincada(search, listing, analysis):
        return None
    teto, _margem = teto_e_margem(search, listing, analysis)
    return f"⚠️ Traseira trincada: seu teto cai para {teto:.0f}€"


def _linha_da_ficha(analysis: Analysis) -> str | None:
    """Armazenamento e bateria, quando o vendedor disse (aparelhos)."""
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
    """A linha do vendedor; nunca omite que a consulta ficou inconclusiva.

    `quando` e o dia do anuncio, em que o veredito e medido (o mesmo da porta
    do funil); `agora` so serve para escrever "ha N dias" para quem le.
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
        # abaixo de 7 dias a conta e suspeita mesmo com vendas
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
    """Como a nota da busca foi montada, mais km rodados e distancia."""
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


# Estado lido pela IA, em portugues. `unknown` e vazio nao aparecem: nao dizem
# nada a quem le. `pecas` e `defeito_grave` nem chegam a avisar.
ESTADOS = {
    "novo": "novo",
    "excelente": "como novo",
    "bom": "bom estado",
    "regular": "estado regular",
    "defeito_leve": "defeito leve",
}

# Ate quanto o anuncio e "da regiao": da para ver pessoalmente (07/12/2026,
# o dono mora longe da capital; fora disso todo aviso tem envio, e a distancia nao
# muda a decisao).
RAIO_PESSOAL_KM = 50


def _linha_do_modelo(listing: Listing, analysis: Analysis) -> str | None:
    """Modelo lido, estado, armazenamento e bateria numa linha so."""
    from app.products import get_profile

    partes = []
    chave = (
        analysis.variant_key if analysis.ref_kind == "exact" else analysis.fallback_key
    ) or analysis.variant_key
    if chave:
        rotulo = get_profile(analysis.profile_key).label(chave)
        # O titulo ja dizendo o modelo inteiro, repetir e ruido.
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
    """Preco e a regua que o decidiu (a mesma mediana da nota)."""
    linha = f"<b>{listing.price:.0f}€</b>"
    if analysis.ref_price is None or analysis.discount_pct is None:
        return linha
    pct = round(analysis.discount_pct * 100)
    lado = "abaixo" if pct >= 0 else "acima"
    return f"{linha} · {abs(pct)}% {lado} da mediana ({analysis.ref_price:.0f}€)"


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
    """O aviso enxuto (07/12/2026): so o que muda a decisao de comprar.

    Saiu o que todo aviso repetia ou nao dizia nada: envio, cidade, views,
    favs, "cabe no teto", estado desconhecido e o vendedor quando esta ok.
    Distancia so aparece quando da para ir ver pessoalmente; o vendedor, so
    quando e suspeito.
    """
    title = html.escape(listing.title)
    regras = avaliar(search, listing, analysis)
    nota = analysis.score if regras is None else regras.nota(analysis.score)
    lines = []
    if realert:
        # So quem JA recebeu o anuncio ve este cabecalho (T1.16).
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
    if regras is None or regras.distancia_km is None:
        distancia = _distancia_do_anuncio(listing, origem)
        if distancia is not None and distancia <= RAIO_PESSOAL_KM:
            lugar = html.escape(listing.city) + ", " if listing.city else ""
            lines.append(f"📍 {lugar}a {distancia} km: dá para ver pessoalmente")
    veredito, _motivo = avalia_vendedor(seller, data_do_anuncio(listing))
    if veredito == SUSPEITO:
        lines.append(linha_do_vendedor(seller, quando=data_do_anuncio(listing)))
    return "\n".join(lines)


def origem_do_dono(session) -> tuple[float, float] | None:
    """O centro regional salvo no painel, ou None: sem ele nao ha distancia."""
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


# Estados em que a linha da irma ja avisou, ou ainda vai avisar. `failed` e
# `filtered` nao chegaram ao dono e por isso nao seguram ninguem.
_AVISO_VIVO = ("waiting_seller", "pending", "sending", "sent", "delivery_unknown")


def _irma_ja_avisou(
    session, listing: Listing, search: Search, propria: Notification | None
) -> bool:
    """Outra busca da mesma familia (origem e locais) e dona deste anuncio?

    Dona e quem avisou por ULTIMO: ela segue realertando a queda de preco e as
    irmas calam. Dona pausada ou arquivada nao realerta mais, entao a irma
    assume quando a queda desde aquele aviso chega a `price_drop_pct`.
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


def enqueue_alert(
    session,
    listing: Listing,
    analysis: Analysis,
    reason: str,
    search: Search,
    realert: bool = False,
) -> None:
    """Enfileira o alerta, reutilizando a linha do par (anuncio, busca) se ela
    ja existir (T1.16): o indice unico da migracao 007 exige que toda escrita
    aqui seja um upsert, nunca um insert cego, ou a segunda notificacao do
    mesmo par (reabertura, realerta) quebraria a trava de unicidade.
    """
    chat_id, topic_id = resolve_route(session, search)
    if not chat_id:
        # Linha sem destino não tem como ser entregue: ela só entupiria a fila
        # e queimaria as tentativas por anúncio. Quando o chat for
        # configurado no painel, o próximo gatilho deste par enfileira normal.
        log.info("Sem chat de destino p/ busca %s — alerta nao enfileirado", search.id)
        return
    prev = _previous_price(session, listing.id) if reason == "price_drop" else None
    vendedor = session.get(Seller, listing.seller_id) if listing.seller_id else None
    agora = utcnow()
    fresco = vendedor is not None and vendedor.visto_em >= agora - timedelta(days=VALIDADE_DIAS)
    pronto = fresco and (
        vendedor.situacao == "sumiu"
        or not precisa_das_vendas(vendedor.registrado_em, agora)
        or vendedor.vendas is not None
    )
    espera = bool(listing.seller_id) and not pronto
    erro_vendedor = (
        "missing_id"
        if not listing.seller_id
        else "not_found"
        if fresco and vendedor.situacao == "sumiu"
        else None
    )
    # Os `return` antecipados (irma ja avisou) vem ANTES da reserva abaixo:
    # depois dela, sair cedo deixaria a linha provisoria do par gravada.
    existing = (
        session.execute(
            select(Notification).where(
                Notification.listing_id == listing.id, Notification.search_id == search.id
            )
        )
        .scalars()
        .first()
    )
    # Aqui, e nao nos quatro chamadores: e o ponto unico por onde todo alerta
    # passa.
    if _irma_ja_avisou(session, listing, search, existing):
        return
    if existing is not None and existing.status == "sent" and not realert:
        # Ja avisado: so a queda de preco real (`realert=True`, com o cabecalho
        # de queda) volta a falar. Repontuacao, novo retrato ou reserva que
        # caiu nao reenviam como "novo" (09/12/2026).
        return
    if erro_vendedor == "not_found" and existing is None:
        # Conta apagada (07/12/2026): o anuncio morreu junto ou e golpe que o
        # Wallapop ja derrubou. Nao avisa.
        log.info("Vendedor sumiu; alerta de %s nao enfileirado", listing.id)
        registrar_silencio(session, listing, search, analysis, MOTIVO_CONTA_APAGADA)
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
    # Reserva a linha do par ANTES de decidir (onda 9). Com a IA e a varredura
    # em threads separadas, as duas podem enfileirar o mesmo par juntas: ler
    # primeiro deixava as duas verem "nao existe", e o INSERT da segunda
    # estourava o indice unico e levava no rollback o resto do lote dela. O
    # `INSERT ... ON CONFLICT DO NOTHING` espera a trava de escrita do SQLite;
    # quando ela chega, a linha da outra ja esta gravada e a releitura abaixo
    # a encontra. O status provisorio nunca e visto: daqui ate o fim da funcao
    # nao ha `return` com a linha reservada, e ela sai preenchida.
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
    existing = (
        session.execute(
            select(Notification)
            .where(Notification.listing_id == listing.id, Notification.search_id == search.id)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .first()
    )
    if not reservada and existing.status in ("waiting_seller", "sending", "delivery_unknown"):
        # Repontuar o mesmo anuncio nao pode reiniciar seu prazo de espera.
        # Uma entrega reservada ou ambigua tambem nunca volta para a fila aqui.
        return
    existing.chat_id = chat_id
    existing.topic_id = topic_id
    existing.reason = reason
    # Motivo do portao agora; o comentario e a foto do alerta anterior ficam.
    existing.motivo = explica_alvo(search, listing, analysis)[1]
    existing.text = text
    existing.photo_url = listing.image_url
    regras = avaliar(search, listing, analysis)
    existing.score = analysis.score if regras is None else regras.nota(analysis.score)
    existing.price_at = listing.price
    existing.status = "waiting_seller" if espera else "pending"
    existing.created_at = agora
    existing.seller_deadline_at = agora + timedelta(seconds=120) if espera else None
    existing.seller_next_attempt_at = agora if espera else None
    existing.seller_attempts = 0
    existing.seller_error_kind = erro_vendedor
    existing.attempts = 0
    existing.error = None
    existing.sent_at = None
    existing.telegram_message_id = None


def notify_ops(session, text: str, rotina: bool = False) -> bool:
    """Enfileira notificacao para o grupo de ops. O texto armazenado eh
    html-escapado aqui, e a pagina Sistema depende disso (renderiza com | safe).

    `rotina=True` manda para o tópico de ROTINA, e não para o de alarmes.
    O critério: alarme é o que está quebrado AGORA — e a mensagem que declara
    o fim disso, porque o par que abre e o que fecha tem de ficar junto, ou o
    leitor vê o problema e nunca a solução. Rotina é o bot trabalhando com
    nada quebrado. Rotina diária num canal de alarme é exatamente como o
    alarme deixa de ser lido.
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
    # Resumo curto do silencio contavel (T1.19, ADR 0024/0029): as mesmas
    # fontes da aba /status, so que em duas linhas em vez de tabelas.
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
        self.last_beat_at = None  # lido pelo Watchdog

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
        # Uma resposta positiva nunca volta ao HTTP: repete somente o commit.
        for notification_id, message_id in list(self._confirmed_http.items()):
            self._persist_sent(notification_id, message_id)
        with self._sf() as s:
            token = get_setting(s, "telegram_token")
            if not token:
                return 0
            ids = (
                s.execute(
                    select(Notification.id)
                    .where(Notification.status == "pending")
                    # Quem ja falhou vai para o fim: linha envenenada nao segura o
                    # alerta novo.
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
        sent = 0
        for notification_id in ids:
            self._bater()
            notification = self._reserve(notification_id)
            if notification is None:
                continue
            try:
                data = self._send(token, notification)
            except (httpx.ConnectError, httpx.PoolTimeout) as exc:
                # A conexao nao chegou a enviar uma requisicao.
                self._persist_transport_failure(notification_id, "pending", exc)
            except (httpx.TransportError, ValueError) as exc:
                self._persist_transport_failure(notification_id, "delivery_unknown", exc)
            else:
                if data["ok"]:
                    result = data.get("result")
                    message_id = result.get("message_id") if isinstance(result, dict) else None
                    self._persist_sent(notification_id, message_id)
                    sent += 1
                else:
                    retry_after = (data.get("parameters") or {}).get("retry_after")
                    with self._sf() as s:
                        row = s.get(Notification, notification_id)
                        if retry_after:
                            row.status = "pending"
                        else:
                            row.attempts += 1
                            erro = str(data.get("description") or "falha")
                            row.error = erro
                            if _falha_e_do_topico(erro) and row.topic_id is not None:
                                row.status = "failed"
                                self._alarme_de_topico(s, row)
                            elif _falha_e_permanente_de_chat(erro):
                                row.status = "failed"
                            elif (
                                data.get("error_code") in _CODIGOS_DE_RECUSA
                                and row.attempts >= MAX_TENTATIVAS_RECUSADAS
                            ):
                                # Pedido que o Telegram recusa (400/403): esperar
                                # nao conserta. Sem teto a linha voltava a cada
                                # volta e, com score alto, segurava o alerta novo.
                                row.status = "failed"
                                if row.reason != "ops":
                                    # Linha de ops sem aviso, para nao fazer laco.
                                    notify_ops(
                                        s,
                                        f"Telegram recusou "
                                        f"{MAX_TENTATIVAS_RECUSADAS} vezes o "
                                        f"alerta {row.id} ({erro}); desisti dele.",
                                    )
                            else:
                                row.status = "pending"
                        transition = (
                            row.id,
                            row.status,
                            row.seller_error_kind,
                            row.telegram_message_id,
                        )
                        s.commit()
                        _log_notification_transition(*transition)
                    if retry_after:
                        # Com teto: um pedido de espera maior que o limite
                        # do watchdog derrubaria o processo, que voltaria,
                        # levaria outro 429 e cairia de novo.
                        self._sleep(min(float(retry_after), RETRY_AFTER_MAX_S))
                        self._bater()
                        return sent
            self._sleep(SEND_SPACING_S)
        return sent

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
        """Avisa ops que um tópico ficou mudo — uma vez por dia, por destino.

        A chave inclui o TÓPICO, e não só o chat: com fórum, dois tópicos do
        mesmo chat são destinos diferentes, e uma chave por chat calaria o
        aviso do segundo. Mesmo padrão do `_alert_once` do worker.

        O chat NÃO é adiado nem marcado: as outras buscas do mesmo fórum
        seguem enviando. É a diferença entre um tópico fechado e um bot
        expulso do grupo.
        """
        chat_ops = get_setting(session, "error_chat_id")
        topico_ops = _topico_de_setting(session, "error_topic_id")
        if str(notification.chat_id) == str(chat_ops) and notification.topic_id == topico_ops:
            # O alarme não cabe dentro do que quebrou: enfileirá-lo aqui só
            # produziria outra linha falhada. Log é o que sobra.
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
                # Responde DENTRO do tópico em que o comando foi digitado: no
                # fórum, mandar a resposta para a raiz do grupo é entregá-la
                # noutro lugar do que o de quem perguntou. Comando no tópico
                # General chega sem `message_thread_id`, e aí a raiz é o certo.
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
