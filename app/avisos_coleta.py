"""Telegram alerts for a stopped collection.

State lives in the settings table, so a restart neither repeats nor loses an
alert. Two independent signals:
- a Wallapop block (every new pause is announced, and the recovery only after a
  sweep that really worked);
- a safety net: no clean sweep for hours, whatever the cause.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.assistente import no_idioma_do_dono
from app.db import MADRID
from app.i18n import _
from app.settings_store import get_setting, set_setting
from app.telegram import notify_ops

CHAVE_ULTIMA_OK = "coleta_ultima_varredura_ok"
CHAVE_PARADA_DESDE = "coleta_bloqueada_desde"
CHAVE_AVISO_PARADA = "coleta_aviso_parada_em"

LIMITE_SEM_VARREDURA = timedelta(hours=3)
REPETIR_AVISO = timedelta(hours=6)


def _ler(db: Session, chave: str) -> datetime | None:
    cru = get_setting(db, chave)
    if not cru:
        return None
    try:
        return datetime.fromisoformat(cru)
    except ValueError:
        return None


def _gravar(db: Session, chave: str, valor: datetime | None) -> None:
    set_setting(db, chave, valor.isoformat() if valor else "")


def formatar_duracao(dur: timedelta) -> str:
    minutos = max(0, int(dur.total_seconds() // 60))
    horas, resto = divmod(minutos, 60)
    if not horas:
        return f"{resto}min"
    return f"{horas}h{resto:02d}" if resto else f"{horas}h"


def hora_de_madri(utc_naive: datetime) -> str:
    """HH:MM in Madrid for a naive UTC datetime."""
    return utc_naive.replace(tzinfo=UTC).astimezone(MADRID).strftime("%H:%M")


def avisar_pausa(db: Session, exc: Exception, ate: datetime, nivel: int, agora: datetime) -> None:
    """Announce a new pause with its end (Madrid time) and how long it has been stopped."""
    desde = _ler(db, CHAVE_PARADA_DESDE)
    if desde is None:
        # Counted from the last clean sweep, the real start of the silence.
        desde = _ler(db, CHAVE_ULTIMA_OK) or agora
        _gravar(db, CHAVE_PARADA_DESDE, desde)
    with no_idioma_do_dono(db):
        notify_ops(
            db,
            _(
                "Wallapop bloqueou (%(erro)s). Coleta pausada ate %(hora)s (Madri), "
                "%(nivel)sa pausa seguida, parada ha %(duracao)s",
                erro=exc,
                hora=hora_de_madri(ate),
                nivel=nivel,
                duracao=formatar_duracao(agora - desde),
            ),
        )


def registrar_varredura_ok(db: Session, agora: datetime) -> None:
    """A sweep really worked: close any open episode and say so once."""
    bloqueada_desde = _ler(db, CHAVE_PARADA_DESDE)
    avisada_em = _ler(db, CHAVE_AVISO_PARADA)
    ultima = _ler(db, CHAVE_ULTIMA_OK)
    with no_idioma_do_dono(db):
        if bloqueada_desde is not None:
            notify_ops(
                db,
                _(
                    "Wallapop voltou a responder: varredura concluida. "
                    "Coleta ficou parada por %(duracao)s",
                    duracao=formatar_duracao(agora - bloqueada_desde),
                ),
            )
        elif avisada_em is not None and ultima is not None:
            notify_ops(
                db,
                _(
                    "Varreduras voltaram ao normal. Ficaram paradas por %(duracao)s",
                    duracao=formatar_duracao(agora - ultima),
                ),
            )
    if bloqueada_desde is not None:
        _gravar(db, CHAVE_PARADA_DESDE, None)
    if avisada_em is not None:
        _gravar(db, CHAVE_AVISO_PARADA, None)
    _gravar(db, CHAVE_ULTIMA_OK, agora)


def verificar_coleta_parada(db: Session, agora: datetime, ha_buscas: bool) -> None:
    """Safety net: warn when no sweep worked for hours, whatever the reason."""
    ultima = _ler(db, CHAVE_ULTIMA_OK)
    if ultima is None or not ha_buscas:
        # First run, or nothing to sweep: start counting from now.
        if ultima is None or _ler(db, CHAVE_AVISO_PARADA) is None:
            _gravar(db, CHAVE_ULTIMA_OK, agora)
        return
    parado = agora - ultima
    if parado < LIMITE_SEM_VARREDURA:
        return
    ultimo_aviso = _ler(db, CHAVE_AVISO_PARADA)
    if ultimo_aviso is not None and agora - ultimo_aviso < REPETIR_AVISO:
        return
    with no_idioma_do_dono(db):
        notify_ops(
            db,
            _(
                "Nenhuma varredura ha %(duracao)s. Confira o status no painel "
                "(bloqueio, cota ou erro de rede).",
                duracao=formatar_duracao(parado),
            ),
        )
    _gravar(db, CHAVE_AVISO_PARADA, agora)
