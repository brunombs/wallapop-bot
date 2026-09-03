"""Telegram: renderizacao dos alertas, fila persistida no banco, remetente e /status."""
from __future__ import annotations

import html
import json
import logging
import threading
import time
from datetime import datetime

import httpx
from sqlalchemy import func, select

from app import limites
from app.ai.confirm import AVISO_SEM_JUIZ, juiz_no_envio, saiu_sem_juiz
from app.db import today_madrid, utcnow
from app.ai.vendedor import DESCONHECIDO, SUSPEITO, avalia_vendedor, idade_em_dias
from app.models import Analysis, Listing, Notification, PricePoint, Search, Seller
from app.settings_store import get_setting, set_setting

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org/bot{token}/{method}"
SEND_SPACING_S = 3.0

# Erros que são do TÓPICO, e não do chat. A distinção existe porque o RAIO da
# consequência é outro: um fórum concentra num chat só o que antes eram N
# grupos, então tratar tópico fechado como chat morto calaria TODAS as buscas
# do grupo. Estes três são permanentes — o tópico não reabre sozinho.
FALHAS_DE_TOPICO = (
    "message thread not found",
    "topic_closed",
    "topic_deleted",
)


def _falha_e_do_topico(erro: str | None) -> bool:
    return bool(erro) and any(t in erro.lower() for t in FALHAS_DE_TOPICO)


def _api(http, token: str, method: str, payload: dict) -> dict:
    resp = http.post(API_BASE.format(token=token, method=method), json=payload)
    try:
        return resp.json()
    except Exception:
        return {"ok": False, "description": f"HTTP {resp.status_code}"}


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
    data = _api(http, token, "sendMessage", {
        "chat_id": chat_id, "text": "Teste do bot Wallapop: funcionou."})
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


def _linha_de_preco(listing: Listing, analysis: Analysis) -> str:
    """O preco com a REGUA que o decidiu, quando ela existe.

    A mediana e o desconto vem da analise (`ref_price`/`discount_pct`), e nao de
    uma segunda estatistica calculada na hora do envio: o alerta tem de mostrar
    exatamente o numero que produziu a nota. Duas reguas divergentes seriam o
    pior dos mundos, porque a que aparece no Telegram nao seria a que filtrou.

    O rotulo do modelo vem do PERFIL, que e quem sabe traduzir a chave
    (`iphone_13_pro_256` -> "iPhone 13 Pro 256GB"), e a chave mostrada e a que
    de fato virou mediana: a fina no `exact`, a grossa no `fallback`.
    """
    linha = f"<b>{listing.price:.0f}€</b>"
    if analysis.ref_price is None or analysis.discount_pct is None:
        return linha
    from app.products import get_profile

    chave = (analysis.variant_key if analysis.ref_kind == "exact"
             else analysis.fallback_key)
    rotulo = get_profile(analysis.profile_key).label(chave)
    pct = round(analysis.discount_pct * 100)
    # "-3% abaixo" nao e portugues: acima da mediana o alerta diz acima.
    lado = "abaixo" if pct >= 0 else "acima"
    return (f"{linha} (mediana {analysis.ref_price:.0f}€ de "
            f"{html.escape(rotulo)}, {abs(pct)}% {lado}, "
            f"amostra {analysis.ref_count or 0})")


def linha_do_vendedor(seller: Seller | None,
                      agora: datetime | None = None) -> str | None:
    """A linha do vendedor, ou None quando nao ha o que dizer.

    Vendedor `desconhecido` NAO GERA LINHA. A coleta e melhor esforco e falha
    por motivos banais (balde do dia cheio, timeout, conta que sumiu); uma
    linha dizendo "nao sei" apareceria na maioria dos alertas dos primeiros
    dias e treinaria o olho a pular justamente o lugar onde o aviso mora.
    """
    agora = agora or utcnow()
    veredito, _motivo = avalia_vendedor(seller, agora)
    if veredito == DESCONHECIDO:
        return None
    partes = []
    if veredito == SUSPEITO:
        idade = idade_em_dias(seller.registrado_em, agora)
        dias = max(0, int(idade))
        quando = "hoje" if dias == 0 else f"ha {dias} dia{'s' if dias > 1 else ''}"
        partes.append(f"conta criada {quando} "
                      f"({seller.registrado_em:%d/%m/%Y}), nenhuma venda")
    else:
        partes.append(f"desde {seller.registrado_em:%m/%Y}")
        if seller.vendas is not None:
            partes.append(f"{seller.vendas} vendas")
        if seller.nota:
            partes.append(f"nota {seller.nota:.1f}")
    prefixo = "⚠️ Vendedor" if veredito == SUSPEITO else "Vendedor"
    return f"{prefixo}: " + ", ".join(partes)


def render_alert(listing: Listing, analysis: Analysis, reason: str,
                 search: Search, prev_price: float | None = None,
                 realert: bool = False, seller: Seller | None = None) -> str:
    title = html.escape(listing.title)
    lines = []
    if realert:
        # So quem JA recebeu o anuncio ve este cabecalho (T1.16): reabrir uma
        # linha falhada (`reason="price_drop"` sem `realert`) e um envio
        # normal que so por acaso menciona a queda, nao uma REpeticao.
        lines.append("🔻 PRECO CAIU")
    lines.append(f"{_emoji(analysis.score)} <b>{analysis.score}/100</b> "
                 f"<a href=\"{html.escape(listing.web_url, quote=True)}\">{title}</a>")
    lines.append(_linha_de_preco(listing, analysis))
    if reason == "price_drop":
        if prev_price:
            lines.append(f"Queda de preco: {prev_price:.0f}€ para {listing.price:.0f}€")
        else:
            lines.append("Queda de preco")
    if analysis.condition:
        lines.append(f"Estado: {html.escape(analysis.condition)}")
    # Os defeitos moram no payload da extracao, e nao numa coluna propria: eles
    # sao o que o LLM disse, e o payload bruto e o unico lugar onde o que ele
    # disse nao se mistura com o que o codigo derivou depois.
    defects = [str(d) for d in (defeitos_extraidos(analysis) or [])]
    if defects:
        lines.append("Defeitos: " + html.escape("; ".join(defects)))
    red_flags = json.loads(analysis.risk_flags or "[]")
    if red_flags:
        lines.append("Alertas: " + html.escape("; ".join(red_flags)))
    extras = []
    if listing.shipping:
        extras.append("envio disponivel")
    if listing.city:
        extras.append(html.escape(listing.city))
    extras.append(f"{listing.views} views, {listing.favorites} favs")
    lines.append(" | ".join(extras))
    vendedor = linha_do_vendedor(seller)
    if vendedor:
        lines.append(vendedor)
    if analysis.verdict:
        lines.append(html.escape(analysis.verdict))
    # Fonte UNICA do aviso (T1.14, ADR 0029 da OLX): `saiu_sem_juiz` e o mesmo
    # calculo que decide o carimbo `Notification.juiz_no_envio` em
    # `enqueue_alert`, para os dois nunca divergirem.
    if saiu_sem_juiz(analysis, search, listing):
        lines.append(AVISO_SEM_JUIZ)
    return "\n".join(lines)


def _previous_price(session, listing_id: str) -> float | None:
    rows = session.execute(
        select(PricePoint.price)
        .where(PricePoint.listing_id == listing_id)
        .order_by(PricePoint.observed_at.desc(), PricePoint.id.desc())
        .limit(2)).scalars().all()
    return rows[1] if len(rows) == 2 else None


def enqueue_alert(session, listing: Listing, analysis: Analysis,
                  reason: str, search: Search, realert: bool = False) -> None:
    """Enfileira o alerta, reutilizando a linha do par (anuncio, busca) se ela
    ja existir (T1.16): o indice unico da migracao 007 exige que toda escrita
    aqui seja um upsert, nunca um insert cego, ou a segunda notificacao do
    mesmo par (reabertura, realerta) quebraria a trava de unicidade.
    """
    chat_id, topic_id = resolve_route(session, search)
    if not chat_id:
        # Linha sem destino não tem como ser entregue: ela só entupiria a fila
        # e queimaria as 5 tentativas por anúncio. Quando o chat for
        # configurado no painel, o próximo gatilho deste par enfileira normal.
        log.info("Sem chat de destino p/ busca %s — alerta nao enfileirado",
                 search.id)
        return
    prev = _previous_price(session, listing.id) if reason == "price_drop" else None
    vendedor = (session.get(Seller, listing.seller_id)
                if listing.seller_id else None)
    text = render_alert(listing, analysis, reason, search,
                        prev_price=prev, realert=realert, seller=vendedor)
    existing = session.execute(select(Notification).where(
        Notification.listing_id == listing.id,
        Notification.search_id == search.id)).scalars().first()
    if existing is None:
        session.add(Notification(listing_id=listing.id, search_id=search.id,
                                 chat_id=chat_id, topic_id=topic_id,
                                 reason=reason, text=text,
                                 photo_url=listing.image_url,
                                 score=analysis.score, price_at=listing.price,
                                 juiz_no_envio=juiz_no_envio(analysis)))
        return
    existing.chat_id = chat_id
    existing.topic_id = topic_id
    existing.reason = reason
    existing.text = text
    existing.photo_url = listing.image_url
    existing.score = analysis.score
    existing.price_at = listing.price
    existing.juiz_no_envio = juiz_no_envio(analysis)
    existing.status = "pending"
    existing.attempts = 0
    existing.error = None
    existing.sent_at = None


def notify_ops(session, text: str, rotina: bool = False) -> None:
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
        return
    topico = _topico_de_setting(
        session, "rotina_topic_id" if rotina else "error_topic_id")
    session.add(Notification(chat_id=chat, topic_id=topico, reason="ops",
                             text=html.escape(text)[:3900]))


def build_status_text(session, quotas: list[dict]) -> str:
    searches = session.execute(select(Search).where(
        Search.archived.is_(False))).scalars().all()
    backlog = session.execute(select(func.count()).select_from(Analysis).where(
        Analysis.status == "pending")).scalar()
    lines = ["<b>Status do bot Wallapop</b>"]
    for search in searches:
        state = "ativa" if search.active else "pausada"
        last = (search.last_incremental_at.strftime("%d/%m %H:%M")
                if search.last_incremental_at else "nunca")
        lines.append(f"- {html.escape(search.name)}: {state}, "
                     f"ultima varredura {last} UTC")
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
    recusas = session.execute(select(func.count()).select_from(Analysis).where(
        Analysis.is_product.is_(False))).scalar()
    vetos = session.execute(select(func.count()).select_from(Analysis).where(
        Analysis.deal_confirmed.is_(False))).scalar()
    lines.append(f"Recusas da IA: {recusas} | Vetos premium: {vetos}")
    return "\n".join(lines)


class TelegramSender(threading.Thread):
    def __init__(self, sf, http=None, sleep=time.sleep, stop_event=None):
        super().__init__(daemon=True, name="telegram-sender")
        self._sf = sf
        self._http = http or httpx.Client(timeout=30)
        self._sleep = sleep
        self.stop_event = stop_event or threading.Event()

    def run(self) -> None:
        while not self.stop_event.wait(2.0):
            try:
                self.step()
            except Exception:
                log.exception("erro no remetente do telegram")

    def step(self) -> int:
        with self._sf() as s:
            token = get_setting(s, "telegram_token")
            if not token:
                return 0
            ids = s.execute(
                select(Notification.id)
                .where(Notification.status.in_(("pending", "delivery_unknown")))
                .order_by(Notification.score.desc().nullslast(),
                          Notification.created_at)
                .limit(5)).scalars().all()
        sent = 0
        for notification_id in ids:
            with self._sf() as s:
                notification = s.get(Notification, notification_id)
                # A API do Telegram não oferece uma chave de idempotência. Se
                # o processo morrer depois do HTTP, mas antes do commit final,
                # não há como saber se o alerta chegou. Persistimos essa janela
                # antes da chamada e, por decisão de produto, reenviamos depois.
                notification.status = "delivery_unknown"
                s.commit()
                data = self._send(token, notification)
                if data.get("ok"):
                    notification.status = "sent"
                    notification.sent_at = utcnow()
                    notification.error = None
                    sent += 1
                    s.commit()
                else:
                    retry_after = (data.get("parameters") or {}).get("retry_after")
                    if retry_after:
                        notification.status = "pending"
                        s.commit()
                        self._sleep(float(retry_after))
                        return sent
                    notification.attempts += 1
                    erro = str(data.get("description") or "falha")
                    notification.error = erro
                    # `and topic_id is not None` porque erro de tópico numa
                    # linha SEM tópico é outro problema, e o diagnóstico
                    # erraria. Falha de tópico é permanente: insistir 5 vezes
                    # só atrasa o resto da fila.
                    if _falha_e_do_topico(erro) and notification.topic_id is not None:
                        notification.status = "failed"
                        self._alarme_de_topico(s, notification)
                    else:
                        # Falhas não classificadas podem ser temporárias (rede,
                        # 5xx, rate limit sem retry_after). Tentativas servem ao
                        # diagnóstico, não para descartar definitivamente.
                        notification.status = "pending"
                    s.commit()
            self._sleep(SEND_SPACING_S)
        return sent

    def _send(self, token: str, notification: Notification) -> dict:
        if notification.photo_url:
            data = _api(self._http, token, "sendPhoto", _com_topico({
                "chat_id": notification.chat_id,
                "photo": notification.photo_url,
                "caption": notification.text,
                "parse_mode": "HTML"}, notification.topic_id))
            if data.get("ok") or (data.get("parameters") or {}).get("retry_after"):
                return data
        return _api(self._http, token, "sendMessage", _com_topico({
            "chat_id": notification.chat_id,
            "text": notification.text,
            "parse_mode": "HTML"}, notification.topic_id))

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
        if (str(notification.chat_id) == str(chat_ops)
                and notification.topic_id == topico_ops):
            # O alarme não cabe dentro do que quebrou: enfileirá-lo aqui só
            # produziria outra linha falhada. Log é o que sobra.
            log.error("O proprio topico de alarmes (%s/%s) nao aceita mensagem",
                      chat_ops, topico_ops)
            return
        chave = f"alarme_topico:{notification.chat_id}:{notification.topic_id}"
        if get_setting(session, chave) == today_madrid():
            return
        set_setting(session, chave, today_madrid())
        notify_ops(session, (
            f"O topico {notification.topic_id} do chat {notification.chat_id} "
            f"nao aceita mensagem (fechado ou apagado): os alertas que iam "
            f"para la estao sendo descartados. As outras buscas do mesmo grupo "
            f"seguem normais. Reabra o topico no Telegram, ou aponte a busca "
            f"para outro no painel."))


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
        data = _api(self._http, token, "getUpdates", {
            "offset": int(offset) + 1, "timeout": 25,
            "allowed_updates": ["message"]})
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
                    s.add(Notification(chat_id=chat_id, topic_id=topic_id,
                                       reason="ops",
                                       text=build_status_text(s, self._quotas_fn())))
            set_setting(s, "tg_offset", str(updates[-1]["update_id"]))
            s.commit()
