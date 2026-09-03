"""A regra do vendedor suspeito: "esta conta tem historico?"

Existe por um padrao medido em 03/09/2026: varios alertas de PS5 vinham de
conta criada perto da data do anuncio e sem nenhuma venda concluida. O caso
limite esta gravado em `tests/fixtures/user_profile.json` — aquele vendedor
criou a conta 12 MINUTOS antes de publicar, com zero vendas.

A regra e uma conjuncao, e as duas metades importam:

    conta com menos de 30 dias  E  zero vendas concluidas

Cada metade sozinha erra. Conta antiga que nunca vendeu e comum e legitima
(medido: registro de 2022, 6 anuncios publicados, 0 vendas). Conta nova que ja
concluiu venda tem historico, que e exatamente o que a regra procura.

PURO, no molde do `app.ai.portao`: sem `Session`, sem banco, sem rede, e
decisao e explicacao na MESMA funcao — o painel e a mensagem do Telegram leem o
motivo daqui em vez de reconstruir a regra, que seria uma segunda copia dela.

O que este modulo NAO resolve, e nao ha como resolver com estes dados:
golpista que COMPRA uma conta antiga passa limpo. A regra mede idade e
historico, nunca intencao.
"""
from __future__ import annotations

from datetime import datetime, timedelta

# Vereditos. Constantes e nao literais soltos, mesma razao do `portao`: quem
# agrupa por eles (painel, mensagem, futura trava) nao pode depender de
# digitacao.
SUSPEITO = "suspeito"
OK = "ok"
DESCONHECIDO = "desconhecido"

# 30 dias e o limiar, e ele mora AQUI e em nenhum outro lugar: `precisa_das_vendas`
# (o atalho que poupa requisicao) le a mesma constante, e um segundo numero
# solto no `sweeps` faria o atalho pular justamente a consulta que decidiria.
DIAS_DE_CONTA_NOVA = 30

MOTIVO_CONTA_NOVA_SEM_VENDAS = "conta nova e sem nenhuma venda"
MOTIVO_CONTA_SUMIU = "conta nao existe mais"
MOTIVO_SEM_REGISTRO = "sem data de registro"
MOTIVO_VENDAS_NAO_MEDIDAS = "vendas nao consultadas"
MOTIVO_SEM_VENDEDOR = "vendedor nao consultado"
MOTIVO_TEM_HISTORICO = "vendedor com vendas concluidas"
MOTIVO_CONTA_ESTABELECIDA = "conta com mais de 30 dias"


def idade_em_dias(registrado_em: datetime | None,
                  agora: datetime) -> float | None:
    """Ha quantos dias a conta existe. None quando nao se sabe."""
    if registrado_em is None:
        return None
    return (agora - registrado_em).total_seconds() / 86400


def conta_nova(registrado_em: datetime | None, agora: datetime) -> bool:
    idade = idade_em_dias(registrado_em, agora)
    return idade is not None and idade < DIAS_DE_CONTA_NOVA


def precisa_das_vendas(registrado_em: datetime | None,
                       agora: datetime) -> bool:
    """Vale gastar a requisicao do /stats para este vendedor?

    Nao vale quando a idade sozinha ja fecha o veredito: com 30 dias ou mais a
    conta nunca e suspeita, saiba-se ou nao o numero de vendas. Medido no
    acervo, ~85% dos vendedores caem nesse ramo, entao o atalho corta quase
    toda a segunda requisicao — e requisicao e o recurso escasso aqui, nao
    tempo de CPU.

    Sem data de registro tambem nao vale: o veredito ja sera `desconhecido` de
    qualquer jeito, e as vendas nao o mudariam.
    """
    return conta_nova(registrado_em, agora)


def avalia_vendedor(seller, agora: datetime) -> tuple[str, str]:
    """(veredito, motivo) — a decisao e o porque no mesmo lugar."""
    if seller is None:
        return DESCONHECIDO, MOTIVO_SEM_VENDEDOR
    if seller.situacao == "sumiu":
        return DESCONHECIDO, MOTIVO_CONTA_SUMIU
    if seller.situacao != "ok":
        return DESCONHECIDO, MOTIVO_SEM_VENDEDOR
    if seller.registrado_em is None:
        return DESCONHECIDO, MOTIVO_SEM_REGISTRO
    if not conta_nova(seller.registrado_em, agora):
        return OK, MOTIVO_CONTA_ESTABELECIDA
    # Daqui para baixo a conta E nova, entao so as vendas decidem.
    #
    # `is None` e nao `not`: NULL significa "nao perguntei" e zero significa
    # "a API respondeu que nunca vendeu". Em Python os dois sao falsos, e um
    # `not seller.vendas` aqui faria a regra ACUSAR DE GOLPE justamente o
    # vendedor que ela nao conseguiu medir — o defeito exato que o `or` sobre
    # `telegram_topic_id` produziu no projeto irmao.
    if seller.vendas is None:
        return DESCONHECIDO, MOTIVO_VENDAS_NAO_MEDIDAS
    if seller.vendas == 0:
        return SUSPEITO, MOTIVO_CONTA_NOVA_SEM_VENDAS
    return OK, MOTIVO_TEM_HISTORICO
