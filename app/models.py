"""Tabelas. Filas persistidas: Analysis(status=pending) e Notification(status=pending)."""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, Text, func, text
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db import utcnow


def _params(api_params: str | None) -> dict:
    """`api_params` como dict; vazio ou torto vira `{}`."""
    try:
        dados = json.loads(api_params or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


class Base(DeclarativeBase):
    pass


class Search(Base):
    __tablename__ = "searches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    url: Mapped[str]
    api_params: Mapped[str]  # JSON dict dos parametros da API
    chat_id: Mapped[str] = mapped_column(default="")
    # O tópico do fórum em que esta busca fala, dentro de `chat_id` (ou do
    # chat global, quando `chat_id` é vazio). TRÊS estados, e eles não se
    # confundem:
    #   NULL → "não escolhi": HERDA o tópico global — e só quando o `chat_id`
    #          também é vazio, porque um `message_thread_id` só existe dentro
    #          do grupo em que nasceu (ver `app.telegram.resolve_route`). É
    #          também a única condição que autoriza a criação automática de
    #          tópico. NULL NÃO é raiz.
    #   0    → "raiz do grupo", dito de propósito pelo dono: fala fora de
    #          qualquer tópico, e nada pode reinterpretar isso como ausência.
    #   N    → o tópico N.
    # Em Python e em Jinja, `0` e `None` são AMBOS falsos: todo `or`, `if not
    # x` e `{% if not %}` sobre esta coluna é suspeito, e foi um `or` desses
    # que produziu o defeito em produção no projeto irmão (scrapper-olx-ai,
    # correção 9314caa). Escreva `is None` / `is not None`.
    # Integer, e não String como o `chat_id` vizinho: o `message_thread_id` é
    # o id da mensagem que abriu o tópico, sempre numérico e pequeno. O
    # `chat_id` é texto por causa do `-100...` de supergrupo; aqui o banco
    # pode recusar lixo, e é melhor que recuse.
    telegram_topic_id: Mapped[int | None] = mapped_column(default=None)
    interval_minutes: Mapped[int] = mapped_column(default=5)
    min_score: Mapped[int] = mapped_column(default=70)
    # --- Alvo comercial (spec dos alvos de compra, 30/08/2026) ---------------
    # O portao de alerta (app.ai.portao.no_alvo) pergunta duas coisas que a
    # busca sozinha nunca soube responder: "e o produto que eu quero?" e "cabe
    # no que eu pago?". As respostas moram AQUI, na busca, e nao no perfil de
    # produto: perfil e conhecimento sobre o produto, teto e variantes sao do
    # dono e mudam sem deploy.
    #
    # Teto em euros, INTEIRO (nao ha centavo em teto de negociacao). NULL nao
    # e zero: NULL significa "sem teto, so o score decide", que e exatamente o
    # portao de hoje; `0` seria "nada passa pelo preco", dito de proposito.
    # Como no `telegram_topic_id` vizinho, todo `or` e `if not x` sobre esta
    # coluna e suspeito — escreva `is None` / `is not None`.
    teto_eur: Mapped[int | None] = mapped_column(default=None)
    # Margem de negociacao, em % sobre o teto. Abaixo do teto o preco decide
    # sozinho; entre o teto e o teto+margem o score confirma. So e lido quando
    # ha teto.
    margem_pct: Mapped[int] = mapped_column(default=25)
    # Padroes de chave de variante que esta busca aceita, separados por virgula
    # ou quebra de linha. `*` e curinga; padrao iniciado por `!` e NEGATIVO e
    # vence os positivos. Ex.:
    #     gen_*playstation_5_slim*, !*digital*, !*lector_sin*
    # Vazio = qualquer variante (o portao de hoje). Padrao e nao lista fechada
    # porque a capacidade multiplica as chaves no perfil de catalogo e porque
    # no perfil generico a chave e montada pela IA e varia de anuncio para
    # anuncio: lista fechada nasceria velha.
    variantes_permitidas: Mapped[str] = mapped_column(Text, default="")
    # A busca de que esta e a versao LOCAL (`app/busca_local.py`); NULL e uma
    # busca comum. A origem e as locais dela formam uma "familia", e a familia
    # avisa cada anuncio uma vez so (`app.telegram.enqueue_alert`). Sem chave
    # estrangeira: busca nunca e apagada, so arquivada.
    origem_id: Mapped[int | None] = mapped_column(default=None)
    # Conjunto de regras do dono para o anuncio (`app/preferencias.py`): vetos e
    # pontos por fato, km rodados e distancia. Vazio = sem regras.
    regras: Mapped[str] = mapped_column(String(30), default="",
                                        server_default="")
    # A trava do envio e da BUSCA, e nao global (migracao 018): para carro ela
    # e absurda, nenhum carro tem envio. Desde a migracao 022 ela nao e mais
    # coluna: e lida do filtro `is_shippable=true` dos parametros, que vem da
    # URL colada (`urlmap` traduz o `shipping=true` do site). Uma fonte so: o
    # campo separado podia discordar da URL, e quem decidia era o campo.
    @hybrid_property
    def exige_envio(self) -> bool:
        return _params(self.api_params).get("is_shippable") == "true"

    @exige_envio.inplace.setter
    def _exige_envio_setter(self, valor: bool) -> None:
        params = _params(self.api_params)
        if valor:
            params["is_shippable"] = "true"
        else:
            params.pop("is_shippable", None)
        self.api_params = json.dumps(params, ensure_ascii=False)

    @exige_envio.inplace.expression
    @classmethod
    def _exige_envio_expression(cls):
        return func.coalesce(
            func.json_extract(cls.api_params, "$.is_shippable"), "") == "true"

    # Cala o anuncio de vendedor SUSPEITO (a regra mora em
    # `app.ai.vendedor.avalia_vendedor`). Padrao True desde 24/11/2026
    # (migracao 023): o dono preferiu calar e desligar por busca quando
    # quiser ver tudo. E por busca, e nao global, pela mesma razao do
    # `exige_envio` vizinho: o risco de conta nova e enorme num PS5 de 300 EUR
    # e irrelevante num lote de cabos.
    bloquear_vendedor_suspeito: Mapped[bool] = mapped_column(default=True)
    price_drop_pct: Mapped[int] = mapped_column(default=10)
    # notify_enabled=False -> busca SENSOR (porte do ADR 0006 do scrapper-olx-ai):
    # varre, persiste e repontua normalmente, mas NUNCA enfileira
    # Notification. Papel: manter a mediana larga quando os canais de alerta
    # sao buscas estreitas (sem o sensor, a mediana das variantes de
    # fronteira enviesa e os descontos somem). O gate mora so no
    # enfileiramento (app.ai.analyze.should_notify), nunca na varredura nem
    # na pontuacao.
    notify_enabled: Mapped[bool] = mapped_column(default=True)
    # notify_backlog=False -> o acervo que a busca encontra ANTES de terminar
    # o proprio baseline fica calado; so alerta o que nasce depois dele.
    # notify_backlog=True libera o acervo tambem. Depois que a baseline
    # termina (baseline_done=True) este campo deixa de valer: tudo que vem
    # dai em diante alerta normalmente.
    notify_backlog: Mapped[bool] = mapped_column(default=False)
    # Perfil de produto desta busca (app/products). E daqui que sai o perfil do
    # anuncio, carimbado na primeira busca que o viu e nunca reclassificado.
    profile_key: Mapped[str] = mapped_column(String(12), default="generico")
    active: Mapped[bool] = mapped_column(default=True)
    archived: Mapped[bool] = mapped_column(default=False)
    baseline_done: Mapped[bool] = mapped_column(default=False)
    last_incremental_at: Mapped[datetime | None] = mapped_column(default=None)
    # DOIS relogios para a varredura completa, e eles medem coisas diferentes:
    # `last_full_sweep_at` e o INICIO da ultima varredura completa e serve de
    # prova de cobertura (o anuncio visto depois dele ainda esta la, e e assim
    # que o `gone` e decidido); `full_sweep_done_at` e o FIM dela e serve de
    # agenda (uma volta por dia). Um campo so obrigaria a escolher entre marcar
    # como morto o anuncio que a propria busca acabou de ver (carimbando o fim)
    # e disparar uma segunda volta completa no mesmo dia quando a varredura
    # atravessa a meia-noite retomada (carimbando o inicio).
    last_full_sweep_at: Mapped[datetime | None] = mapped_column(default=None)
    full_sweep_done_at: Mapped[datetime | None] = mapped_column(default=None)
    # Bloqueio POR BUSCA (T1.17): um 403 numa varredura pausa so a busca que o
    # levou, com escala de 300/900/3600 s, e as demais seguem. Bloqueio numa
    # busca so costuma ser a consulta azarada, nao o IP barrado; o alerta de
    # ops espera TODAS as buscas paradas, que e o sinal do bloqueio de verdade.
    blocked_until: Mapped[datetime | None] = mapped_column(default=None)
    block_level: Mapped[int] = mapped_column(default=0)
    # Onde a ultima varredura completa parou, em JSON: o cursor da API, a hora
    # em que ela COMECOU (o carimbo de cobertura, que a retomada precisa
    # preservar) e quantas paginas ja leu. Nulo quando nao ha varredura pela
    # metade.
    full_sweep_cursor: Mapped[str | None] = mapped_column(Text, default=None)
    # Horizonte pendente da incremental. Separado da completa porque a
    # incremental continua consultando o topo enquanto drena paginas antigas.
    incremental_sweep_cursor: Mapped[str | None] = mapped_column(Text, default=None)
    # `remaining_documents` do cursor da ultima varredura completa: quantos
    # anuncios o Wallapop diz ter para esta busca. None e "nao sei", nunca zero.
    total_remoto: Mapped[int | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Listing(Base):
    __tablename__ = "listings"

    id: Mapped[str] = mapped_column(primary_key=True)  # id do Wallapop
    title: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    price: Mapped[float]
    currency: Mapped[str] = mapped_column(default="EUR")
    attrs: Mapped[str] = mapped_column(default="{}")  # JSON marca/modelo/etc
    # Os payloads CRUS da plataforma, guardados para reprocessar sem gastar
    # requisicao: `raw` e o item da busca (write-once, a busca devolve o mesmo
    # item a cada varredura e regravar so gastaria escrita) e `detail_raw` e o
    # detalhe, que e a requisicao cara e nao se repete de graca.
    raw: Mapped[str | None] = mapped_column(Text, default=None)
    detail_raw: Mapped[str | None] = mapped_column(Text, default=None)
    detail_fetched_at: Mapped[datetime | None] = mapped_column(default=None)
    model_key: Mapped[str | None] = mapped_column(default=None)
    condition: Mapped[str | None] = mapped_column(default=None)
    shipping: Mapped[bool | None] = mapped_column(default=None)  # None = desconhecido
    refurbished: Mapped[bool] = mapped_column(default=False)
    reserved: Mapped[bool] = mapped_column(default=False)
    city: Mapped[str | None] = mapped_column(default=None)
    seller_id: Mapped[str | None] = mapped_column(default=None)
    views: Mapped[int] = mapped_column(default=0)
    favorites: Mapped[int] = mapped_column(default=0)
    web_url: Mapped[str] = mapped_column(default="")
    image_url: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="active")  # active | gone
    discarded: Mapped[bool] = mapped_column(default=False)
    detail_fetched: Mapped[bool] = mapped_column(default=False)
    posted_at: Mapped[datetime | None] = mapped_column(default=None)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_listings_status", Listing.status)
Index("ix_listings_model_key", Listing.model_key)
# Onda C (revisao 033). O backfill de vendedor pega o ativo mais novo a cada
# 2 min; os dois parciais cobrem so quem ainda tem payload cru para a poda.
Index("ix_listings_status_first_seen", Listing.status, Listing.first_seen_at)
Index("ix_listings_raw_pendente", Listing.first_seen_at,
      sqlite_where=text("raw IS NOT NULL"))
Index("ix_listings_detail_raw_pendente", Listing.detail_fetched_at,
      sqlite_where=text("detail_raw IS NOT NULL"))


class Seller(Base):
    """O vendedor por tras do anuncio, em cache por VENDEDOR e nao por anuncio.

    Existe por um padrao medido: em 03/09/2026 varios alertas de PS5 vinham de
    conta criada perto da data do anuncio e sem nenhuma venda concluida. O caso
    limite esta gravado em `tests/fixtures/user_profile.json` — aquele vendedor
    criou a conta 12 MINUTOS antes de publicar o anuncio, com zero vendas.

    Cache por vendedor porque `registrado_em` nunca muda e `vendas` muda
    devagar, enquanto o mesmo vendedor aparece em varios anuncios: consultar
    por anuncio pagaria varias vezes, em orcamento anti-ban, pela mesma
    resposta. Medido no acervo: 4.717 anuncios com detalhe para 3.274
    vendedores distintos.
    """

    __tablename__ = "sellers"

    id: Mapped[str] = mapped_column(primary_key=True)  # user_id do Wallapop
    # TRES estados, e nenhum `or` pode confundi-los (mesma disciplina do
    # `Search.telegram_topic_id`):
    #   NULL -> NAO PERGUNTEI (a consulta falhou, ou o atalho pulou o /stats)
    #   0    -> a API respondeu ZERO: nunca vendeu, nunca foi avaliado
    #   N    -> o numero.
    # Confundir NULL com 0 faz a regra acusar de golpe justamente o vendedor
    # que ela nao conseguiu medir. Escrever `is None`, nunca `not x`.
    registrado_em: Mapped[datetime | None] = mapped_column(default=None)
    vendas: Mapped[int | None] = mapped_column(default=None)
    avaliacoes: Mapped[int | None] = mapped_column(default=None)
    denuncias: Mapped[int | None] = mapped_column(default=None)
    nota: Mapped[float | None] = mapped_column(default=None)
    tipo: Mapped[str | None] = mapped_column(default=None)  # normal | professional
    # ok | sumiu | erro. `sumiu` e o 404 do /users/{id}, e e SINAL, nao falha:
    # conta apagada ou banida depois de anunciar. Medido: o vendedor do
    # primeiro item da fixture de busca de 06/08/2026 ja tinha sumido em
    # 03/09/2026.
    situacao: Mapped[str] = mapped_column(default="ok")
    # O veredito de `app.ai.vendedor.avalia_vendedor`, MATERIALIZADO.
    #
    # Existe por uma razao unica: a mediana precisa excluir o vendedor suspeito
    # dentro de uma consulta SQL (`app.ai.score.reference_prices`), e a regra e
    # Python. As duas saidas ruins seriam reescrever a regra em SQL (segunda
    # copia, o defeito que o `portao` existe para matar) ou trazer milhares de
    # ids para a memoria a cada analise.
    #
    # Quem tem o objeto na mao NAO le esta coluna: a mensagem do Telegram e a
    # porta do funil chamam `avalia_vendedor` direto, e assim leem o veredito de
    # AGORA. Esta coluna e o retrato de `visto_em`, e envelhece com ele — uma
    # conta marcada suspeita que completa 30 dias so deixa de ser excluida da
    # mediana na proxima releitura (ate 7 dias). E impreciso para o lado seguro:
    # excluir demais nao inventa comparavel nenhum.
    veredito: Mapped[str | None] = mapped_column(default=None)
    # Payloads crus, mesma razao do `Listing.raw`: a normalizacao de hoje
    # descarta o que uma regra de amanha vai querer (validacoes de email e
    # telefone, KYC, nivel de atividade), e sem o cru so uma nova requisicao os
    # traz de volta.
    perfil_raw: Mapped[str | None] = mapped_column(Text, default=None)
    stats_raw: Mapped[str | None] = mapped_column(Text, default=None)
    # Quando este retrato foi tirado. E o TTL: vencido, o vendedor e
    # reconsultado na proxima vez que um anuncio dele passar pelo detalhe.
    visto_em: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_sellers_visto_em", Seller.visto_em)
Index("ix_sellers_veredito", Seller.veredito)


class ListingSearch(Base):
    """Associacao N:N: o mesmo anuncio pode ser coberto por varias buscas.

    O anuncio e global (a extracao e sobre o anuncio, nao sobre a busca) e e
    aqui que mora o que e por busca: quando aquele par nasceu e quando aquela
    busca viu o anuncio pela ultima vez (o que decide o "gone" da varredura
    completa).
    """

    __tablename__ = "listing_searches"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"),
                                            primary_key=True)
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"),
                                           primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    # True quando o par nasceu enquanto a busca lia o acervo inicial. Esse
    # vínculo nunca deve transformar uma análise de sensor em alerta de backlog.
    discovered_in_baseline: Mapped[bool] = mapped_column(default=False)


Index("ix_listing_searches_search", ListingSearch.search_id)


class PricePoint(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    price: Mapped[float]
    observed_at: Mapped[datetime] = mapped_column(default=utcnow)


# Sem este indice, apagar um anuncio lia o historico inteiro para conferir a
# chave estrangeira (migracao 031).
Index("ix_price_history_listing_id", PricePoint.listing_id)


class Analysis(Base):
    """A analise de um anuncio: o que a IA extraiu e o que o codigo derivou.

    A separacao e o contrato do desenho (ADR 0008 da OLX): `extracted` guarda o
    payload BRUTO do LLM e nunca e recalculado, e todas as colunas derivadas
    (chave de variante, condicao, confianca) saem dele por codigo
    deterministico. Melhorar a corroboracao corrige o historico inteiro sem
    gastar cota, porque a derivacao roda de novo de graca.
    """

    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    trigger: Mapped[str]  # new | price_drop | sensor_baseline
    # pending | done | failed | skipped ("skipped" e o anuncio que nasceu fora
    # do escopo do perfil ou que a IA recusou: ele nao volta para a fila)
    status: Mapped[str] = mapped_column(default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    last_provider: Mapped[str | None] = mapped_column(default=None)
    price_at: Mapped[float | None] = mapped_column(default=None)
    # perfil da primeira busca que viu o anuncio, nunca reclassificado
    profile_key: Mapped[str | None] = mapped_column(String(12), default=None)
    # None enquanto a extracao nao rodou; False e a IA dizendo que o anuncio
    # nao e o produto do perfil, e o motivo dela mora em `extracted`
    is_product: Mapped[bool | None] = mapped_column(default=None)
    # JSON: payload bruto do LLM + `evidence` + `assumed` + `unknown` +
    # `flags` + `refused_reason`
    extracted: Mapped[str] = mapped_column(Text, default="{}")
    variant_key: Mapped[str | None] = mapped_column(String(80), default=None)
    fallback_key: Mapped[str | None] = mapped_column(String(60), default=None)
    condition: Mapped[str | None] = mapped_column(default=None)
    confidence: Mapped[float | None] = mapped_column(default=None)
    # a regua de preco que a T1.13 calcula: qual mediana, de quantos anuncios,
    # de que natureza (exact | fallback | none | carona | ambiguous)
    ref_price: Mapped[float | None] = mapped_column(default=None)
    ref_count: Mapped[int | None] = mapped_column(default=None)
    ref_kind: Mapped[str | None] = mapped_column(String(12), default=None)
    discount_pct: Mapped[float | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    score_version: Mapped[int | None] = mapped_column(default=None)
    # historico sem uso: a tela /listings/review saiu na onda B (12/2026)
    # Feedback do modo sombra. E puramente diagnostico: score e limiar sao
    # COPIAS do instante da avaliacao, nunca entradas da regua de pontuacao.
    human_verdict: Mapped[str | None] = mapped_column(String(4), default=None)
    human_note: Mapped[str | None] = mapped_column(Text, default=None)
    evaluated_at: Mapped[datetime | None] = mapped_column(default=None)
    evaluation_score: Mapped[int | None] = mapped_column(default=None)
    evaluation_min_score: Mapped[int | None] = mapped_column(default=None)
    # historico do juiz premium, que saiu em 11/2026: ninguem le nem grava.
    # As colunas ficam para dar para voltar a imagem anterior sem migracao.
    deal_confirmed: Mapped[bool | None] = mapped_column(default=None)
    confirm_reason: Mapped[str | None] = mapped_column(Text, default=None)
    confirm_model: Mapped[str | None] = mapped_column(default=None)
    confirmed_at: Mapped[datetime | None] = mapped_column(default=None)
    confirm_count: Mapped[int] = mapped_column(default=0)
    verdict: Mapped[str] = mapped_column(Text, default="")
    risk_flags: Mapped[str] = mapped_column(Text, default="[]")  # JSON list[str]
    provider: Mapped[str | None] = mapped_column(default=None)
    error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    analyzed_at: Mapped[datetime | None] = mapped_column(default=None)
    scored_at: Mapped[datetime | None] = mapped_column(default=None)


Index("ix_analyses_status", Analysis.status)
# A fila da repontuacao (`repontuar_pendentes`). Comeca por `status` para o
# SQLite escolhe-lo mesmo sem ANALYZE (revisao 033).
Index("ix_analyses_repontuacao", Analysis.status, Analysis.score_version,
      Analysis.score, Analysis.ref_kind, Analysis.scored_at)
# A ultima analise de cada anuncio (`_ULTIMA_ANALISE`, app/ai/score.py). Sem
# ele a regua lia a tabela inteira por comparavel (revisao 021).
Index("ix_analyses_listing_id", Analysis.listing_id, Analysis.id)
# As duas chaves sao o agrupamento da mediana: sem indice, cada anuncio
# analisado varre a tabela inteira duas vezes para achar os comparaveis dele.
Index("ix_analyses_variant_key", Analysis.variant_key)
Index("ix_analyses_fallback_key", Analysis.fallback_key)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"), default=None)
    # nulo nas linhas anteriores a N:N (e nos avisos de ops, que nao tem busca)
    search_id: Mapped[int | None] = mapped_column(ForeignKey("searches.id"),
                                                  default=None)
    chat_id: Mapped[str]
    # SNAPSHOT do tópico no instante do enfileiramento, pela mesma razão do
    # `chat_id` ao lado: mudar o tópico no painel não pode reescrever o
    # destino do que já está na fila — nem do que já foi enviado, que é a
    # memória de dedup.
    topic_id: Mapped[int | None] = mapped_column(default=None)
    reason: Mapped[str]  # new | price_drop | ops
    text: Mapped[str]
    photo_url: Mapped[str | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    price_at: Mapped[float | None] = mapped_column(default=None)
    attempts: Mapped[int] = mapped_column(default=0)
    # waiting_seller | pending | sending | sent | delivery_unknown | failed | filtered
    status: Mapped[str] = mapped_column(default="pending")
    error: Mapped[str | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)
    seller_deadline_at: Mapped[datetime | None] = mapped_column(default=None)
    seller_next_attempt_at: Mapped[datetime | None] = mapped_column(default=None)
    seller_attempts: Mapped[int] = mapped_column(default=0)
    seller_error_kind: Mapped[str | None] = mapped_column(String(32), default=None)
    telegram_message_id: Mapped[int | None] = mapped_column(default=None)
    # historico do juiz premium (ver `Analysis.deal_confirmed`)
    juiz_no_envio: Mapped[str | None] = mapped_column(String(12), default=None)
    # Onda B (12/2026): revisao dos alertas pelo dono, so no painel.
    # O motivo do portao no instante do aviso (`explica_alvo`).
    motivo: Mapped[str | None] = mapped_column(default=None)
    comentario: Mapped[str | None] = mapped_column(Text, default=None)
    comentado_em: Mapped[datetime | None] = mapped_column(default=None)
    # None (nao tentou) | ok | falhou | apagada. Arquivo em app/fotos.py.
    foto_status: Mapped[str | None] = mapped_column(String(8), default=None)


Index("ix_notifications_status", Notification.status)
# Anti-spam ESTRUTURAL (T1.16, porte de reaberturas.py da OLX): uma linha por
# par (anuncio, busca), nunca duas. E este indice que obriga
# app.telegram.enqueue_alert a reutilizar a linha existente (upsert) em vez de
# inserir de novo a cada notificacao, o que e o que torna o realerta de queda
# de preco possivel sem duplicar mensagem. NULL e distinto em toda comparacao
# no SQLite, entao as linhas antigas (sem search_id) e os avisos de ops (sem
# anuncio) nunca colidem entre si.
Index("ix_notifications_listing_search", Notification.listing_id,
     Notification.search_id, unique=True)


class Silencio(Base):
    """Anuncio abaixo do teto (ou na banda) que NAO alertou, e por que.

    Uma linha por par (anuncio, busca), por upsert (`app/silencios.py`). So
    a faixa de preco que interessa entra; o resto do acervo nao deixa rastro.
    """
    __tablename__ = "silencios"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"))
    motivo: Mapped[str]
    price_at: Mapped[float | None] = mapped_column(default=None)
    score: Mapped[int | None] = mapped_column(default=None)
    criado_em: Mapped[datetime] = mapped_column(default=utcnow)
    atualizado_em: Mapped[datetime] = mapped_column(default=utcnow)
    comentario: Mapped[str | None] = mapped_column(Text, default=None)
    devia_avisar: Mapped[bool | None] = mapped_column(default=None)
    comentado_em: Mapped[datetime | None] = mapped_column(default=None)


Index("ix_silencios_par", Silencio.listing_id, Silencio.search_id, unique=True)
Index("ix_silencios_search_id", Silencio.search_id)
Index("ix_silencios_atualizado_em", Silencio.atualizado_em)


class ProviderState(Base):
    __tablename__ = "provider_state"

    model: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[str]  # YYYY-MM-DD no fuso da cota do provedor (dia_da_cota)
    used: Mapped[int] = mapped_column(default=0)


class AiUso(Base):
    """Resultado de cada chamada de IA, somado por dia, modelo, cadeia e motivo.

    `provider_state` so diz quantas requisicoes da cota foram GASTAS; esta
    tabela diz o que cada uma RENDEU ("ok") ou por que falhou ("timeout",
    "http_503", "cota_dia", "malformada", ...). Nasceu em 24/11/2026: o 3.8
    Flash gastava a cota inteira do dia sem entregar nenhum julgamento, e nada
    no banco nem no log dizia por que. Tambem soma os tokens, porque o recurso
    escasso do nivel gratuito sao as requisicoes, nao os tokens.
    """
    __tablename__ = "ai_uso"

    dia: Mapped[str] = mapped_column(primary_key=True)  # dia_da_cota
    modelo: Mapped[str] = mapped_column(primary_key=True)
    cadeia: Mapped[str] = mapped_column(primary_key=True)
    resultado: Mapped[str] = mapped_column(primary_key=True)
    n: Mapped[int] = mapped_column(default=0)
    tokens_entrada: Mapped[int] = mapped_column(default=0)
    tokens_saida: Mapped[int] = mapped_column(default=0)
    tokens_pensamento: Mapped[int] = mapped_column(default=0)
    # onda D: parte da entrada vinda do cache do Google, e quantos anuncios
    # foram nas chamadas. `cadeia` passa a ser "analyze/<perfil>".
    tokens_cache: Mapped[int] = mapped_column(default=0)
    anuncios: Mapped[int] = mapped_column(default=0)
    segundos: Mapped[float] = mapped_column(default=0.0)
    # a chamada mais demorada do grupo: e o pior caso, e nao a media, que
    # decide o tempo limite sem cortar resposta (26/11/2026)
    segundos_max: Mapped[float] = mapped_column(default=0.0)
    ultimo_detalhe: Mapped[str | None] = mapped_column(default=None)
    ultimo_em: Mapped[datetime | None] = mapped_column(default=None)


class SegundaOlhada(Base):
    """Historico da segunda olhada, que rodou em modo sombra em 11/2026.

    Ninguem grava nem le: a tabela fica para dar para voltar a imagem anterior
    sem migracao, e a purga ainda apaga as linhas junto com o anuncio.
    `analysis_id` sem FK de proposito: a purga apaga os satelites de `listings`
    em qualquer ordem.
    """
    __tablename__ = "segunda_olhada"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"))
    analysis_id: Mapped[int]
    status: Mapped[str] = mapped_column(String(8))
    tentativas: Mapped[int] = mapped_column(default=0)
    modelo: Mapped[str | None] = mapped_column(default=None)
    fotos: Mapped[int] = mapped_column(default=0)
    achados: Mapped[str] = mapped_column(Text, default="[]")  # JSON
    motivos: Mapped[str] = mapped_column(default="")
    resumo: Mapped[str] = mapped_column(Text, default="")
    versao: Mapped[int] = mapped_column(server_default=text("1"))
    olhado_at: Mapped[datetime] = mapped_column(default=utcnow)


Index("ix_segunda_olhada_analysis_id", SegundaOlhada.analysis_id, unique=True)
Index("ix_segunda_olhada_listing_id", SegundaOlhada.listing_id)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(default="")


class CustomProfile(Base):
    """Perfil de produto criado pelo painel, sem codigo (migracao 011, T1.20).

    Roda sobre o motor de `app/products/motor.py`, o mesmo do perfil generico:
    o que esta linha carrega e DADO (vocabulario, textos, piso), nunca logica
    (`app/products/declarativo.montar`).

    `key` vira o PREFIXO de toda chave de produto do perfil, e por isso tem o
    mesmo limite de `Search.profile_key` e `Analysis.profile_key`
    (`String(12)`): o prefixo come espaco do limite da chave grossa, e o que
    for cortado sai do modelo, que e o que identifica o produto.
    """

    __tablename__ = "custom_profiles"

    key: Mapped[str] = mapped_column(String(12), primary_key=True)
    display_name: Mapped[str]
    display_name_plural: Mapped[str | None] = mapped_column(default=None)
    noun: Mapped[str | None] = mapped_column(default=None)
    prompt_rules: Mapped[str | None] = mapped_column(Text, default=None)
    # JSON guardado como TEXTO, e nao no tipo JSONB da OLX (so existe em
    # Postgres): mesmo padrao ja usado em Listing.attrs e Analysis.risk_flags.
    # `sinonimos` e um objeto ({"de": "para", ...}); `ruido` e `acompanha` sao
    # listas (["token", ...]). `app/products/declarativo.py` e quem le e
    # escreve este formato.
    sinonimos: Mapped[str | None] = mapped_column(Text, default=None)
    ruido: Mapped[str | None] = mapped_column(Text, default=None)
    acompanha: Mapped[str | None] = mapped_column(Text, default=None)
    ref_price_floor_eur: Mapped[int | None] = mapped_column(default=None)
    example_url: Mapped[str | None] = mapped_column(Text, default=None)
    # Desativar, nunca apagar: o anuncio guarda o `profile_key` de quem o
    # coletou e nunca e reclassificado, entao apagar o perfil deixaria aquele
    # acervo sendo lido com o catalogo errado, em silencio. Sem leitor nem
    # escritor ainda nesta tarefa (a T1.20 so cria); fica pronta para a tarefa
    # que trouxer o painel de edicao/desativacao.
    ativo: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str | None] = mapped_column(default=None)


class ProfileOverride(Base):
    """O que o painel sobrescreve de um perfil DE CODIGO (migracao 011).

    Colunas abertas junto com `custom_profiles` para a tarefa que trouxer a
    edicao completa do painel nao precisar de outra migracao; a T1.20 nao tem
    leitor nem escritor desta tabela (so cria a coluna `custom_profiles`).
    Coluna nula = usa o valor do codigo; apagar a linha restaura o perfil
    original.
    """

    __tablename__ = "profile_overrides"

    profile_key: Mapped[str] = mapped_column(String(12), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(default=None)
    display_name_plural: Mapped[str | None] = mapped_column(default=None)
    example_url: Mapped[str | None] = mapped_column(Text, default=None)
    prompt_rules: Mapped[str | None] = mapped_column(Text, default=None)
    ref_price_floor_eur: Mapped[int | None] = mapped_column(default=None)
    # JSON guardado como TEXTO (migracao 012, T1.21): lista de
    # {"gatilho": "regex", "texto": "..."}. Ao contrario dos campos acima,
    # nao entra direto no `dataclasses.replace` do perfil efetivo: precisa
    # ser COMPILADO (`app/products/overrides.compilar_blocos`), e um gatilho
    # que nao compila e ignorado (com o erro guardado), nunca derruba o
    # perfil inteiro.
    prompt_blocks: Mapped[str | None] = mapped_column(Text, default=None)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str | None] = mapped_column(default=None)
