"""Quanto o bot ocupa em disco, e as travas de quanto ele pode ocupar.

Porte do `app/espaco.py` do scrapper-olx-ai (ADR 0034), adaptado do Postgres para o
SQLite. Mora fora de `app/api/` porque tem DOIS leitores: o worker (que decide
o que apagar, em app/retencao.py) e o painel (que exibe).

O QUE MUDA DO POSTGRES PARA O SQLITE, e sao tres coisas:

1. **Nao existe `pg_database_size`.** O banco e um arquivo, e o tamanho e a
   soma de TRES: o `.db`, o `-wal` e o `-shm`. Medir so o principal mentiria
   justamente na hora ruim: o WAL cresce enquanto o checkpoint nao roda, e
   numa purga grande ele pode passar de centenas de MB.
2. **O arquivo ENCOLHE, se alguem mandar.** No Postgres o `pg_database_size`
   nao cai com `DELETE` e so um `VACUUM FULL` devolve espaco, o que fez o
   guardiao de teto ser por PASSAGEM e nao por laco. No SQLite com
   `auto_vacuum=INCREMENTAL` a purga devolve pagina ao sistema
   (`app.db.devolver_paginas`). Mesmo assim o guardiao continua sendo por
   passagem, e de proposito: a devolucao e assincrona (depende de checkpoint
   do WAL) e um laco "apaga, remede, repete ate baixar" continuaria podendo
   comer o acervo inteiro perseguindo um numero que ainda nao mexeu.
3. **A quebra por tabela vem do `dbstat`**, e nao do `pg_class`.

NAO PREVE NADA. Nenhuma funcao daqui devolve "estoura em N dias": o painel
deste projeto mostra numero medido com carimbo de hora, e previsao e a forma
mais facil de um numero medido virar palpite sem ninguem notar.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Config
from app.db import utcnow
from app.settings_store import get_setting, set_setting

log = logging.getLogger(__name__)

# Chaves em `settings` com o carimbo da ultima vez que cada rotina RODOU.
# Existem por dois motivos: o painel poder dizer "quando aconteceu" medido em
# vez de estimado (intervalo e intencao, carimbo e fato, e a diferenca entre os
# dois e o que denuncia rotina morta) e o repouso das faxinas sobreviver ao
# restart do container. Em memoria, uma sequencia de deploys autorizaria uma
# passagem atras da outra.
CHAVE_ULTIMA_PODA = "espaco_ultima_poda"
CHAVE_ULTIMA_RETENCAO = "espaco_ultima_retencao"
CHAVE_ULTIMA_PASSAGEM_TETO = "espaco_teto_ultima_passagem"
CHAVE_FAIXA_VIGENTE = "espaco_faixa_vigente"
CHAVE_AVISO_DO_PISO = "espaco_piso_bloqueou_aviso"

MB = 1024 * 1024

# Sufixos dos arquivos que o SQLite mantem ao lado do banco em modo WAL.
SUFIXOS = ("", "-wal", "-shm")


def piso_de_seguranca(cfg: Config) -> int:
    """Idade minima, em dias, abaixo da qual NENHUM anuncio e apagado, nem sob
    pressao de espaco.

    E `max()` e nao o valor puro de proposito: `piso_retencao_dias` e ajustavel
    por env, e quem o baixasse para 10 sem lembrar de `ref_window_days` estaria
    autorizando a purga a comer a janela que `reference_prices` usa para
    calcular mediana (app/ai/score.py). O `max()` torna esse erro impossivel em
    vez de improvavel.
    """
    return max(cfg.piso_retencao_dias, cfg.ref_window_days)


def prazo_de_retencao(cfg: Config) -> int:
    """Prazo efetivo do acervo. Mesma logica do piso: retencao configurada
    abaixo do piso nao vale, o piso vence.

    E aqui que a trava contra o painel se fecha. `retencao_dias` esta em
    `CAMPOS_NO_BANCO` (app/config_dinamica.py) e pode ser salvo em 30 num
    clique; `piso_retencao_dias` nao esta, so existe em env. Sem este `max()`,
    aquele clique apagaria a base de comparaveis da regua de preco.
    """
    return max(cfg.retencao_dias, piso_de_seguranca(cfg))


def tamanho_do_banco(db_path: str) -> int:
    """Bytes que o banco ocupa: o arquivo principal mais o `-wal` e o `-shm`.

    Os tres somados, e nao so o principal: o WAL guarda tudo que ainda nao foi
    para o banco e cresce ate o checkpoint. Numa purga grande ele e a parcela
    que mais varia, e um teto que nao o enxergasse seria um teto que estoura o
    disco sem nunca disparar.

    Arquivo que nao existe conta zero (banco recem-criado, WAL ja
    checkpointado), e nao levanta erro: medir espaco nunca pode derrubar o
    ciclo do worker.
    """
    total = 0
    for sufixo in SUFIXOS:
        try:
            total += Path(f"{db_path}{sufixo}").stat().st_size
        except OSError:
            continue
    return total


def tamanho_por_tabela(session: Session) -> list[dict]:
    """Uma linha por tabela, da maior para a menor, com o numero de linhas.

    Le o `dbstat`, que percorre as paginas de verdade, e nao uma estimativa. A
    quebra por tabela importa: foi comparando parcelas em bytes que o porte da
    OLX achou os 267 MB de `raw` que nenhum codigo lia. "838 MB" nao teria
    contado essa historia.

    O `dbstat` e uma tabela virtual opcional na compilacao do SQLite. Quando
    falta, a lista volta vazia em vez de derrubar a medicao: o total do banco
    (que e `os.stat`) continua valendo, e ele e quem manda no teto.
    """
    try:
        linhas = session.execute(
            text("select name, sum(pgsize) as bytes from dbstat group by name")
        ).all()
    except Exception:  # pragma: no cover - depende da compilacao do SQLite
        log.warning("dbstat indisponivel neste SQLite, quebra por tabela vazia")
        session.rollback()
        return []
    tabelas = {
        t
        for t in session.execute(
            text("select name from sqlite_master where type='table' and name not like 'sqlite_%'")
        ).scalars()
    }
    saida = []
    for nome, quantos_bytes in linhas:
        if nome not in tabelas:
            continue  # indices e o schema interno entram no total, nao na lista
        # O nome vem do catalogo do proprio banco, nao de entrada de usuario,
        # mas as aspas sao duplicadas mesmo assim: uma linha para tornar a
        # interpolacao segura por construcao em vez de segura por argumento.
        citado = '"' + nome.replace('"', '""') + '"'
        total_linhas = session.execute(text(f"select count(*) from {citado}")).scalar() or 0
        saida.append(
            {"tabela": nome, "bytes": int(quantos_bytes or 0), "linhas": int(total_linhas)}
        )
    saida.sort(key=lambda t: t["bytes"], reverse=True)
    return saida


def carimbar(session: Session, chave: str) -> None:
    """Marca que uma rotina acabou de rodar, em ISO UTC. Sem commit."""
    set_setting(session, chave, utcnow().isoformat())


def lido_em(session: Session, chave: str) -> str | None:
    return get_setting(session, chave) or None


def em_repouso(session: Session, chave: str, horas: float) -> bool:
    """A rotina desta chave rodou nas ultimas `horas`?

    O carimbo mora em `settings` e nao em `time.monotonic()` porque cada deploy
    reinicia o worker: com o estado em memoria, uma sequencia de deploys
    autorizaria uma purga atras da outra, que e exatamente o que o repouso de
    24 horas existe para impedir.

    Carimbo ilegivel (edicao manual, migracao torta) conta como "nunca rodou".
    Erra para o lado de rodar a faxina, que e o lado barato: a purga tem lote,
    teto por passagem e piso, entao repeti-la nao apaga nada que ela ja nao
    fosse apagar.
    """
    marca = lido_em(session, chave)
    if not marca:
        return False
    try:
        quando = datetime.fromisoformat(marca)
    except ValueError:
        return False
    return (utcnow() - quando) < timedelta(hours=horas)


def faixa(banco_bytes: int, cfg: Config) -> str:
    """'ok', 'atencao' ou 'alerta'. Mesmo vocabulario dos chips do painel."""
    if banco_bytes >= cfg.teto_banco_mb * MB:
        return "alerta"
    if banco_bytes >= cfg.alerta_banco_mb * MB:
        return "atencao"
    return "ok"


# O `dbstat` le o arquivo inteiro: uma vez por hora basta, e sem isto cada F5
# na pagina de Status disputava disco com o worker. Chaveado pelo caminho do
# banco; o `medido_em` do retrato continua valendo para o tamanho total.
TABELAS_TTL_S = 3600
_relogio = time.monotonic
_tabelas: dict[str, tuple[float, list[dict]]] = {}


def _tabelas_em_cache(session: Session, cfg: Config) -> list[dict]:
    agora = _relogio()
    guardado = _tabelas.get(cfg.db_path)
    if guardado is None or agora - guardado[0] > TABELAS_TTL_S:
        guardado = (agora, tamanho_por_tabela(session))
        _tabelas[cfg.db_path] = guardado
    return guardado[1]


def retrato(session: Session, cfg: Config) -> dict:
    """Tudo que a aba Espaco mostra, em bytes inteiros, com carimbo de hora.

    Bytes e nao string formatada: quem formata e o front. Uma API que devolve
    "837 MB" ja perdeu a informacao de que eram 877.658.112 bytes.

    `falta_bytes` e subtracao (teto menos atual), nunca projecao. Ver o aviso
    de "nao preve nada" no topo do modulo.
    """
    banco = tamanho_do_banco(cfg.db_path)
    teto = cfg.teto_banco_mb * MB
    return {
        "medido_em": utcnow().isoformat(),
        "banco_bytes": banco,
        "teto_bytes": teto,
        "alerta_bytes": cfg.alerta_banco_mb * MB,
        "falta_bytes": teto - banco,
        "faixa": faixa(banco, cfg),
        "tabelas": _tabelas_em_cache(session, cfg),
        "politica": {
            "retencao_dias": prazo_de_retencao(cfg),
            "poda_payload_dias": cfg.poda_payload_dias,
            "piso_dias": piso_de_seguranca(cfg),
        },
        "ultima_poda": lido_em(session, CHAVE_ULTIMA_PODA),
        "ultima_retencao": lido_em(session, CHAVE_ULTIMA_RETENCAO),
        "ultima_passagem_do_teto": lido_em(session, CHAVE_ULTIMA_PASSAGEM_TETO),
    }
