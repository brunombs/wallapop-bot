"""A regra do vendedor suspeito: "esta conta tem historico?"

Existe por um padrao medido em 03/09/2026: varios alertas de PS5 vinham de
conta criada perto da data do anuncio e sem nenhuma venda concluida. O caso
limite esta gravado em `tests/fixtures/user_profile.json` — aquele vendedor
criou a conta 12 MINUTOS antes de publicar, com zero vendas.

A regra (combinada em 22/11/2026), com a idade da conta medida NO DIA DO
ANUNCIO:

    menos de 7 dias                       -> suspeito, venda ou nao
    menos de 30 dias  E  zero vendas      -> suspeito
    o resto                               -> ok (ou desconhecido, se faltou dado)

Conta antiga que nunca vendeu e comum e legitima (medido: registro de 2022, 6
anuncios publicados, 0 vendas). Entre 7 e 30 dias, quem ja concluiu venda tem
historico. Abaixo de 7 dias, uma venda nao prova nada: e facil de forjar e o
golpe tipico cria a conta na vespera.

Por que "no dia do anuncio": medida contra o relogio de hoje, a conta
"envelhecia" e o golpista de um anuncio antigo virava vendedor estabelecido 30
dias depois (o teste `test_trava_ligada_cala_o_suspeito` falhou sozinho por
isso de 30/09 a 24/11/2026). A data do anuncio nao muda, entao o veredito
tambem nao.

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
# Abaixo disto a conta e suspeita mesmo com vendas.
DIAS_DE_CONTA_NOVISSIMA = 7

MOTIVO_CONTA_NOVA_SEM_VENDAS = "conta nova e sem nenhuma venda"
MOTIVO_CONTA_NOVISSIMA = "conta com menos de 7 dias"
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


def data_do_anuncio(listing) -> datetime | None:
    """O dia em que a idade da conta e medida: a publicacao do anuncio.

    `posted_at` vem da API e pode faltar; o primeiro avistamento e a melhor
    aproximacao (o bot ve anuncio novo em minutos).
    """
    if listing is None:
        return None
    return listing.posted_at or listing.first_seen_at


def precisa_das_vendas(registrado_em: datetime | None,
                       agora: datetime) -> bool:
    """Vale gastar a requisicao do /stats para este vendedor?

    So entre 7 e 30 dias, onde as vendas decidem. Abaixo de 7 a conta ja e
    suspeita e, com 30 ou mais, nunca e: nos dois casos as vendas nao mudam o
    veredito. Medido no acervo, ~85% dos vendedores tem mais de 30 dias, entao
    o atalho corta quase toda a segunda requisicao — e requisicao e o recurso
    escasso aqui, nao tempo de CPU.

    Sem data de registro tambem nao vale: o veredito ja sera `desconhecido` de
    qualquer jeito, e as vendas nao o mudariam.
    """
    idade = idade_em_dias(registrado_em, agora)
    return (idade is not None
            and DIAS_DE_CONTA_NOVISSIMA <= idade < DIAS_DE_CONTA_NOVA)


def avalia_vendedor(seller, quando: datetime) -> tuple[str, str]:
    """(veredito, motivo) — a decisao e o porque no mesmo lugar.

    `quando` e o dia em que a idade e medida. Para um anuncio, e o dia DELE
    (`data_do_anuncio`); so o retrato materializado do vendedor (a mediana)
    usa a hora da consulta, que para anuncio novo e a mesma coisa.
    """
    if seller is None:
        return DESCONHECIDO, MOTIVO_SEM_VENDEDOR
    if seller.situacao == "sumiu":
        return DESCONHECIDO, MOTIVO_CONTA_SUMIU
    if seller.situacao != "ok":
        return DESCONHECIDO, MOTIVO_SEM_VENDEDOR
    if seller.registrado_em is None:
        return DESCONHECIDO, MOTIVO_SEM_REGISTRO
    if not conta_nova(seller.registrado_em, quando):
        return OK, MOTIVO_CONTA_ESTABELECIDA
    if idade_em_dias(seller.registrado_em, quando) < DIAS_DE_CONTA_NOVISSIMA:
        return SUSPEITO, MOTIVO_CONTA_NOVISSIMA
    # Daqui para baixo a conta tem de 7 a 30 dias, e so as vendas decidem.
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
