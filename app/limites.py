"""Anti-ban controls: request quotas, the brake that cuts them after a block,
and the single queue every Wallapop request goes through.

Quotas are stored in `settings` and read through functions with a session, so
they can change at runtime without a restart.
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

# ------------------------------------------------------------------ keys

# Quota settings; the defaults below apply when unset.
CHAVE_PAGINAS_DIA = "paginas_dia"
CHAVE_PAGINAS_HORA = "paginas_hora"
CHAVE_DETALHES_DIA = "detalhes_dia"
CHAVE_VENDEDORES_DIA = "vendedores_dia"
VENDEDORES_RESERVA_ALERTAS = 400
# Brake state is persisted so a restart does not restore full quotas after a block.
CHAVE_PAUSA_ATE = "coleta_pausada_ate"
CHAVE_PAUSA_NIVEL = "coleta_pausa_nivel"
CHAVE_FATOR = "freio_fator"
CHAVE_DESDE = "freio_desde"
# Usage in the current window, stored as "window|count".
CHAVE_GASTO_PAGINAS_DIA = "gasto_paginas_dia"
CHAVE_GASTO_PAGINAS_HORA = "gasto_paginas_hora"
CHAVE_GASTO_DETALHES_DIA = "gasto_detalhes_dia"
CHAVE_GASTO_VENDEDORES_DIA = "gasto_vendedores_dia"

PADROES = {
    # About a quarter of what 2-4 s spacing allows in 24 h.
    CHAVE_PAGINAS_DIA: 5000,
    CHAVE_PAGINAS_HORA: 400,
    # Leaves room for peaks; the per-cycle limit and spacing still prevent bursts.
    CHAVE_DETALHES_DIA: 2000,
    # Separate budget: an old account costs one call, a new one two (/stats).
    CHAVE_VENDEDORES_DIA: 1200,
}


# ------------------------------------------------------------------ brake

FATOR_CHEIO = 100
CORTE_POR_BLOQUEIO = 30
PISO_DO_FREIO = 40
# Recovery is slower than the cut: a block is strong evidence, its absence weak.
DEGRAU_DE_VOLTA = 10
HORAS_LIMPAS_PARA_RELAXAR = 6

# A single block is routine; two cuts in a row mean someone should look.
FATOR_CRITICO = FATOR_CHEIO - 2 * CORTE_POR_BLOQUEIO

# Pause of all Wallapop traffic after a block, in seconds. Retrying every few
# minutes while blocked looks like a bot and can extend the block. The +-5%
# keeps the retries from landing at exact intervals.
ESCALA_DA_PAUSA = (1800, 3600, 7200, 21600)
VARIACAO_DA_PAUSA = 0.05

# Per-search cooldown steps in seconds, separate from the global brake.
ESCALA_DE_BLOQUEIO = (300, 900, 3600)

# Schedule jitter, so searches with the same interval do not fire in bursts.
RUIDO_MAXIMO = 0.20


# The full sweep resumes every cycle and would drain the hourly budget, so it
# leaves enough pages for the incremental sweeps until the hour ends.
def reserva_para_incrementais(intervalos_min: list[int], agora: datetime) -> int:
    """Pages the incremental sweeps will still need before the hour ends.

    One per run of each search, plus one spare that also covers the jitter.
    """
    restante = 60 - agora.minute  # 1..60
    return sum(math.ceil(restante / max(1, int(m or 5))) + 1 for m in intervalos_min)


# Daily detail lookups the full sweep must leave for new listings, which may
# become alerts today. Roughly the daily volume of new listings.
DETALHES_RESERVADOS_PARA_INCREMENTAIS = 400


# Consecutive incremental sweeps returning no items at all across every active
# search. Catches an API change that returns "successful" empty pages.
DEAD_MAN_RUNS = 3


def _get_int(db: Session, chave: str, padrao: int) -> int:
    bruto = get_setting(db, chave)
    if not bruto:
        return padrao
    try:
        return int(bruto)
    except ValueError:
        return padrao


def teto_configurado(db: Session, chave: str) -> int:
    """Configured quota, before the brake."""
    return _get_int(db, chave, PADROES[chave])


def fator_do_freio(db: Session) -> int:
    """Percentage of the quota the brake allows. 100 means no brake."""
    return max(PISO_DO_FREIO, min(FATOR_CHEIO, _get_int(db, CHAVE_FATOR, FATOR_CHEIO)))


def freio_desde(db: Session) -> datetime | None:
    """When the brake last changed."""
    cru = get_setting(db, CHAVE_DESDE)
    if not cru:
        return None
    try:
        quando = datetime.fromisoformat(cru)
    except ValueError:
        # Treated as missing so the brake can still recover.
        return None
    if quando.tzinfo is not None:
        quando = quando.astimezone(UTC).replace(tzinfo=None)
    return quando


def _com_freio(valor: int, fator: int) -> int:
    """Never returns zero: the brake slows the bot down, it never stops it."""
    return max(1, round(valor * fator / 100))


def teto(db: Session, chave: str) -> int:
    """Effective quota: configured value with the brake applied."""
    return _com_freio(teto_configurado(db, chave), fator_do_freio(db))


def registrar_bloqueio(db: Session, agora: datetime | None = None) -> int:
    """Cut the quota after a block and return the new factor.

    Called by the worker, not the client, since the client retries internally
    and would cut several times for a single block.
    """
    novo = max(PISO_DO_FREIO, fator_do_freio(db) - CORTE_POR_BLOQUEIO)
    set_setting(db, CHAVE_FATOR, str(novo))
    set_setting(db, CHAVE_DESDE, (agora or utcnow()).isoformat())
    return novo


def relaxar_freio(db: Session, agora: datetime | None = None) -> int | None:
    """Raise the quota one step after enough clean hours. `None` if unchanged."""
    fator = fator_do_freio(db)
    if fator >= FATOR_CHEIO:
        return None
    desde = freio_desde(db)
    agora = agora or utcnow()
    # A timestamp in the future (clock moved back) counts as expired, or the
    # brake would stay stuck until the clock catches up.
    limpas = agora - desde if desde is not None else None
    if limpas is not None and timedelta(0) <= limpas < timedelta(hours=HORAS_LIMPAS_PARA_RELAXAR):
        return None
    novo = min(FATOR_CHEIO, fator + DEGRAU_DE_VOLTA)
    set_setting(db, CHAVE_FATOR, str(novo))
    # Stamped even at 100% so the panel shows when the brake was released.
    set_setting(db, CHAVE_DESDE, agora.isoformat())
    return novo


def _volta_prevista(
    fator: int, desde: datetime | None, agora: datetime
) -> tuple[datetime | None, datetime | None]:
    """When the next step and full recovery happen, assuming no new block.

    Mirrors `relaxar_freio`. A `None` next step means "on the next cycle".
    """
    if fator >= FATOR_CHEIO:
        return None, None
    janela = timedelta(hours=HORAS_LIMPAS_PARA_RELAXAR)
    faltam = FATOR_CHEIO - fator
    passos = -(-faltam // DEGRAU_DE_VOLTA)  # ceiling division
    vencida = desde is None or desde > agora or agora - desde >= janela
    if vencida:
        return None, agora + janela * (passos - 1)
    return desde + janela, desde + janela * passos


def estado_freio(db: Session, agora: datetime | None = None) -> dict:
    """Brake state and resulting quotas, for the panel."""
    agora = agora or utcnow()
    fator = fator_do_freio(db)
    desde = freio_desde(db)
    proximo, cheio = _volta_prevista(fator, desde, agora)
    estado = {
        "fator": fator,
        "ativo": fator < FATOR_CHEIO,
        "critico": fator <= FATOR_CRITICO,
        "desde": desde.isoformat() if desde else None,
        # Absolute times, since the status page does not refresh itself.
        "proximo_degrau": proximo.isoformat() if proximo else None,
        "teto_cheio_em": cheio.isoformat() if cheio else None,
        "pausada_ate": (p.isoformat() if (p := coleta_pausada_ate(db, agora)) else None),
    }
    for chave in PADROES:
        estado[f"teto_{chave}_configurado"] = teto_configurado(db, chave)
        estado[f"teto_{chave}_efetivo"] = teto(db, chave)
    return estado


# ------------------------------------------------------------------ usage


def _janela_dia(agora: datetime) -> str:
    return agora.strftime("%Y-%m-%d")


def _janela_hora(agora: datetime) -> str:
    return agora.strftime("%Y-%m-%dT%H")


def _gasto(db: Session, chave: str, janela: str) -> int:
    """Usage in this window; a stale window counts as zero, so no reset job is needed."""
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
    """Record what the cycle used. Does not commit.

    Quotas are global, never per search.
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
    """Pages left under the tighter of the daily and hourly quotas.

    The hourly quota prevents a burst after a long pause.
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
    """Detail lookups left today, from a budget separate from pages."""
    agora = agora or now_madrid()
    return max(
        0, teto(db, CHAVE_DETALHES_DIA) - _gasto(db, CHAVE_GASTO_DETALHES_DIA, _janela_dia(agora))
    )


def resta_vendedores(db: Session, agora: datetime | None = None) -> int:
    """Seller lookups left today, from their own budget.

    A configured 0 turns seller lookups off; alerts are still sent without them.
    """
    agora = agora or now_madrid()
    configurado = teto_configurado(db, CHAVE_VENDEDORES_DIA)
    # Checked before `_com_freio`, whose floor of 1 would ignore the zero.
    if configurado <= 0:
        return 0
    return max(
        0,
        _com_freio(configurado, fator_do_freio(db))
        - _gasto(db, CHAVE_GASTO_VENDEDORES_DIA, _janela_dia(agora)),
    )


def resta_vendedores_historico(db: Session, agora: datetime | None = None) -> int:
    """Seller lookups available for backfill, keeping the alert reserve."""
    return max(0, resta_vendedores(db, agora) - VENDEDORES_RESERVA_ALERTAS)


# ------------------------------------------------------------ global pause


def pausar_coleta(db: Session, agora: datetime | None = None, sorteio=random.uniform) -> datetime:
    """Stop every Wallapop request for the next step of the scale; return the end."""
    agora = agora or utcnow()
    nivel = max(0, _get_int(db, CHAVE_PAUSA_NIVEL, 0))
    base = ESCALA_DA_PAUSA[min(nivel, len(ESCALA_DA_PAUSA) - 1)]
    ate = agora + timedelta(seconds=base * (1 + sorteio(-VARIACAO_DA_PAUSA, VARIACAO_DA_PAUSA)))
    set_setting(db, CHAVE_PAUSA_ATE, ate.isoformat())
    set_setting(db, CHAVE_PAUSA_NIVEL, str(nivel + 1))
    return ate


def nivel_da_pausa(db: Session) -> int:
    """How many pauses in a row so far (0 when none)."""
    return max(0, _get_int(db, CHAVE_PAUSA_NIVEL, 0))


def coleta_pausada_ate(db: Session, agora: datetime | None = None) -> datetime | None:
    """End of the current pause, or None if requests may go out."""
    cru = get_setting(db, CHAVE_PAUSA_ATE)
    if not cru:
        return None
    try:
        ate = datetime.fromisoformat(cru)
    except ValueError:
        return None
    return ate if ate > (agora or utcnow()) else None


def liberar_pausa(db: Session) -> None:
    """Back to the first step after a clean sweep."""
    if _get_int(db, CHAVE_PAUSA_NIVEL, 0) or get_setting(db, CHAVE_PAUSA_ATE):
        set_setting(db, CHAVE_PAUSA_NIVEL, "0")
        set_setting(db, CHAVE_PAUSA_ATE, "")


# ------------------------------------------------------- per-search blocks


def espera_do_bloqueio(nivel: int) -> int:
    """Cooldown in seconds for the given block level."""
    return ESCALA_DE_BLOQUEIO[min(max(nivel, 0), len(ESCALA_DE_BLOQUEIO) - 1)]


def bloquear_busca(search, agora: datetime | None = None) -> None:
    """Pause this search and raise its level; other searches keep running."""
    agora = agora or utcnow()
    nivel = search.block_level or 0
    search.blocked_until = agora + timedelta(seconds=espera_do_bloqueio(nivel))
    search.block_level = nivel + 1


def liberar_busca(search) -> None:
    """Reset the search block level after a clean sweep."""
    search.blocked_until = None
    search.block_level = 0


def busca_bloqueada(search, agora: datetime | None = None) -> bool:
    ate = search.blocked_until
    return ate is not None and (agora or utcnow()) < ate


# ----------------------------------------------------------------- jitter


def ruido_do_intervalo(search_id, agora: datetime) -> float:
    """Deterministic +-20% jitter per (search, day, hour).

    Seeded from a tuple of ints, whose hash does not depend on PYTHONHASHSEED.
    """
    semente = hash((search_id, agora.date().toordinal(), agora.hour))
    return random.Random(semente).uniform(-RUIDO_MAXIMO, RUIDO_MAXIMO)


# ------------------------------------------------------------ request gate


class RequestGate:
    """Single queue for every Wallapop request, with global spacing.

    Sleeps while holding the lock, so threads queue up instead of waking
    together.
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
        # Per-thread wait time, so the worker only discounts its own waits.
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
        """Seconds the calling thread has spent waiting in the queue."""
        return getattr(self._por_thread, "espera", 0.0)
