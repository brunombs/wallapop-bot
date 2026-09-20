"""Coleta e cache do perfil do vendedor.

Separado de `app.ai.vendedor` de proposito: la mora a REGRA (pura, sem banco e
sem rede), aqui mora a IDA ATE O WALLAPOP e a persistencia. Misturar as duas
tornaria a regra intestavel sem banco, que e justamente o que o `portao`
ensinou a nao fazer.

Tres compromissos, e nenhum deles e detalhe:

1. **Melhor esforco, sempre.** Falha de rede, balde esgotado ou conta sumida
   deixam o vendedor desconhecido, e o alerta sai igual. Nenhuma porta do funil
   pode passar a depender de um dado que pode faltar — o carimbo e um extra,
   nao um pre-requisito.
2. **Requisicao FORA de transacao.** A consulta pode levar dezenas de segundos
   (fila anti-ban de 2 a 4 s por requisicao, mais retentativa). Feita com a
   sessao aberta, ela seguraria o lock de escrita do SQLite por todo esse
   tempo, e o resto do bot pararia junto. As sessoes aqui sao curtas: uma para
   decidir a quem perguntar, outra para gravar.
3. **Cache por VENDEDOR.** `registrado_em` nunca muda e `vendas` muda devagar,
   enquanto o mesmo vendedor aparece em varios anuncios (medido no acervo:
   4.717 anuncios com detalhe para 3.274 vendedores distintos). Consultar por
   anuncio pagaria varias vezes, em orcamento anti-ban, pela mesma resposta.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import select

from app import limites
from app.ai.vendedor import SUSPEITO, avalia_vendedor, precisa_das_vendas
from app.db import MADRID, utcnow
from app.models import Listing, Seller
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopNotFound

log = logging.getLogger(__name__)

# Mesma validade do re-detalhe (`sweeps.REDETALHE_DIAS`), e pela mesma razao:
# depois de uma semana os contadores ja nao descrevem o vendedor de hoje. A
# data de registro nao envelhece, mas as vendas sim.
VALIDADE_DIAS = 7


class SellerQuotaExhausted(WallapopError):
    """A chamada nao saiu porque a cota diaria de vendedores acabou."""


EstadoVendedor = Literal["ready", "not_found", "temporary_failure",
                        "quota_exhausted", "missing_id"]


@dataclass(frozen=True)
class ResultadoVendedor:
    estado: EstadoVendedor
    seller_id: str | None


def _de_epoch_ms(ms) -> datetime | None:
    """Milissegundos de epoch -> datetime naive em UTC (padrao do projeto).

    Ausente devolve None, NUNCA a epoch: zero aqui viraria uma conta de 1970,
    ou seja, velhissima — exatamente o veredito oposto ao seguro.
    """
    if not isinstance(ms, (int, float)):
        return None
    return datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None)


def _vencido(vendedor: Seller, agora: datetime) -> bool:
    return vendedor.visto_em < agora - timedelta(days=VALIDADE_DIAS)


def _a_consultar(session, listing_ids: list[str], agora: datetime) -> list[str]:
    """Os vendedores destes anuncios que ainda precisam de consulta.

    Deduplicado: dois anuncios do mesmo vendedor valem uma pergunta so.
    """
    if not listing_ids:
        return []
    seller_ids = session.execute(
        select(Listing.seller_id).where(
            Listing.id.in_(listing_ids),
            Listing.seller_id.is_not(None))).scalars().all()
    pendentes: list[str] = []
    for seller_id in dict.fromkeys(seller_ids):  # ordem estavel, sem repeticao
        vendedor = session.get(Seller, seller_id)
        if vendedor is None or _vencido(vendedor, agora):
            pendentes.append(seller_id)
    return pendentes


def _retrato(client, seller_id: str, agora: datetime,
             retrato: dict | None = None) -> tuple[EstadoVendedor, dict | None]:
    """Consulta o que falta e preserva o perfil se apenas stats falhar.

    Deixa `WallapopBlocked` SUBIR: e ela que aciona o freio anti-ban no worker
    (`limites.registrar_bloqueio`). Engolida aqui, o bot seguiria batendo no
    mesmo ritmo depois de um 403, que e o oposto do que o freio existe para
    fazer.
    """
    if retrato is None:
        try:
            perfil = client.user_profile(seller_id)
        except WallapopNotFound:
            return "not_found", {"situacao": "sumiu"}
        except WallapopBlocked:
            raise
        except SellerQuotaExhausted:
            return "quota_exhausted", None
        except WallapopError as exc:
            log.warning("perfil do vendedor %s falhou: %s", seller_id, exc)
            return "temporary_failure", None
        retrato = {
            "situacao": "ok",
            "registrado_em": _de_epoch_ms(perfil.get("registrado_em_ms")),
            "tipo": perfil.get("tipo"),
            "perfil_raw": perfil.get("raw"),
        }
    # O ATALHO: com 30 dias ou mais a conta nunca e suspeita, saiba-se ou nao o
    # numero de vendas. O limiar mora em `app.ai.vendedor`, fonte unica: um
    # numero solto aqui faria o atalho pular justamente a consulta que
    # decidiria.
    if not precisa_das_vendas(retrato["registrado_em"], agora):
        return "ready", retrato
    try:
        stats = client.user_stats(seller_id)
    except WallapopBlocked:
        raise
    except SellerQuotaExhausted:
        return "quota_exhausted", retrato
    except WallapopError as exc:
        # O perfil ja veio; grava so ele. `vendas` fica NULL ("nao perguntei"),
        # e a regra devolve `desconhecido` em vez de acusar.
        log.warning("stats do vendedor %s falharam: %s", seller_id, exc)
        return "temporary_failure", retrato
    retrato.update(vendas=stats.get("vendas"), avaliacoes=stats.get("avaliacoes"),
                   denuncias=stats.get("denuncias"), nota=stats.get("nota"),
                   stats_raw=stats.get("raw"))
    return ("ready" if retrato["vendas"] is not None else "temporary_failure"), retrato


def _grava(session, seller_id: str, retrato: dict, agora: datetime) -> None:
    vendedor = session.get(Seller, seller_id)
    if vendedor is None:
        vendedor = Seller(id=seller_id)
        session.add(vendedor)
    vendedor.situacao = retrato["situacao"]
    vendedor.visto_em = agora
    if retrato["situacao"] != "ok":
        vendedor.veredito = avalia_vendedor(vendedor, agora)[0]
        return
    vendedor.registrado_em = retrato.get("registrado_em")
    vendedor.tipo = retrato.get("tipo")
    vendedor.vendas = retrato.get("vendas")
    vendedor.avaliacoes = retrato.get("avaliacoes")
    vendedor.denuncias = retrato.get("denuncias")
    vendedor.nota = retrato.get("nota")
    for coluna, payload in (("perfil_raw", retrato.get("perfil_raw")),
                            ("stats_raw", retrato.get("stats_raw"))):
        if payload is not None:
            setattr(vendedor, coluna, json.dumps(payload, ensure_ascii=False))
    # O veredito e materializado DEPOIS de todos os campos, e sai da mesma
    # funcao pura que a mensagem e a porta usam: um `if` reescrito aqui seria a
    # segunda copia da regra.
    vendedor.veredito = avalia_vendedor(vendedor, agora)[0]


def consulta_vendedor(sf, client, seller_id: str | None, *,
                      prioridade: Literal["alerta", "historico"],
                      agora: datetime | None = None) -> ResultadoVendedor:
    """Consulta um vendedor, com cache e reserva para os alertas ao vivo.

    O cliente contado debita cada endpoint antes da rede. Aqui a prioridade
    decide se a consulta pode comecar; o historico precisa de duas chamadas
    livres acima da reserva mesmo quando o perfil pode dispensar stats.
    """
    if not seller_id:
        return ResultadoVendedor("missing_id", seller_id)
    # `agora` explicito e o relogio UTC da agenda; a janela de consumo continua
    # no dia civil de Madrid. Idade e cache seguem no UTC do banco.
    if agora is None:
        agora_cota = None
    else:
        instante_cota = (agora if agora.tzinfo is not None
                          else agora.replace(tzinfo=timezone.utc))
        agora_cota = instante_cota.astimezone(MADRID)
    agora = agora or utcnow()
    visto_em = agora
    retrato = None
    with sf() as s:
        vendedor = s.get(Seller, seller_id)
        if vendedor is not None and not _vencido(vendedor, agora):
            if vendedor.situacao == "sumiu":
                return ResultadoVendedor("not_found", seller_id)
            if (not precisa_das_vendas(vendedor.registrado_em, agora)
                    or vendedor.vendas is not None):
                return ResultadoVendedor("ready", seller_id)
            # Perfil fresco e incompleto: repetir apenas stats, sem renovar
            # a validade do perfil a cada tentativa malsucedida.
            visto_em = vendedor.visto_em
            retrato = {"situacao": "ok", "registrado_em": vendedor.registrado_em,
                       "tipo": vendedor.tipo}
        if prioridade == "historico":
            cabe = limites.resta_vendedores_historico(s, agora_cota) >= 2
        else:
            cabe = limites.resta_vendedores(s, agora_cota) >= 1
        if not cabe:
            return ResultadoVendedor("quota_exhausted", seller_id)
    estado, retrato = _retrato(client, seller_id, agora, retrato)
    if retrato is not None:
        with sf() as s:
            _grava(s, seller_id, retrato, visto_em)
            s.commit()
    return ResultadoVendedor(estado, seller_id)


def atualiza_vendedores(sf, client, listing_ids: list[str], *,
                        heartbeat=None, agora: datetime | None = None) -> int:
    """Consulta e grava os vendedores destes anuncios. Devolve quantos foram.

    `WallapopBlocked` sobe; qualquer outra falha e engolida, porque esta coleta
    nunca pode derrubar uma varredura nem calar um alerta.
    """
    agora = agora or utcnow()
    with sf() as s:
        pendentes = _a_consultar(s, listing_ids, agora)
        cabem = limites.resta_vendedores(s, agora)
    if not pendentes or cabem <= 0:
        return 0
    consultados = 0
    for seller_id in pendentes[:cabem]:
        _estado, retrato = _retrato(client, seller_id, agora)
        # Batida POR VENDEDOR, mesma razao da batida por detalhe em
        # `run_incremental`: com a API lenta, um lote destas requisicoes
        # sozinho passa dos 600 s do watchdog, que entao mata o processo.
        if heartbeat is not None:
            heartbeat()
        if retrato is None:
            continue
        with sf() as s:
            _grava(s, seller_id, retrato, agora)
            s.commit()
        consultados += 1
    return consultados
