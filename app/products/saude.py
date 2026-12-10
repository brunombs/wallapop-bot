"""A saude de cada perfil, mostrada na aba Status.

E o que sobrou da aba Perfis (saiu em 24/11/2026: perfil novo e codigo, com
teste). As tabelas `custom_profiles` e `profile_overrides` continuam no banco,
vazias e sem leitor.
"""

from __future__ import annotations

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.ai.score import SCORE_VERSION
from app.models import Analysis, ListingSearch, Search
from app.products.base import VEREDITO_SEM_PALAVRA

# A partir de quantas analises sem NENHUMA chave de variante o perfil e
# considerado mudo. 20 e o suficiente para nao alarmar por acaso (um lote de
# extracao tem 8-20 anuncios) e pequeno o bastante para o dono descobrir cedo,
# antes que o acervo inteiro do perfil vire silencio.
LIMIAR_PERFIL_MUDO = 20


def _mudo(item: dict) -> bool:
    """O alarme do perfil mudo: analisou volume e nunca montou chave nenhuma.

    Um perfil mal configurado (vocabulario que nao bate com o que a IA
    extrai, sinonimo faltando) nao da erro: ele analisa, gasta cota, e fica
    sem `variant_key`/`fallback_key` para sempre. Sem este alarme o dono so
    descobre olhando anuncio a anuncio.
    """
    return item["analisados"] >= LIMIAR_PERFIL_MUDO and item["com_chave"] == 0


def saude(db: Session) -> dict[str, dict]:
    """Por perfil: coletados, analisados, com_chave, com_referencia, repontuando,
    sem_palavra (cortados pelo titulo), mudo.

    E o instrumento contra o modo de falha desta tela: um perfil mal
    configurado nao da erro, ele analisa, nao monta chave nenhuma e fica
    mudo. Sem estes numeros o dono editaria a regra e nao teria como saber
    que quebrou.

    `coletados` conta por TODAS as buscas que ja cobriram o anuncio, e nao so
    a PRIMEIRA (que e a regra de `app.sweeps.profile_key_do_anuncio`, a fonte
    de `Analysis.profile_key`): a OLX tem `profile_key` na propria linha do
    anuncio, e replicar aqui a regra da primeira busca exigiria uma consulta
    bem mais cara so para um numero de diagnostico. Um anuncio coberto por
    buscas de dois perfis conta nos dois, e e raro o bastante para nao valer
    o custo.

    `repontuando` conta as analises cuja `score_version` ja esta atras da
    corrente (`app.ai.score.SCORE_VERSION`): e o unico numero que muda
    sozinho, caindo conforme o acervo e reavaliado.
    """
    coletados = dict(
        db.execute(
            select(Search.profile_key, func.count(func.distinct(ListingSearch.listing_id)))
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .group_by(Search.profile_key)
        ).all()
    )

    def _contagem(condicao):
        return func.count(func.distinct(case((condicao, Analysis.listing_id), else_=None)))

    linhas = db.execute(
        select(
            Analysis.profile_key,
            _contagem(Analysis.status == "done"),
            _contagem(or_(Analysis.variant_key.is_not(None), Analysis.fallback_key.is_not(None))),
            _contagem(Analysis.ref_price.is_not(None)),
            _contagem(
                and_(Analysis.score_version.is_not(None), Analysis.score_version != SCORE_VERSION)
            ),
            _contagem(Analysis.verdict == VEREDITO_SEM_PALAVRA),
        ).group_by(Analysis.profile_key)
    ).all()

    saida: dict[str, dict] = {}
    for chave, quantos in coletados.items():
        saida[chave] = {
            "coletados": quantos,
            "analisados": 0,
            "com_chave": 0,
            "com_referencia": 0,
            "repontuando": 0,
        }
    for chave, analisados, com_chave, com_referencia, repontuando, sem_palavra in linhas:
        item = saida.setdefault(
            chave,
            {
                "coletados": 0,
                "analisados": 0,
                "com_chave": 0,
                "com_referencia": 0,
                "repontuando": 0,
            },
        )
        # cortados pelo titulo sem a palavra do produto, sem detalhe nem IA
        item["sem_palavra"] = sem_palavra
        item["analisados"] = analisados
        item["com_chave"] = com_chave
        item["com_referencia"] = com_referencia
        item["repontuando"] = repontuando
    for item in saida.values():
        item["mudo"] = _mudo(item)
    return saida
