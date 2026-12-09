"""O acervo tem prazo, o payload tem prazo mais curto, e o banco tem teto.

Porte do ADR 0034 do scrapper-olx-ai para o SQLite. Mora fora de `app/worker.py`
porque tem mais de um chamador (o ciclo do worker e, no futuro, o painel e o
CLI) e fora de `app/api/` porque quem apaga e o worker, nao a tela.

TUDO AQUI APAGA, e o erro so tem uma direcao: perda permanente. Por isso as
tres travas abaixo sao explicitas, e nenhuma delas depende de o chamador
lembrar de aplica-la.

**Trava 1, o piso.** Nada com menos de `max(piso_retencao_dias,
ref_window_days)` dias cai, nunca, nem sob pressao de disco.
`reference_prices` (app/ai/score.py) monta a mediana com
`Listing.first_seen_at > now - ref_window_days`: apagar dentro dessa janela
encolheria a base de comparaveis em silencio, e uma regua de preco que perde
amostra nao da erro, da nota errada. `retencao_dias` e editavel pelo painel;
`piso_retencao_dias` so existe em env, exatamente para que um clique distraido
nao possa furar a janela (ver `espaco.prazo_de_retencao`).

**Trava 2, so o inativo.** Cai anuncio `status="gone"` ou descartado. Anuncio
ativo carrega o dedup em `notifications`: apaga-lo faria a varredura seguinte
redescobri-lo como novidade, gastar uma analise de IA e reavisar no Telegram
algo que o dono ja viu.

**Trava 3, o lote.** Escritor unico e WAL nao dispensam lote pequeno: uma
transacao que apagasse dezenas de milhares de linhas seguraria o banco inteiro
enquanto a varredura tenta escrever. 500 anuncios por transacao, commit por
lote, e uma devolucao de paginas ao sistema depois de cada um.

POR QUE 120 DIAS NAO CUSTA PRECISAO, e isto e aritmetica e nao opiniao:
`ref_window_days` e 90. Do dia 91 em diante o anuncio nao entra em mediana,
nao vira comparavel e nao afeta nota nenhuma; ele ja estava morto para o motor
e so ocupava disco. Os 30 dias restantes sao margem para quem subir a janela
da regua sem lembrar deste numero.

O QUE SE PERDE JUNTO, e por que e aceitavel: o `price_history` do anuncio (a
serie de um anuncio que nao existe mais) e a linha de `notifications` (a
memoria de "isto voce ja viu"). Se o Wallapop reapresentar o mesmo id depois
de 120 dias invisivel, e anuncio novo de verdade e merece ser avisado.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from math import ceil

from sqlalchemy import and_, delete, func, null, or_, select, update
from sqlalchemy.orm import Session

from app import espaco
from app.config import Config
from app.db import devolver_paginas, utcnow
from app.models import (Analysis, Listing, ListingSearch, Notification,
                        PricePoint, SegundaOlhada, Silencio)
from app.settings_store import set_setting
from app.silencios import apagar_silencios_velhos
from app.telegram import notify_ops

log = logging.getLogger(__name__)

# 500 e nao os 2.000 da poda: la cada linha e um UPDATE de uma coluna, aqui
# cada anuncio arrasta quatro tabelas satelites, ou seja algumas milhares de
# linhas apagadas por transacao. Lote pequeno mantem curta a janela em que a
# varredura poderia esbarrar no mesmo banco.
LOTE_RETENCAO = 500
# 10.000 anuncios por rodada diaria. Vence o passivo sem monopolizar o ciclo.
#
# O TETO E EM ANUNCIOS, e nao em numero de lotes, e a diferenca ja foi um
# defeito de verdade neste arquivo: o guardiao pede uma meta pequena (3
# anuncios), e um teto em lotes traduzia isso para "um lote", que e 500.
# Contando lotes, todo orcamento menor que um lote virava um lote inteiro.
MAX_RETENCAO_POR_RODADA = 10000
# Um UPDATE de uma coluna nao tem cascata: o lote pode ser maior.
LOTE_PAYLOAD = 2000
MAX_PAYLOAD_POR_RODADA = 20000

# Repouso das faxinas. Nada aqui e urgente: um anuncio que passou de 120 dias
# pode esperar mais um.
REPOUSO_HORAS = 24
# Teto de anuncios por passagem do guardiao. Mesmo sob pressao, apagar mais que
# isto de uma vez e sinal de que a conta esta errada, nao de que o disco encheu.
TETO_MAX_POR_PASSAGEM = 20000


def _inativo():
    """O predicado de "nao esta mais a venda", identico ao de
    `app.ai.analyze._fechar_sem_ia`: fora do ar ou descartado na mao.

    Quem decide que um anuncio sumiu e a varredura completa (app/sweeps.py). A
    retencao nao reabre essa decisao, ela reage a ela.
    """
    return or_(Listing.status == "gone", Listing.discarded.is_(True))


# --- poda de payload --------------------------------------------------------


def _podar_coluna(session: Session, coluna, idade, corte,
                  maximo: int | None) -> int:
    """Zera UMA coluna de payload, em lotes, ate acabar ou bater o orcamento.

    O `UPDATE` do SQLite nao aceita `LIMIT` na compilacao padrao, dai a
    subconsulta: ela escolhe os ids do lote e o UPDATE age so sobre eles.

    `null()` e nao `None`, e a diferenca ja custou caro no projeto irmao: em
    coluna JSON o SQLAlchemy trata `None` como o VALOR JSON `null`, a coluna
    deixa de ser SQL NULL, `IS NOT NULL` continua verdadeiro, o lote seguinte
    reencontra as mesmas linhas e o laco nunca termina. Aqui as colunas sao
    `Text` e `None` bastaria, mas o `null()` diz a intencao e sobrevive a
    alguem trocar o tipo da coluna. O teste pergunta ao BANCO, nao ao Python.
    """
    total = 0
    while maximo is None or total < maximo:
        tamanho = LOTE_PAYLOAD if maximo is None else min(LOTE_PAYLOAD,
                                                          maximo - total)
        alvo = (select(Listing.id)
                .where(idade < corte, coluna.is_not(None))
                .order_by(idade)
                .limit(tamanho)
                .scalar_subquery())
        n = session.execute(
            update(Listing).where(Listing.id.in_(alvo)).values({coluna: null()}),
            execution_options={"synchronize_session": False},
        ).rowcount
        session.commit()
        total += n
        if n == 0:
            break
    if total:
        session.expunge_all()
        devolver_paginas(session)
    return total


def podar_payloads(session: Session, cfg: Config,
                   maximo: int | None = MAX_PAYLOAD_POR_RODADA) -> int:
    """Zera o JSON cru do Wallapop (`raw` e `detail_raw`) ja maduro.

    A LINHA do anuncio nao e tocada: some so o payload guardado para
    reprocessar sem gastar requisicao. Sete dias e nao zero porque quando um
    anuncio novo extrai errado, o payload cru e a unica forma de saber se a
    culpa foi do Wallapop ou do parser.

    `title`, `description` e `attrs` continuam de fora, e isso nao e
    esquecimento: sao eles que alimentam `derive` a cada rescore e as regras do portao
    (`app/lixo.py`, `app/tela.py`) a cada queda de preco. Zera-los
    degradaria nota em silencio, meses depois.

    CADA COLUNA ENVELHECE PELO PROPRIO CARIMBO, e trocar os dois criaria um
    defeito permanente:

    - `raw` por `first_seen_at`, porque e write-once no INSERT (app/sweeps.py
      grava e nunca reescreve).
    - `detail_raw` por `detail_fetched_at`, porque o redetalhe o REGRAVA em
      anuncio antigo que ainda esta vivo (`REDETALHE_DIAS`, app/sweeps.py).
      Julgado por `first_seen_at`, ele seria zerado toda manha e regravado
      toda tarde, para sempre.

    Devolve quantas colunas foram zeradas (soma das duas passagens).
    """
    corte = utcnow() - timedelta(days=cfg.poda_payload_dias)
    n_raw = _podar_coluna(session, Listing.raw, Listing.first_seen_at, corte,
                          maximo)
    n_detail = _podar_coluna(session, Listing.detail_raw,
                             Listing.detail_fetched_at, corte, maximo)
    espaco.carimbar(session, espaco.CHAVE_ULTIMA_PODA)
    session.commit()
    if n_raw or n_detail:
        log.info("faxina: payload bruto zerado (%d raw, %d detail_raw)",
                 n_raw, n_detail)
    return n_raw + n_detail


# --- retencao do acervo -----------------------------------------------------


# Tudo que pendura em `listings`, na ordem em que tem que cair. Uma tupla e
# nao uma sequencia de chamadas soltas porque ela e a FONTE UNICA da lista:
# `tests/test_retencao.py` compara este conjunto com as FKs que o proprio
# SQLite declara apontar para `listings`, entao uma tabela nova que referencie
# anuncio quebra o teste ate alguem vir aqui e decidir o que fazer com ela.
SATELITES = (PricePoint, Analysis, Notification, ListingSearch, SegundaOlhada,
             Silencio)


def apagar_anuncios(session: Session, alvo) -> int:
    """Apaga anuncios NA ORDEM QUE O BANCO EXIGE, sem commit.

    Nenhuma FK deste projeto tem `ondelete`, e `PRAGMA foreign_keys=ON` esta
    ligado em toda conexao (app/db.py): apagar `listings` antes dos satelites
    estoura com `IntegrityError`. Os filhos primeiro, portanto, e a ordem entre
    eles e livre porque nenhum referencia o outro.

    Sem CASCADE de proposito. Com cascata, um caminho futuro que esquecesse uma
    tabela a apagaria em silencio; assim ele estoura, que e o unico jeito de um
    apagador defeituoso avisar antes de virar rotina.

    `alvo` e qualquer coisa que sirva a um `IN`: a lista de ids que o lote
    materializa, ou um `select` de quem nao quer materializar. Devolve quantos
    ANUNCIOS foram apagados.
    """
    opcoes = {"synchronize_session": False}
    for satelite in SATELITES:
        session.execute(delete(satelite).where(satelite.listing_id.in_(alvo)),
                        execution_options=opcoes)
    return session.execute(delete(Listing).where(Listing.id.in_(alvo)),
                           execution_options=opcoes).rowcount


def _apagar_lote(session: Session, criterio, ordem, tamanho: int) -> int:
    """Um lote: escolhe, apaga, commita e devolve as paginas ao sistema.

    A lista de ids e materializada em Python e reusada nos CINCO deletes, em
    vez de repetir a subconsulta com LIMIT em cada um. Duas execucoes da mesma
    subconsulta podem devolver conjuntos diferentes se a varredura escrever no
    meio, e ai sobra satelite de anuncio ja apagado ou o delete de `listings`
    estoura na FK.
    """
    ids = session.scalars(
        select(Listing.id).where(*criterio).order_by(ordem).limit(tamanho)).all()
    if not ids:
        return 0
    n = apagar_anuncios(session, list(ids))
    session.commit()
    # O `synchronize_session=False` deixa os apagados vivos no mapa de
    # identidade da sessao, e ai um `session.get` seguinte devolveria uma linha
    # que nao existe mais no banco. Detachar e barato e fecha essa janela.
    session.expunge_all()
    devolver_paginas(session)
    return n


def apagar_em_lotes(session: Session, criterio, ordem,
                    maximo: int | None) -> int:
    """Repete `_apagar_lote` ate esgotar o criterio ou gastar o orcamento.

    `maximo` conta ANUNCIOS, e o ultimo lote e aparado para caber nele: o
    guardiao de teto calcula metas pequenas, e um orcamento medido em lotes
    arredondaria uma meta de 3 para o lote inteiro de 500.
    """
    total = 0
    while maximo is None or total < maximo:
        tamanho = LOTE_RETENCAO if maximo is None else min(LOTE_RETENCAO,
                                                           maximo - total)
        n = _apagar_lote(session, criterio, ordem, tamanho)
        total += n
        if n == 0:
            break
    return total


DIAS_DE_REVISAO = 60


def _fora_da_revisao():
    """O anuncio que o dono vai revisar fica: alerta comentado, calado marcado,
    ou alerta enviado ha menos de DIAS_DE_REVISAO. Sem ele a revisao perde o
    titulo, a descricao e o preco que explicam o comentario."""
    corte = utcnow() - timedelta(days=DIAS_DE_REVISAO)
    comentado = select(1).where(Notification.listing_id == Listing.id,
                                Notification.comentario.is_not(None)).exists()
    recente = select(1).where(Notification.listing_id == Listing.id,
                              Notification.status == "sent",
                              Notification.sent_at >= corte).exists()
    marcado = select(1).where(Silencio.listing_id == Listing.id,
                              or_(Silencio.comentario.is_not(None),
                                  Silencio.devia_avisar.is_not(None))).exists()
    return and_(~comentado, ~recente, ~marcado)


def _criterio_da_retencao(cfg: Config):
    """Inativo, nao visto ha mais que o prazo do acervo e fora da janela.

    `last_seen_at` para a idade do acervo: o que importa aqui e ha quanto tempo
    o anuncio nao e VISTO, nao ha quanto tempo ele foi cadastrado.

    O SEGUNDO CORTE, por `first_seen_at`, e redundante hoje e esta aqui de
    proposito. Hoje `last_seen_at >= first_seen_at` sempre (a varredura carimba
    os dois juntos no nascimento e so avanca o segundo, app/sweeps.py) e
    `prazo_de_retencao` nunca desce de `ref_window_days`, entao quem cai pelo
    primeiro corte ja esta fora da janela pelo segundo. Mas essa invariante e
    convencao de codigo, nao restricao do banco: uma importacao futura que
    preenchesse `first_seen_at` a partir de `posted_at`, ou um relogio torto,
    bastariam para quebra-la. Sem esta linha, a quebra apagaria comparaveis
    vivos que `reference_prices` (app/ai/score.py) ainda consulta, e uma regua
    de preco que perde amostra nao da erro: da nota errada. Uma condicao a mais
    numa consulta que ja tem indice e barata; o defeito e permanente.
    """
    corte = utcnow() - timedelta(days=espaco.prazo_de_retencao(cfg))
    piso = utcnow() - timedelta(days=espaco.piso_de_seguranca(cfg))
    return (_inativo(), Listing.last_seen_at < corte,
            Listing.first_seen_at < piso, _fora_da_revisao())


def aplicar_retencao(session: Session, cfg: Config,
                     maximo: int | None = MAX_RETENCAO_POR_RODADA) -> int:
    """Apaga anuncios inativos nao vistos ha mais que o prazo do acervo.

    Do mais velho para o mais novo (`order_by last_seen_at`), para que um
    orcamento esgotado deixe para tras sempre o acervo menos antigo.
    """
    n = apagar_em_lotes(session, _criterio_da_retencao(cfg),
                        Listing.last_seen_at, maximo)
    espaco.carimbar(session, espaco.CHAVE_ULTIMA_RETENCAO)
    session.commit()
    if n:
        log.info("retencao: %d anuncios apagados (inativos sem serem vistos ha "
                 "%d dias)", n, espaco.prazo_de_retencao(cfg))
    return n


def quantos_elegiveis(session: Session, cfg: Config) -> int:
    """Quantos anuncios a retencao apagaria agora. So leitura."""
    return session.scalar(
        select(func.count()).select_from(Listing)
        .where(*_criterio_da_retencao(cfg))) or 0


# --- guardiao de teto -------------------------------------------------------


@dataclass
class PassagemDoTeto:
    """O que o guardiao fez, para o worker poder avisar o dono."""

    banco_bytes: int
    teto_bytes: int
    acima_do_teto: bool
    em_repouso: bool = False
    meta: int = 0
    apagados: int = 0
    piso_bloqueou: bool = False


def guardiao_de_teto(session: Session, cfg: Config) -> PassagemDoTeto:
    """Se o banco passou do teto, apaga do mais antigo para o mais novo.

    Rede de seguranca, nao mecanismo principal: com a retencao de 120 dias o
    acervo estabiliza sozinho bem abaixo dos 5 GB. O guardiao existe para o dia
    em que o numero de buscas dobrar sem ninguem refazer a conta.

    POR PASSAGEM E NAO POR LACO, e essa e a decisao que define a funcao. O
    orcamento e calculado UMA vez, com teto de 20.000 anuncios, e no maximo uma
    passagem por dia. Um laco "apaga um lote, remede, repete ate baixar do
    teto" e a armadilha: o arquivo so encolhe quando o checkpoint do WAL passa,
    entao a medicao seguinte ainda mostraria o numero velho e o laco comeria o
    acervo inteiro perseguindo um efeito que ainda nao apareceu.

    Dois filtros no que pode cair, por razoes DIFERENTES:

    - `first_seen_at < now - piso`, e nao `last_seen_at` como na retencao. Aqui
      a coluna certa e a que `reference_prices` usa: por `last_seen_at`
      escaparia anuncio recem-cadastrado que ja morreu e ainda conta na
      mediana.
    - inativo, pelo mesmo motivo da retencao: anuncio ativo carrega o dedup.

    Se a piscina elegivel acabar antes da meta, o guardiao NAO desce o piso e
    NAO encosta em anuncio ativo: marca `piso_bloqueou` e a varredura segue.
    Parar de varrer nao e opcao, e o teto de 5 GB foi escolhido com folga de
    disco suficiente para essa escolha ser segura.
    """
    banco = espaco.tamanho_do_banco(cfg.db_path)
    teto = cfg.teto_banco_mb * espaco.MB
    if banco < teto:
        return PassagemDoTeto(banco_bytes=banco, teto_bytes=teto,
                              acima_do_teto=False)
    if espaco.em_repouso(session, espaco.CHAVE_ULTIMA_PASSAGEM_TETO,
                         REPOUSO_HORAS):
        return PassagemDoTeto(banco_bytes=banco, teto_bytes=teto,
                              acima_do_teto=True, em_repouso=True)

    total = session.scalar(select(func.count()).select_from(Listing)) or 0
    if total == 0:
        # Banco acima do teto sem nenhum anuncio nao e problema de acervo, e
        # nao ha por anuncio para dividir. Sair aqui tambem evita carimbar um
        # repouso de 24 h por uma passagem que nao fez nada.
        return PassagemDoTeto(banco_bytes=banco, teto_bytes=teto,
                              acima_do_teto=True)
    # 20% a mais que o estritamente necessario, para a passagem valer mais que
    # um dia de entrada e o guardiao nao virar rotina diaria permanente.
    por_anuncio = banco / total
    meta = min(ceil((banco - teto) / por_anuncio * 1.2), TETO_MAX_POR_PASSAGEM)

    corte = utcnow() - timedelta(days=espaco.piso_de_seguranca(cfg))
    criterio = (_inativo(), Listing.first_seen_at < corte, _fora_da_revisao())
    apagados = apagar_em_lotes(session, criterio, Listing.first_seen_at, meta)

    espaco.carimbar(session, espaco.CHAVE_ULTIMA_PASSAGEM_TETO)
    session.commit()
    log.warning("teto de espaco: banco em %d bytes contra teto de %d. Meta de "
                "%d anuncios, %d apagados (piso de %d dias).",
                banco, teto, meta, apagados, espaco.piso_de_seguranca(cfg))
    return PassagemDoTeto(banco_bytes=banco, teto_bytes=teto, acima_do_teto=True,
                          meta=meta, apagados=apagados,
                          piso_bloqueou=apagados < meta)


# --- a faxina inteira, do jeito que o worker chama --------------------------


def _tamanho_legivel(b: int) -> str:
    """Bytes com ponto de milhar e a unidade ao lado. O numero exato nunca e
    substituido pela aproximacao: foi comparando bytes que o projeto irmao
    descobriu onde o peso estava."""
    exato = f"{b:,}".replace(",", ".")
    if b >= 1024 * espaco.MB:
        return f"{exato} bytes ({b / (1024 * espaco.MB):.1f} GB)".replace(
            ".", ",", 1)
    return f"{exato} bytes ({b / espaco.MB:.0f} MB)"


def _avisar_virada_de_faixa(session: Session, faixa_agora: str, banco: int,
                            cfg: Config) -> None:
    """Avisa quando a faixa MUDA, e so entao.

    O estado mora em `settings` e nao em memoria pelo mesmo motivo do repouso
    do guardiao: cada deploy reinicia o worker, e um estado em memoria faria
    toda subida reenviar o aviso de faixa como se fosse novidade.

    O anti-spam aqui e a propria virada: uma travessia de faixa nao tem como
    inundar o chat.
    """
    anterior = espaco.lido_em(session, espaco.CHAVE_FAIXA_VIGENTE)
    if anterior == faixa_agora:
        return
    set_setting(session, espaco.CHAVE_FAIXA_VIGENTE, faixa_agora)
    if anterior is None:
        return  # primeira medicao da instalacao: nao e virada, e o comeco
    if faixa_agora == "atencao":
        notify_ops(session, (
            f"🟡 Banco de dados em {_tamanho_legivel(banco)}, acima da faixa de "
            f"atencao ({_tamanho_legivel(cfg.alerta_banco_mb * espaco.MB)}). "
            f"Nada e apagado por isto. O teto e "
            f"{_tamanho_legivel(cfg.teto_banco_mb * espaco.MB)}."))
    elif faixa_agora == "alerta":
        notify_ops(session, (
            f"🔴 Banco de dados em {_tamanho_legivel(banco)}, acima do teto de "
            f"{_tamanho_legivel(cfg.teto_banco_mb * espaco.MB)}. A partir de "
            f"agora o bot apaga o acervo mais antigo, do mais velho para o mais "
            f"novo, ate uma vez por dia. Nenhum anuncio com menos de "
            f"{espaco.piso_de_seguranca(cfg)} dias e tocado, e a varredura "
            f"continua normalmente."))
    else:
        # Voltou ao verde. Existe porque o dono precisa saber que funcionou: um
        # sistema que so fala quando piora ensina que toda mensagem dele e ma
        # noticia, e ai ninguem le as que importam.
        notify_ops(session, f"🟢 Banco de dados de volta ao normal: "
                            f"{_tamanho_legivel(banco)}.")


def faxina_de_espaco(session: Session, cfg: Config) -> None:
    """A rodada inteira: poda, retencao, faixa e guardiao. Chamada pelo worker.

    Ordem deliberada. A poda antes da retencao porque e mais barata (UPDATE de
    uma coluna contra DELETE em cinco tabelas), e as duas antes da medicao
    porque o guardiao so deve entrar em acao pelo que sobrou depois delas.

    Poda e retencao tem repouso de 24 h com carimbo no banco; a medicao nao
    tem, porque custa tres `os.stat` e e ela que da o aviso de virada de faixa.
    O repouso que limita a ACAO do guardiao mora dentro dele.
    """
    if not espaco.em_repouso(session, espaco.CHAVE_ULTIMA_PODA, REPOUSO_HORAS):
        podar_payloads(session, cfg)
    if not espaco.em_repouso(session, espaco.CHAVE_ULTIMA_RETENCAO,
                             REPOUSO_HORAS):
        apagar_silencios_velhos(session)
        session.commit()
        aplicar_retencao(session, cfg)

    banco = espaco.tamanho_do_banco(cfg.db_path)
    _avisar_virada_de_faixa(session, espaco.faixa(banco, cfg), banco, cfg)
    session.commit()

    passagem = guardiao_de_teto(session, cfg)
    if passagem.apagados:
        notify_ops(session, (
            f"🧹 Espaco: {passagem.apagados} anuncios antigos apagados para o "
            f"banco voltar ao teto ({_tamanho_legivel(passagem.banco_bytes)} "
            f"contra {_tamanho_legivel(passagem.teto_bytes)}). So acervo "
            f"inativo com mais de {espaco.piso_de_seguranca(cfg)} dias, do mais "
            f"velho para o mais novo. A varredura nao parou."), rotina=True)
    if passagem.piso_bloqueou and not espaco.em_repouso(
            session, espaco.CHAVE_AVISO_DO_PISO, REPOUSO_HORAS):
        espaco.carimbar(session, espaco.CHAVE_AVISO_DO_PISO)
        notify_ops(session, (
            f"⚠️ Espaco: o banco esta em "
            f"{_tamanho_legivel(passagem.banco_bytes)}, acima do teto, e nao ha "
            f"mais acervo antigo o bastante para apagar (o piso e "
            f"{espaco.piso_de_seguranca(cfg)} dias, e abaixo dele o que se "
            f"perde e a regua que compara os precos). A varredura continua. "
            f"Aumente o teto no painel ou libere disco."))
    session.commit()
