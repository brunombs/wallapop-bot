"""Operacao anti-ban: os tetos que valem AGORA, o freio que os corta sozinho e
a fila unica por onde toda requisicao passa.

Porte de `app/scraper/limites.py` do scrapper-olx-ai, com tres coisas que o teto do
`.env` nao sabia fazer:

1. **Mudar sem recriar container.** `load_config()` le variavel de ambiente e
   so. Ajustar o teto no meio de um problema exigia editar arquivo no servidor
   e subir os containers de novo.
2. **Recuar sozinho.** Diante de um 403 ou 429 o worker alertava, esperava e
   voltava a bater no MESMO ritmo. Aumentar o teto sem isto seria apostar que
   alguem esta acordado quando o Wallapop reagir.
3. **Somar o trafego de todo mundo.** O espacamento entre requisicoes vivia
   dentro do cliente, e cada instancia espacava por sua conta: o worker e a
   previa do cadastro, cada um com o seu cliente, batiam no Wallapop ao mesmo
   tempo respeitando cada um o proprio intervalo. `RequestGate` e a fila UNICA
   do processo, e e ela que faz o intervalo significar alguma coisa.

O padrao e o mesmo do `settings_store` (banco sobrepoe codigo), e por isso os
tetos sao lidos por FUNCAO com sessao, e nao por atributo de `Config`: um valor
copiado para dentro de um dataclass congelado no boot volta a ser imutavel ate
o proximo restart, que e exatamente o problema que este modulo resolve.
"""

from __future__ import annotations

import math
import random
import threading
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.db import now_madrid, utcnow
from app.settings_store import get_setting, set_setting

# ------------------------------------------------------------------ chaves

# Os tres tetos que o painel escreve; sem linha no banco, vale o padrao daqui.
CHAVE_PAGINAS_DIA = "paginas_dia"
CHAVE_PAGINAS_HORA = "paginas_hora"
CHAVE_DETALHES_DIA = "detalhes_dia"
CHAVE_VENDEDORES_DIA = "vendedores_dia"
VENDEDORES_RESERVA_ALERTAS = 400
# O estado do freio (persistido: um restart do container nao pode devolver o
# teto cheio a um bot que o Wallapop acabou de barrar).
CHAVE_FATOR = "freio_fator"
CHAVE_DESDE = "freio_desde"
# O consumo ja gasto na janela corrente, no formato "janela|contagem".
CHAVE_GASTO_PAGINAS_DIA = "gasto_paginas_dia"
CHAVE_GASTO_PAGINAS_HORA = "gasto_paginas_hora"
CHAVE_GASTO_DETALHES_DIA = "gasto_detalhes_dia"
CHAVE_GASTO_VENDEDORES_DIA = "gasto_vendedores_dia"

PADROES = {
    # 5.000 paginas por dia com 2 a 4 s entre requisicoes usa cerca de um
    # quarto do que o ritmo permite fisicamente em 24 h.
    CHAVE_PAGINAS_DIA: 5000,
    CHAVE_PAGINAS_HORA: 400,
    # Os 600 iniciais nasceram de uma medicao de 471 a 681 detalhes/dia em
    # 03/09/2026. Em 14/09 o teto bateu 600/600 e 149 alertas ja tinham saido
    # sem detalhe. 2.000 preserva o freio anti-ban, mas deixa folga para picos.
    # O limite por ciclo e o espacamento de 2 a 4 s continuam segurando rajadas.
    CHAVE_DETALHES_DIA: 2000,
    # O vendedor tem balde proprio: uma conta antiga custa uma chamada; conta
    # nova custa duas porque tambem le /stats.
    CHAVE_VENDEDORES_DIA: 1200,
}

# Faixas em que um valor vindo do painel e APARADO (nunca recusado). Recusar
# obrigaria a rota a decidir o que fazer com o erro no meio de um formulario
# que tambem grava outras coisas; aparar mantem o bot num estado valido em
# qualquer caso. O piso existe contra o zero acidental, que pararia o bot
# inteiro em silencio; o teto, contra o dedo escorregando num zero a mais.
FAIXAS = {
    CHAVE_PAGINAS_DIA: (500, 40000),
    CHAVE_PAGINAS_HORA: (50, 2000),
    CHAVE_DETALHES_DIA: (10, 2000),
    CHAVE_VENDEDORES_DIA: (0, 3000),  # piso 0: desligar so o vendedor tem de ser possivel
}

# ------------------------------------------------------------------ freio

FATOR_CHEIO = 100
CORTE_POR_BLOQUEIO = 30
PISO_DO_FREIO = 40
# A volta e mais lenta que a descida, de proposito: bloqueio e evidencia forte
# e imediata, ausencia de bloqueio e evidencia fraca e lenta.
DEGRAU_DE_VOLTA = 10
HORAS_LIMPAS_PARA_RELAXAR = 6

# A partir de onde o freio deixa de ser rotina e vira noticia vermelha no
# painel. Um bloqueio isolado e o freio FAZENDO O TRABALHO DELE: corta, ninguem
# precisa fazer nada, e em 6 horas limpas ele ja devolve um degrau. Dois cortes
# sem que a volta tenha limpado o primeiro (o fator despenca de 100 para 40, o
# piso) e outra coisa: o Wallapop esta insistindo, e ai sim alguem precisa
# olhar.
FATOR_CRITICO = FATOR_CHEIO - 2 * CORTE_POR_BLOQUEIO

# Escala do cooldown POR BUSCA. Nao e o mesmo eixo do freio: o freio mede o
# apetite do bot inteiro, esta escala mede a paciencia com uma busca especifica.
ESCALA_DE_BLOQUEIO = (300, 900, 3600)

# Ruido do agendamento: sem ele, buscas com o mesmo intervalo vencem no mesmo
# segundo para sempre e o bot dispara em rajada, que e o padrao que um
# anti-bot enxerga primeiro.
RUIDO_MAXIMO = 0.20


# Paginas que a varredura completa NAO pode tocar: o que as incrementais ainda
# vao pedir ate a hora virar. A completa e manutencao diaria e retoma a cada
# ciclo ate fechar, entao ela chega primeiro no balde e o esvazia. A reserva e
# por HORA, nao por volta: com um piso fixo por busca, a completa descia o balde
# ate sobrarem poucas paginas, que as incrementais gastavam em ~15 min, e dai
# ate a virada da hora nenhuma alerta rodava.
def reserva_para_incrementais(intervalos_min: list[int], agora: datetime) -> int:
    """Paginas de topo que as incrementais ainda vao pedir ate a hora virar.

    Uma por volta de cada busca, mais a volta que vence agora (o ruido de +-20%
    do agendamento cabe nessa folga). A janela do teto e a hora cheia.
    """
    restante = 60 - agora.minute  # 1..60
    return sum(math.ceil(restante / max(1, int(m or 5))) + 1 for m in intervalos_min)


# Detalhes do teto DIARIO que a varredura completa NAO pode tocar: sao do
# anuncio novo, que pode virar alerta hoje. A completa comeca de manha e
# re-detalha toda semana o acervo ativo inteiro (milhares de anuncios), entao
# sem reserva ela chega primeiro no balde e o esvazia: em 22/11/2026 o teto de
# 2.000 acabou as 19h UTC e o anuncio novo da noite ficou sem detalhe. 400 e
# o que o anuncio novo pede por dia depois do filtro da palavra do produto
# (500 a 600 medidos em 11/2026, menos ~170 cortados pelo titulo).
DETALHES_RESERVADOS_PARA_INCREMENTAIS = 400


# Tres varreduras incrementais seguidas SEM NENHUM ITEM (nem conhecido) em
# TODAS as buscas ativas. O modo de falha realista nao e a excecao ruidosa, e a
# API mudar de contrato e o feed emudecer com "sucesso".
DEAD_MAN_RUNS = 3


def aparar(chave: str, valor: int) -> int:
    minimo, maximo = FAIXAS[chave]
    return max(minimo, min(maximo, int(valor)))


def _get_int(db: Session, chave: str, padrao: int) -> int:
    bruto = get_setting(db, chave)
    if not bruto:
        return padrao
    try:
        return int(bruto)
    except ValueError:
        # Valor impossivel gravado na mao nao pode derrubar a varredura: cai
        # para o padrao do codigo, que e sempre um numero valido.
        return padrao


def definir_teto(db: Session, chave: str, valor: int | None) -> None:
    """Grava (ou apaga) o teto do painel. `None` devolve o comando ao codigo."""
    if chave not in FAIXAS:
        raise KeyError(chave)
    set_setting(db, chave, "" if valor is None else str(aparar(chave, valor)))


def teto_configurado(db: Session, chave: str) -> int:
    """O teto escrito no painel (ou o padrao), ainda SEM o freio."""
    return _get_int(db, chave, PADROES[chave])


def fator_do_freio(db: Session) -> int:
    """Percentual do teto que o freio deixa passar. 100 = sem freio."""
    return max(PISO_DO_FREIO, min(FATOR_CHEIO, _get_int(db, CHAVE_FATOR, FATOR_CHEIO)))


def freio_desde(db: Session) -> datetime | None:
    """Quando o freio mexeu pela ultima vez (corte ou devolucao parcial)."""
    cru = get_setting(db, CHAVE_DESDE)
    if not cru:
        return None
    try:
        quando = datetime.fromisoformat(cru)
    except ValueError:
        # Carimbo ilegivel (edicao na mao, banco restaurado) e tratado como
        # ausencia: `relaxar_freio` da a janela por vencida e o freio volta a
        # andar, em vez de travar no fator cortado para sempre.
        return None
    if quando.tzinfo is not None:
        quando = quando.astimezone(UTC).replace(tzinfo=None)
    return quando


def _com_freio(valor: int, fator: int) -> int:
    """Nunca devolve zero: teto zerado e o bot parado sem log e sem alarme, e o
    freio existe para desacelerar, nao para desligar."""
    return max(1, round(valor * fator / 100))


def teto(db: Session, chave: str) -> int:
    """O teto que vale AGORA: o configurado, ja com o freio por cima."""
    return _com_freio(teto_configurado(db, chave), fator_do_freio(db))


def registrar_bloqueio(db: Session, agora: datetime | None = None) -> int:
    """O Wallapop barrou: corta o teto e carimba a hora. Devolve o fator novo.

    Quem chama e o WORKER, nunca o `WallapopClient`: o cliente ainda retenta
    internamente antes de desistir, e cortar a cada tentativa cortaria tres
    vezes por bloqueio unico.

    `agora` e injetavel pelo mesmo motivo que em `relaxar_freio`: o carimbo do
    corte e o relogio da volta sao lidos JUNTOS, e quem simula a passagem das
    horas limpas precisa mandar nos dois.
    """
    novo = max(PISO_DO_FREIO, fator_do_freio(db) - CORTE_POR_BLOQUEIO)
    set_setting(db, CHAVE_FATOR, str(novo))
    set_setting(db, CHAVE_DESDE, (agora or utcnow()).isoformat())
    return novo


def relaxar_freio(db: Session, agora: datetime | None = None) -> int | None:
    """Passadas horas limpas, devolve um degrau do teto. `None` se nao mexeu.

    Chamado uma vez por ciclo do worker. Barato de proposito: o caso comum
    (freio cheio) sai na primeira linha, sem escrever nada.
    """
    fator = fator_do_freio(db)
    if fator >= FATOR_CHEIO:
        return None
    desde = freio_desde(db)
    agora = agora or utcnow()
    # Carimbo A FRENTE do agora nao e "acabou de acontecer", e dado impossivel
    # (banco restaurado de maquina adiantada, acerto de relogio para tras).
    # Contado ao pe da letra, a diferenca fica negativa, nunca alcanca as 6 h, e
    # o freio trava no fator cortado ate o relogio real chegar ao carimbo, o que
    # pode levar dias de bot pedindo menos do que podia, sem quebrar nada e sem
    # avisar ninguem. A janela e dada por vencida.
    limpas = agora - desde if desde is not None else None
    if limpas is not None and timedelta(0) <= limpas < timedelta(hours=HORAS_LIMPAS_PARA_RELAXAR):
        return None
    novo = min(FATOR_CHEIO, fator + DEGRAU_DE_VOLTA)
    set_setting(db, CHAVE_FATOR, str(novo))
    # Carimba mesmo ao voltar a 100%: sem isso a proxima leitura de
    # `freio_desde` traria a data do ultimo CORTE, e o painel diria que o freio
    # atuou ha dias quando ele acabou de sair de cena.
    set_setting(db, CHAVE_DESDE, agora.isoformat())
    return novo


def _volta_prevista(
    fator: int, desde: datetime | None, agora: datetime
) -> tuple[datetime | None, datetime | None]:
    """Quando sai o proximo degrau e quando o freio some, se nao houver bloqueio.

    A conta e a mesma de `relaxar_freio`, e mora aqui pelo mesmo motivo: o
    painel nao pode repetir "6 horas" e "10 pontos" do lado dele e divergir na
    primeira vez que estes numeros mudarem. `None` no proximo degrau significa
    "no proximo ciclo do worker".
    """
    if fator >= FATOR_CHEIO:
        return None, None
    janela = timedelta(hours=HORAS_LIMPAS_PARA_RELAXAR)
    faltam = FATOR_CHEIO - fator
    passos = -(-faltam // DEGRAU_DE_VOLTA)  # teto da divisao, sem importar math
    vencida = desde is None or desde > agora or agora - desde >= janela
    if vencida:
        # O degrau imediato ja nao conta janela; os outros contam desde agora.
        return None, agora + janela * (passos - 1)
    return desde + janela, desde + janela * passos


def estado_freio(db: Session, agora: datetime | None = None) -> dict:
    """O que o painel mostra: o fator, desde quando, e os tetos que ele produz."""
    agora = agora or utcnow()
    fator = fator_do_freio(db)
    desde = freio_desde(db)
    proximo, cheio = _volta_prevista(fator, desde, agora)
    estado = {
        "fator": fator,
        "ativo": fator < FATOR_CHEIO,
        # Ativo e critico sao perguntas diferentes, e a tela precisa das duas:
        # "o freio esta atuando?" e "isso pede uma pessoa?".
        "critico": fator <= FATOR_CRITICO,
        "desde": desde.isoformat() if desde else None,
        # Hora de relogio, nao contagem regressiva: a aba de status nao se
        # atualiza sozinha, e "faltam 4 h" escrito numa tela parada envelhece em
        # silencio enquanto a hora absoluta continua verdadeira.
        "proximo_degrau": proximo.isoformat() if proximo else None,
        "teto_cheio_em": cheio.isoformat() if cheio else None,
    }
    # Os dois lados da conta: o que foi configurado e o que esta valendo. Sem o
    # par, um teto reduzido pelo freio parece configuracao errada.
    for chave in FAIXAS:
        estado[f"teto_{chave}_configurado"] = teto_configurado(db, chave)
        estado[f"teto_{chave}_efetivo"] = teto(db, chave)
    return estado


# ---------------------------------------------------------------- consumo


def _janela_dia(agora: datetime) -> str:
    return agora.strftime("%Y-%m-%d")


def _janela_hora(agora: datetime) -> str:
    return agora.strftime("%Y-%m-%dT%H")


def _gasto(db: Session, chave: str, janela: str) -> int:
    """Quanto ja se gastou NESTA janela. Janela vencida vale zero.

    Guardar janela e contagem na mesma linha e o que dispensa uma rotina de
    zeramento: a virada da hora (ou do dia) simplesmente deixa de casar, e a
    conta recomeca sem ninguem precisar rodar nada na hora certa.
    """
    bruto = get_setting(db, chave)
    marca, _, contagem = bruto.partition("|")
    if marca != janela:
        return 0
    try:
        return int(contagem)
    except ValueError:
        return 0


def registrar_consumo(
    db: Session,
    paginas: int = 0,
    detalhes: int = 0,
    vendedores: int = 0,
    agora: datetime | None = None,
) -> None:
    """Debita o que o ciclo gastou. SEM commit: quem chama fecha a transacao.

    O teto e GLOBAL, nunca por busca: quem escrever "resta = teto - gasto"
    dentro do laco de uma busca faz o teto valer N vezes o numero de buscas.
    """
    agora = agora or now_madrid()
    dia, hora = _janela_dia(agora), _janela_hora(agora)
    if paginas:
        for chave, janela in ((CHAVE_GASTO_PAGINAS_DIA, dia), (CHAVE_GASTO_PAGINAS_HORA, hora)):
            set_setting(db, chave, f"{janela}|{_gasto(db, chave, janela) + paginas}")
    if detalhes:
        set_setting(
            db,
            CHAVE_GASTO_DETALHES_DIA,
            f"{dia}|{_gasto(db, CHAVE_GASTO_DETALHES_DIA, dia) + detalhes}",
        )
    if vendedores:
        set_setting(
            db,
            CHAVE_GASTO_VENDEDORES_DIA,
            f"{dia}|{_gasto(db, CHAVE_GASTO_VENDEDORES_DIA, dia) + vendedores}",
        )


def resta_paginas(db: Session, agora: datetime | None = None) -> int:
    """Paginas que ainda cabem, pelo mais apertado dos dois tetos.

    O teto por hora nao encurta a volta, ele CANCELA a volta, e por isso ele
    existe: a janela diaria sozinha premia o apagao (depois de horas parado o
    bot voltaria com credito para uma rajada, que e o padrao que o anti-bot
    enxerga).
    """
    agora = agora or now_madrid()
    fator = fator_do_freio(db)
    dia = _com_freio(teto_configurado(db, CHAVE_PAGINAS_DIA), fator) - _gasto(
        db, CHAVE_GASTO_PAGINAS_DIA, _janela_dia(agora)
    )
    hora = _com_freio(teto_configurado(db, CHAVE_PAGINAS_HORA), fator) - _gasto(
        db, CHAVE_GASTO_PAGINAS_HORA, _janela_hora(agora)
    )
    return max(0, min(dia, hora))


def resta_detalhes(db: Session, agora: datetime | None = None) -> int:
    """Detalhes que ainda cabem hoje.

    Balde PROPRIO porque o detalhe roda a cada ciclo e a varredura completa uma
    vez por dia: disputando o mesmo balde, o detalhe chega primeiro e drena a
    janela da volta completa inteira.
    """
    agora = agora or now_madrid()
    return max(
        0, teto(db, CHAVE_DETALHES_DIA) - _gasto(db, CHAVE_GASTO_DETALHES_DIA, _janela_dia(agora))
    )


def resta_vendedores(db: Session, agora: datetime | None = None) -> int:
    """Consultas de perfil de vendedor que ainda cabem hoje.

    Balde PROPRIO pela mesma razao escrita em `resta_detalhes`: dividido com o
    detalhe, o detalhe chega primeiro e drena a janela do vendedor inteira, e o
    vendedor deixaria de ser consultado exatamente nos dias movimentados, que
    sao os dias em que ele importa.

    Piso da FAIXA e 0 de proposito (o do detalhe e 10): zerar este teto no
    painel e a forma de desligar so a consulta de vendedor, sem tocar no resto
    do bot. Como toda a coleta e melhor esforco, zerar aqui nao cala alerta
    nenhum — apenas para de carimba-los.
    """
    agora = agora or now_madrid()
    configurado = teto_configurado(db, CHAVE_VENDEDORES_DIA)
    # Zero DELIBERADO, escrito no painel, desliga so esta coleta. Nao passa por
    # `teto()` de proposito: o `max(1, ...)` de `_com_freio` existe para o FREIO
    # nunca desligar o bot sozinho, e essa invariante segue de pe — o freio
    # continua incapaz de zerar. O que muda e que o dono pode, e so aqui, porque
    # esta e a unica coleta inteiramente opcional: sem ela o bot alerta igual,
    # apenas sem carimbar o vendedor. Zerar `paginas_dia` seria o bot parado.
    if configurado <= 0:
        return 0
    return max(
        0,
        _com_freio(configurado, fator_do_freio(db))
        - _gasto(db, CHAVE_GASTO_VENDEDORES_DIA, _janela_dia(agora)),
    )


def resta_vendedores_historico(db: Session, agora: datetime | None = None) -> int:
    """Chamadas disponiveis ao historico sem consumir a reserva dos alertas."""
    return max(0, resta_vendedores(db, agora) - VENDEDORES_RESERVA_ALERTAS)


# --------------------------------------------------------- bloqueio por busca


def espera_do_bloqueio(nivel: int) -> int:
    """Segundos de descanso desta busca, pelo nivel que ela ja acumulou."""
    return ESCALA_DE_BLOQUEIO[min(max(nivel, 0), len(ESCALA_DE_BLOQUEIO) - 1)]


def bloquear_busca(search, agora: datetime | None = None) -> None:
    """Pausa ESTA busca e sobe o nivel dela. As demais seguem varrendo.

    Bloqueio numa busca so costuma ser a busca azarada (uma consulta larga, uma
    pagina funda), e nao o IP barrado: parar o bot inteiro por causa dela seria
    trocar um problema pequeno por um apagao.
    """
    agora = agora or utcnow()
    nivel = search.block_level or 0
    search.blocked_until = agora + timedelta(seconds=espera_do_bloqueio(nivel))
    search.block_level = nivel + 1


def liberar_busca(search) -> None:
    """Varredura limpa: esta busca volta ao nivel zero."""
    search.blocked_until = None
    search.block_level = 0


def busca_bloqueada(search, agora: datetime | None = None) -> bool:
    ate = search.blocked_until
    return ate is not None and (agora or utcnow()) < ate


# ----------------------------------------------------------------- jitter


def ruido_do_intervalo(search_id, agora: datetime) -> float:
    """Ruido deterministico de +-20% no intervalo desta busca neste ciclo.

    Deterministico e por (busca, dia, hora) para que a resposta nao mude entre
    duas leituras do mesmo instante (o painel e o worker precisam concordar) e
    para que o teste possa afirmar o valor em vez de tolerar qualquer um.
    A semente sai de uma tupla de inteiros, cujo `hash` nao depende do
    PYTHONHASHSEED (so o de texto depende).
    """
    semente = hash((search_id, agora.date().toordinal(), agora.hour))
    return random.Random(semente).uniform(-RUIDO_MAXIMO, RUIDO_MAXIMO)


# ------------------------------------------------------- fila unica (gate)


class RequestGate:
    """A fila unica por onde toda requisicao ao Wallapop passa.

    Lock mais espacamento minimo GLOBAL. O sono acontece com o lock na mao de
    proposito: e o que faz duas threads (worker e painel) se enfileirarem em vez
    de dormirem em paralelo e chegarem juntas na API, que era o furo do
    espacamento por cliente.
    """

    def __init__(
        self,
        minimo: float,
        maximo: float,
        clock=time.monotonic,
        sleep=time.sleep,
        ruido=random.uniform,
    ):
        self._minimo = minimo
        self._maximo = maximo
        self._clock = clock
        self._sleep = sleep
        self._ruido = ruido
        self._lock = threading.Lock()
        self._proxima = 0.0
        # Quanto cada thread ja passou parada aqui (vez de outra thread mais o
        # espacamento). Por thread porque o worker desconta do log de "etapa
        # lenta" so a espera DELE, nunca a do painel.
        self._por_thread = threading.local()

    def wait(self) -> None:
        chegada = self._clock()
        with self._lock:
            agora = self._clock()
            espera = self._proxima - agora
            if espera > 0:
                self._sleep(espera)
                agora = self._proxima
            self._proxima = agora + self._ruido(self._minimo, self._maximo)
        self._por_thread.espera = self.espera_acumulada() + (agora - chegada)

    def espera_acumulada(self) -> float:
        """Segundos que a thread que chama ja passou esperando na fila."""
        return getattr(self._por_thread, "espera", 0.0)
