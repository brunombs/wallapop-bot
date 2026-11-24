"""O que o painel sobrescreve de um perfil, e como isso chega ao registro efetivo.

Desde 24/11/2026 o painel nao grava mais nada aqui (a aba Perfis saiu: perfil
novo e codigo, com teste). O modulo continua porque o banco de producao tem um
perfil criado (`veiculo`, em `custom_profiles`) e porque a saude por perfil
(`saude`) alimenta a aba Status. `profile_overrides` esta vazia.

`get_profile` (`app/products/base.py`) e leitura pura de memoria: e chamada por
anuncio dentro do filtro de escopo e nao pode custar uma consulta. Este modulo
e quem fala com o banco e mantem o registro `_EFETIVO` (`base.aplicar_efetivos`)
em dia, para `get_profile` continuar tao barata quanto sempre foi.

Ao contrario da OLX (onde `api` e `worker` sao containers separados que so se
falam pelo Postgres), este bot roda os dois no MESMO processo, o worker numa
thread (`app/worker.py`). Isso simplifica o desenho: existe UM `_EFETIVO`
global, e as duas pontas so precisam concordar em quando reconstrui-lo. A rota
que grava (`app/api/routes.py`) chama `talvez_recarregar` na propria
requisicao, para a resposta ja refletir o que acabou de ser salvo; o worker
chama a cada ciclo (`loop_once`), para o servidor nao ficar dias com um perfil
desatualizado se ninguem mexer no painel. O CARIMBO (`ProfileOverride.updated_at`
+ `CustomProfile.updated_at`) e quem decide se vale a pena recalcular, e o
mesmo mecanismo serve as duas pontas sem duplicar logica.

O que NAO esta aqui, e nao vai estar: os campos do perfil que sao FUNCAO
(`build_keys`, `corroborate`, `text_flags`, `out_of_scope`, ...). So dado e
sobrescritivel; um campo de texto que virasse codigo executado no servidor
entregaria a chave da API, o token do Telegram e o banco a quem alcancasse o
painel.

Porte de `scrapper-olx-ai/app/products/overrides.py` (ver
notas da tarefa 1.21), com a saude por perfil (`saude`)
acrescentada aqui: na OLX ela mora em `rotas_perfis.py` (`_saude`), mas como
depende do MESMO carimbo/registro deste modulo e este bot nao tem a tabela
`ad_analysis` com `profile_key` proprio (aqui e `Analysis.profile_key`, mais o
join por `listing_searches` para o que ainda nao foi analisado), fica mais
claro morar junto do resto do "estado dos perfis" do que espalhado pela rota.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
import time

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.ai.score import SCORE_VERSION
from app.models import Analysis, CustomProfile, ListingSearch, ProfileOverride, Search
from app.products.base import (
    VEREDITO_SEM_PALAVRA, ProductProfile, aplicar_efetivos, perfis_de_codigo,
)
from app.products.declarativo import montar

logger = logging.getLogger(__name__)

# Campos simples: o valor do banco entra no lugar do valor do codigo quando
# nao e nulo (nem string vazia). `prompt_blocks` fica de fora de proposito:
# precisa ser compilado (ver `compilar_blocos`), e nao pode entrar direto no
# `dataclasses.replace`.
CAMPOS_SIMPLES = (
    "display_name",
    "display_name_plural",
    "example_url",
    "prompt_rules",
    "ref_price_floor_eur",
)

# Com que frequencia o WORKER pergunta se algo mudou (a API pergunta a cada
# escrita propria, sem esperar o intervalo, via `limpar_cache` + a propria
# chamada). Nao e o atraso da mudanca em si, e o teto de consultas: o SELECT
# ja e barato sozinho (no maximo uma linha por perfil), mas nao ha por que
# pagar essa consulta a cada um dos ciclos de 5s do worker.
CHECAGEM_SEGUNDOS = 10

# (relogio da ultima checagem, carimbo que o registro efetivo reflete).
# `None` = ninguem carregou nada ainda, estado diferente de "carregado e as
# tabelas estao vazias" (um carimbo com contagem 0 e `_carregado` verdadeiro).
_ultima_checagem: float | None = None
_carimbo_aplicado: tuple | None = None
_carregado = False

# Gatilhos que nao compilaram, por perfil, mais perfis criados que colidiram
# com uma chave reservada ou nao puderam ser montados. O painel le isto para
# mostrar o erro no lugar certo, em vez do dono descobrir pelo silencio (o
# perfil mudo, que `saude`/`_mudo` tambem existem para revelar).
_erros: dict[str, list[str]] = {}


def erros() -> dict[str, list[str]]:
    return {k: list(v) for k, v in _erros.items()}


def _carga_lista(bruto_json: str | None) -> list:
    """Coluna Text (JSON de lista) -> list. Coluna torta ou vazia vira []."""
    if not bruto_json:
        return []
    try:
        dados = json.loads(bruto_json)
    except (TypeError, ValueError):
        return []
    return dados if isinstance(dados, list) else []


def compilar_blocos(profile_key: str,
                    bruto_json: str | None) -> tuple[tuple["re.Pattern[str]", str], ...]:
    """`[{"gatilho","texto"}, ...]` (JSON) -> a tupla que `ProductProfile` espera.

    Bloco que nao compila e IGNORADO, e nao derruba o perfil inteiro: um
    perfil que nao carrega faz `get_profile` cair no padrao em silencio, e um
    anuncio analisado com o perfil errado nunca monta chave, bem pior que um
    bloco a menos.
    """
    blocos: list[tuple[re.Pattern[str], str]] = []
    for i, item in enumerate(_carga_lista(bruto_json)):
        if not isinstance(item, dict):
            _erros.setdefault(profile_key, []).append(f"bloco {i + 1}: formato invalido")
            continue
        gatilho, texto = item.get("gatilho"), item.get("texto")
        if not gatilho or not texto:
            _erros.setdefault(profile_key, []).append(f"bloco {i + 1}: gatilho ou texto vazio")
            continue
        try:
            blocos.append((re.compile(str(gatilho), re.IGNORECASE), str(texto)))
        except re.error as e:
            _erros.setdefault(profile_key, []).append(f"bloco {i + 1}: {e}")
    return tuple(blocos)


def _valor_valido(profile_key: str, campo: str, valor: object) -> bool:
    """Tipo/faixa de um CAMPO SIMPLES, antes de deixa-lo entrar no `replace`.

    `ProfileOverride` e uma tabela SQLite, e SQLite nao aplica o tipo da
    coluna (affinity, nao STRICT): uma linha gravada por fora da rota (psql
    na mao, uma migracao futura torta) pode ter `ref_price_floor_eur`
    guardado como o texto `'garbage'`, ou como um inteiro negativo (`-999`),
    e o SQLAlchemy devolve exatamente isso na leitura, sem erro nenhum.

    Sem esta checagem, o valor ruim atravessa o merge, vira um campo do
    dataclass do perfil VIVO, e so explode muito mais tarde: `ref_price_floor_eur`
    e comparado com preco (`app.sweeps.vale_o_detalhe`, `price >= floor`)
    DENTRO do laco do worker, e uma excecao ali nao e capturada por busca, e
    sim so no topo de `Worker.run` (`app/worker.py`), o que aborta o CICLO
    INTEIRO (todas as buscas, a fila de IA, o backup) a cada 5s ate alguem
    consertar a linha no banco na mao.

    Campo invalido e IGNORADO (o perfil de codigo fica com o valor do
    codigo) e registrado em `_erros`, nunca silencioso.
    """
    if campo == "ref_price_floor_eur":
        if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
            _erros.setdefault(profile_key, []).append(
                f"{campo}: valor invalido ({valor!r}), perfil ficou com o padrao do codigo")
            return False
        return True
    # os demais CAMPOS_SIMPLES sao texto (display_name, display_name_plural,
    # example_url, prompt_rules); qualquer outra coisa e descartada pelo
    # mesmo motivo.
    if not isinstance(valor, str):
        _erros.setdefault(profile_key, []).append(
            f"{campo}: valor invalido ({valor!r}), perfil ficou com o padrao do codigo")
        return False
    return True


def _sobrepor(perfil: ProductProfile, linha: ProfileOverride) -> ProductProfile:
    """O perfil de codigo mais o que a linha sobrescreve.

    `ProductProfile` e `frozen=True`, e `dataclasses.replace` existe
    exatamente para isto. Campo nulo (ou string vazia) na linha nao entra no
    `replace`, entao continua valendo o valor do codigo: e o que faz "apagar"
    um campo no formulario restaurar o padrao em vez de gravar vazio. Campo
    com tipo/faixa invalidos (`_valor_valido`) tambem fica de fora, pelo
    mesmo motivo: melhor o padrao do codigo do que um dado que so vai
    explodir mais tarde, longe de onde foi gravado.
    """
    mudancas: dict[str, object] = {}
    for campo in CAMPOS_SIMPLES:
        valor = getattr(linha, campo, None)
        if valor is None or valor == "":
            continue
        if not _valor_valido(perfil.key, campo, valor):
            continue
        mudancas[campo] = valor
    if linha.prompt_blocks is not None:
        mudancas["prompt_blocks"] = compilar_blocos(perfil.key, linha.prompt_blocks)
    if not mudancas:
        return perfil
    return dataclasses.replace(perfil, **mudancas)


def aplicar(db: Session) -> None:
    """Reconstroi o registro efetivo a partir do banco. Sempre, sem checar nada.

    Duas fontes: os perfis DE CODIGO com o que `profile_overrides` sobrescreve,
    e os perfis CRIADOS pelo painel (`custom_profiles`), montados sobre o
    mesmo motor (`app/products/declarativo.montar`).
    """
    global _erros
    _erros = {}
    linhas = {
        linha.profile_key: linha
        for linha in db.execute(select(ProfileOverride)).scalars().all()
    }
    efetivos: dict[str, ProductProfile] = {}
    for perfil in perfis_de_codigo():
        linha = linhas.get(perfil.key)
        if linha is None:
            efetivos[perfil.key] = perfil
            continue
        try:
            efetivos[perfil.key] = _sobrepor(perfil, linha)
        except Exception as e:  # noqa: BLE001 - mesmo padrao do loop dos criados,
            # logo abaixo: um override ruim nao pode derrubar o perfil de
            # CODIGO (que existe independente de banco nenhum) nem os outros
            # cinco perfis do laco.
            logger.exception("override do perfil %s nao pode ser aplicado", perfil.key)
            _erros.setdefault(perfil.key, []).append(f"override nao pode ser aplicado: {e}")
            efetivos[perfil.key] = perfil

    # Os criados entram DEPOIS, mas nunca por cima: a chave de um perfil de
    # codigo e reservada na hora do cadastro (`declarativo.key_invalida`), e
    # esta guarda e a segunda tranca (uma linha gravada por outro caminho
    # nao pode sequestrar o perfil de um acervo inteiro).
    #
    # Perfil DESATIVADO continua sendo montado, de proposito: o anuncio guarda
    # o `profile_key` de quem o coletou e nunca e reclassificado, entao
    # tira-lo do registro faria `get_profile` cair no generico e o acervo
    # inteiro dele passaria a ser lido com o catalogo errado, em silencio.
    for linha in db.execute(select(CustomProfile).order_by(CustomProfile.key)).scalars().all():
        if linha.key in efetivos:
            _erros.setdefault(linha.key, []).append(
                "esta chave e de um perfil do sistema e foi ignorada")
            continue
        try:
            efetivos[linha.key] = montar(linha)
        except Exception as e:  # noqa: BLE001 - um perfil ruim nao derruba os outros
            logger.exception("perfil %s nao pode ser montado", linha.key)
            _erros.setdefault(linha.key, []).append(f"nao pode ser montado: {e}")

    aplicar_efetivos(efetivos)


def checagem_devida(agora: float | None = None) -> bool:
    """Ja passou o intervalo de perguntar ao banco?

    Existe para quem paga caro por abrir sessao a toa: o chamador confere
    isto ANTES de abrir uma sessao, entao a esmagadora maioria dos ciclos do
    worker (que roda a cada 5s, e o intervalo e 10s) nem chega a tocar o
    banco por causa de perfil.
    """
    relogio = time.monotonic() if agora is None else agora
    return _ultima_checagem is None or relogio - _ultima_checagem >= CHECAGEM_SEGUNDOS


def talvez_recarregar(db: Session, agora: float | None = None) -> bool:
    """Recarrega so se o carimbo mudou. Devolve se recarregou.

    Barato o bastante para o ciclo do worker: um `SELECT count()/max()` em
    cada tabela, no maximo uma linha por perfil.

    O carimbo cobre as DUAS tabelas, e cada uma entra com (QUANTAS linhas, a
    mais nova), nao so com a mais nova: o `max` sozinho e cego para o
    apagamento que nao e o da ultima linha (duas sobreposicoes, apagar a mais
    ANTIGA deixa o maximo intacto e o registro efetivo continuaria com o
    perfil que o painel ja diz revertido, sem erro e sem log). A comparacao e
    por IGUALDADE (nao "e mais novo"), e e isso que faz apagar a ULTIMA linha
    (o carimbo volta a `None`) tambem recarregar, e "voltar ao padrao"
    chegar ao worker.
    """
    global _ultima_checagem, _carimbo_aplicado, _carregado
    relogio = time.monotonic() if agora is None else agora
    if _ultima_checagem is not None and relogio - _ultima_checagem < CHECAGEM_SEGUNDOS:
        return False
    _ultima_checagem = relogio
    carimbo = (
        *db.execute(select(func.count(ProfileOverride.profile_key),
                           func.max(ProfileOverride.updated_at))).one(),
        *db.execute(select(func.count(CustomProfile.key),
                           func.max(CustomProfile.updated_at))).one(),
    )
    if _carregado and carimbo == _carimbo_aplicado:
        return False
    aplicar(db)
    _carimbo_aplicado = carimbo
    _carregado = True
    logger.info("perfis recarregados (carimbo %s)", carimbo)
    return True


def limpar_cache() -> None:
    """Zera o estado da checagem: para os testes, e para quem acabou de gravar
    um override/perfil e quer que a propria requisicao ja veja o resultado."""
    global _ultima_checagem, _carimbo_aplicado, _carregado
    _ultima_checagem = None
    _carimbo_aplicado = None
    _carregado = False


# --------------------------------------------------------------------- saude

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
    coletados = dict(db.execute(
        select(Search.profile_key, func.count(func.distinct(ListingSearch.listing_id)))
        .join(ListingSearch, ListingSearch.search_id == Search.id)
        .group_by(Search.profile_key)
    ).all())

    def _contagem(condicao):
        return func.count(func.distinct(case((condicao, Analysis.listing_id), else_=None)))

    linhas = db.execute(
        select(
            Analysis.profile_key,
            _contagem(Analysis.status == "done"),
            _contagem(or_(Analysis.variant_key.is_not(None),
                          Analysis.fallback_key.is_not(None))),
            _contagem(Analysis.ref_price.is_not(None)),
            _contagem(and_(Analysis.score_version.is_not(None),
                          Analysis.score_version != SCORE_VERSION)),
            _contagem(Analysis.verdict == VEREDITO_SEM_PALAVRA),
        ).group_by(Analysis.profile_key)
    ).all()

    saida: dict[str, dict] = {}
    for chave, quantos in coletados.items():
        saida[chave] = {"coletados": quantos, "analisados": 0, "com_chave": 0,
                        "com_referencia": 0, "repontuando": 0}
    for (chave, analisados, com_chave, com_referencia, repontuando,
         sem_palavra) in linhas:
        item = saida.setdefault(chave, {"coletados": 0, "analisados": 0,
                                        "com_chave": 0, "com_referencia": 0,
                                        "repontuando": 0})
        # cortados pelo titulo sem a palavra do produto, sem detalhe nem IA
        item["sem_palavra"] = sem_palavra
        item["analisados"] = analisados
        item["com_chave"] = com_chave
        item["com_referencia"] = com_referencia
        item["repontuando"] = repontuando
    for item in saida.values():
        item["mudo"] = _mudo(item)
    return saida
