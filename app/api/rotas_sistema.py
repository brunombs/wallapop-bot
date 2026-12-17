"""System page: health, Telegram, AI and backup."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from app import assistente, espaco, i18n, limites, municipios
from app.api.comum import (
    ROTULOS_ORIGEM,
    _cotas_das_cadeias,
    _formulario,
    _numero,
    _redirect,
    _sf,
    mascarar,
    templates,
)
from app.api.dados_saude import _batida_mais_velha, _fila_status, _por_busca
from app.api.menu import saude_agora
from app.api.rotas_status import (
    _fora_do_catalogo_e_sem_chave,
    _incrementais_vazias,
    _perfis_com_saude,
    _recusas,
)
from app.config import MAX_COPIAS, MAX_HORAS_DE_BACKUP
from app.config_dinamica import ENV_DE_CAMPO, chave_de, config_efetiva, origens
from app.db import utcnow
from app.i18n import N_, _, lista
from app.models import Analysis, Notification
from app.settings_store import get_setting, set_setting, set_settings
from app.telegram import send_test
from app.wallapop.client import proxy_sem_senha
from app.worker import ordem_do_backup, run_backup

router = APIRouter()
log = logging.getLogger(__name__)


# Minimum interval between AI tests, since each test uses quota.
IA_TEST_COOLDOWN_S = 60.0


# Telegram fields editable in the panel, with their label in the "saved"
# message. They exist only in the `settings` table.
CAMPOS_TELEGRAM = {
    "telegram_token": N_("token do bot"),
    "telegram_chat_id": N_("chat do forum principal"),
    "telegram_topic_id": N_("topico global"),
    "error_chat_id": N_("chat de ops"),
    "error_topic_id": N_("topico de alarmes"),
    "rotina_topic_id": N_("topico de rotina"),
}


# Label of each AI field in the "saved" message.
ROTULOS_IA = {
    "gemini_api_key": N_("chave do Gemini"),
    "gemini_analyze_models": N_("modelos de analise"),
    "centro_nome": N_("cidade"),
    "center_lat": N_("latitude do centro"),
    "center_lon": N_("longitude do centro"),
}


# Disk space settings are read-only in the panel.
CAMPOS_ESPACO = {
    "teto_banco_mb": N_("Teto do banco (MB)"),
    "alerta_banco_mb": N_("Alerta do banco (MB)"),
    "retencao_dias": N_("Retencao (dias)"),
    "poda_payload_dias": N_("Poda de payload (dias)"),
}


# Backup frequencies offered in the panel, in hours; anything else is custom.
FREQUENCIAS_DE_BACKUP = {"diario": 24, "semanal": 168, "quinzenal": 336, "mensal": 720}
ROTULOS_DE_BACKUP = {
    "diario": N_("diário"),
    "semanal": N_("semanal"),
    "quinzenal": N_("quinzenal"),
    "mensal": N_("mensal"),
    "horas": N_("a cada tantas horas"),
}


def _intervalo_de_backup(frequencia: str, horas: str) -> int:
    """Hours between backups from the form; raises ValueError when invalid."""
    if frequencia in FREQUENCIAS_DE_BACKUP:
        return FREQUENCIAS_DE_BACKUP[frequencia]
    if frequencia != "horas":
        raise ValueError(_("frequencia desconhecida: %(valor)s", valor=frequencia))
    _numero(horas, int, _("as horas entre backups"), minimo=1, maximo=MAX_HORAS_DE_BACKUP)
    return int(horas)


def _frequencia_de(intervalo_h: int) -> str:
    return next((k for k, v in FREQUENCIAS_DE_BACKUP.items() if v == intervalo_h), "horas")


# These sections take ~150 ms each on a large database, so they are loaded
# only when opened, via `GET /system/secao/<nome>`.

TITULOS_PESADAS = {
    "perfis": N_("Perfis"),
    "silencio": N_("Silêncio contável"),
    "banco": N_("Banco, disco e backups"),
}


def _ctx_perfis(request: Request, s, cfg) -> dict:
    return {"perfis": _perfis_com_saude(s)}


def _ctx_silencio(request: Request, s, cfg) -> dict:
    fora_catalogo, sem_chave = _fora_do_catalogo_e_sem_chave(s)
    return {"recusas": _recusas(s), "fora_catalogo": fora_catalogo, "sem_chave": sem_chave}


def _ctx_banco(request: Request, s, cfg) -> dict:
    origem_bruta = origens(s, request.app.state.cfg)
    origem_ia = {campo: _(ROTULOS_ORIGEM[valor]) for campo, valor in origem_bruta.items()}
    espaco_cfg = [
        {
            "rotulo": rotulo,
            "valor": getattr(cfg, campo),
            "origem": origem_ia[campo],
            "bruto": origem_bruta[campo],
            "env": ENV_DE_CAMPO[campo],
        }
        for campo, rotulo in CAMPOS_ESPACO.items()
    ]
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"), key=ordem_do_backup, reverse=True)
    return {
        "banco": espaco.retrato(s, cfg),
        "espaco_cfg": espaco_cfg,
        "backups": backups,
        "frequencias": ROTULOS_DE_BACKUP,
        "frequencia": _frequencia_de(cfg.backup_intervalo_horas),
        "horas": cfg.backup_intervalo_horas,
        "copias": cfg.backup_keep,
    }


_CONTEXTOS_PESADAS = {"perfis": _ctx_perfis, "silencio": _ctx_silencio, "banco": _ctx_banco}


@router.get("/system/secao/{nome}")
def secao_sob_demanda(request: Request, nome: str, fragmento: int = 0):
    """A heavy section: just the body with `fragmento=1`, else a full page."""
    montar = _CONTEXTOS_PESADAS.get(nome)
    if montar is None:
        raise HTTPException(status_code=404, detail=_("secao desconhecida"))
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        contexto = montar(request, s, cfg)
    if fragmento:
        return templates.TemplateResponse(
            request=request, name=f"_sis_{nome}.html", context=contexto
        )
    return templates.TemplateResponse(
        request=request,
        name="sistema_secao.html",
        context={**contexto, "nome": nome, "titulo": TITULOS_PESADAS[nome]},
    )


def _envios_e_falhas(s) -> dict:
    """Context of the failed analyses, ops notices and stuck deliveries."""
    failed = s.execute(
        select(func.count()).select_from(Analysis).where(Analysis.status == "failed")
    ).scalar()
    ops = (
        s.execute(
            select(Notification)
            .where(Notification.reason == "ops")
            .order_by(Notification.created_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    incertos = (
        s.execute(
            select(Notification)
            .where(Notification.status == "delivery_unknown")
            .order_by(Notification.created_at)
        )
        .scalars()
        .all()
    )
    esperando_vendedor = s.execute(
        select(func.count())
        .select_from(Notification)
        .where(Notification.status == "waiting_seller")
    ).scalar()
    return {
        "failed": failed,
        "ops": ops,
        "uncertain_notifications": incertos,
        "unknown_count": len(incertos),
        "waiting_seller_count": esperando_vendedor,
    }


def _cota_de_vendedores(s) -> tuple[int, int]:
    """Today's seller lookups as (used, limit)."""
    limite = limites.teto_configurado(s, limites.CHAVE_VENDEDORES_DIA)
    if limite <= 0:
        return 0, limite
    limite = limites.teto(s, limites.CHAVE_VENDEDORES_DIA)
    return max(0, limite - limites.resta_vendedores(s)), limite


def _campos_do_telegram(s) -> dict:
    telegram = {}
    for campo in CAMPOS_TELEGRAM:
        valor = get_setting(s, campo)
        telegram[campo] = {
            "valor": mascarar(valor) if campo == "telegram_token" else valor,
            "origem": _(ROTULOS_ORIGEM["painel" if valor.strip() else None]),
        }
    return telegram


def _segundos_desde(quando, agora) -> int | None:
    return None if quando is None else int((agora - quando).total_seconds())


@router.get("/system")
def system_page(request: Request, msg: str = ""):
    agora = utcnow()
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        origem_bruta = origens(s, request.app.state.cfg)
        origem_ia = {campo: _(ROTULOS_ORIGEM[valor]) for campo, valor in origem_bruta.items()}
        buscas = _por_busca(s, agora, _incrementais_vazias(request))
        fila = _fila_status(s)
        freio = limites.estado_freio(s, agora)
        envios = _envios_e_falhas(s)
        seller_usage, seller_limit = _cota_de_vendedores(s)
        telegram = _campos_do_telegram(s)
        idioma = assistente.idioma(s)
        quotas, erro_cadeia = _cotas_das_cadeias(s, cfg)
    saude = saude_agora(
        request,
        fila=fila,
        freio=freio,
        buscas=buscas,
        incertos=envios["unknown_count"],
    )
    pendente_s = _segundos_desde(fila["tg_mais_velha"], agora)
    worker = request.app.state.worker
    _laco, batida = _batida_mais_velha(request.app)
    return templates.TemplateResponse(
        request=request,
        name="system.html",
        context={
            "msg": msg,
            "saude": saude,
            "com_problema": {d["secao"] for d in saude["detalhes"]},
            "worker_vivo": bool(worker is not None and worker.is_alive()),
            "worker_ausente": worker is None,
            "heartbeat_idade_s": _segundos_desde(batida, agora),
            "buscas": buscas,
            "fila": fila,
            "freio": freio,
            **envios,
            "pending_oldest_seconds": None if pendente_s is None else max(0, pendente_s),
            "seller_usage": seller_usage,
            "seller_limit": seller_limit,
            "seller_reserved": limites.VENDEDORES_RESERVA_ALERTAS,
            "quotas": quotas,
            "erro_cadeia": erro_cadeia,
            "telegram": telegram,
            "idiomas": assistente.IDIOMAS,
            "idioma": idioma,
            "chave_gemini": mascarar(cfg.gemini_api_key),
            "cfg": cfg,
            "proxy_wallapop": proxy_sem_senha(cfg.wallapop_proxy),
            "origem_ia": origem_ia,
            "origem_bruta": origem_bruta,
            "pesadas": TITULOS_PESADAS,
        },
    )


def _intocado(form: dict[str, str], campo: str, valor: str, normalizar=lambda v: v.strip()) -> bool:
    """True when the submitted value equals the hidden `orig_<campo>` value.

    Untouched fields are not saved, so a stale tab cannot overwrite newer
    values. Without `orig_*` the field counts as changed.
    """
    orig = form.get(f"orig_{campo}")
    return orig is not None and normalizar(orig) == valor


@router.post("/system/telegram")
def save_telegram(request: Request, form: dict = Depends(_formulario)):
    salvos = []
    with _sf(request)() as s:
        for campo, rotulo in CAMPOS_TELEGRAM.items():
            if campo not in form:
                continue  # field from another section
            valor = form[campo].strip()
            if _intocado(form, campo, valor):
                continue
            if campo == "telegram_token" and not valor:
                continue  # a blank token never clears the saved one
            if valor == get_setting(s, campo).strip():
                continue
            set_setting(s, campo, valor)
            salvos.append(_(rotulo))
        s.commit()
    if not salvos:
        msg = _("Nada mudou no Telegram: nenhum campo desta secao foi alterado.")
        return _redirect("/system", msg)
    return _redirect("/system", _("Salvo no Telegram: %(campos)s.", campos=lista(salvos)))


@router.post("/system/telegram/test")
def test_telegram(request: Request, chat_id: str = Form("")):
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        target = chat_id.strip() or get_setting(s, "error_chat_id")
    if not token or not target:
        return _redirect("/system", _("Configure token e chat antes de testar."))
    send_fn = request.app.state.send_test_fn or send_test
    ok, detail = send_fn(token, target)
    modelo = _("Teste OK: %(detalhe)s") if ok else _("Teste falhou: %(detalhe)s")
    return _redirect("/system", modelo % {"detalhe": detail}, erro=not ok)


def _campos_alterados(form: dict[str, str], enviados: dict[str, str | None]) -> dict[str, str]:
    """Normalized values of the fields the user actually edited."""
    alterados = {}
    for campo, bruto in enviados.items():
        if bruto is None:
            continue  # a missing field means "no change", never "clear"
        # The chain box takes one model per line; store it comma separated.
        normalizar = _cadeia_normalizada if campo.endswith("_models") else str.strip
        valor = normalizar(bruto.strip())
        # Untouched fields are neither saved nor validated.
        if not _intocado(form, campo, valor, normalizar):
            alterados[campo] = valor
    return alterados


def _validar_ia(enviados: dict[str, str]) -> None:
    """Raise ValueError for a chain or coordinate that does not parse."""
    from app.ai.providers import parse_chain

    if enviados.get("gemini_analyze_models"):
        parse_chain(enviados["gemini_analyze_models"])
    if enviados.get("center_lat"):
        _numero(enviados["center_lat"], float, _("a latitude do centro"), minimo=-90, maximo=90)
    if enviados.get("center_lon"):
        _numero(enviados["center_lon"], float, _("a longitude do centro"), minimo=-180, maximo=180)


def _o_que_muda(session, cfg, enviados: dict[str, str]) -> dict[str, str]:
    from app.config_dinamica import valores_no_banco

    efetiva = config_efetiva(session, cfg)
    guardados = valores_no_banco(session)
    valores = {}
    for campo, bruto in enviados.items():
        # Saving the effective value would wrongly mark it as "saved here".
        if bruto == str(getattr(efetiva, campo, "") or ""):
            continue
        if not bruto and campo not in guardados:
            continue  # nothing saved here to clear
        valores[campo] = bruto
    return valores


def _aplicar_cidade(enviados: dict[str, str]) -> None:
    """A chosen city sets name and coordinates; hand-typed coordinates drop the name."""
    if enviados.get("centro_nome"):
        m = municipios.por_rotulo(enviados["centro_nome"])
        if m is None:
            cidade = enviados["centro_nome"]
            raise ValueError(
                _("cidade desconhecida: %(cidade)s (escolha uma da lista)", cidade=cidade)
            )
        enviados.update(centro_nome=m.rotulo, center_lat=str(m.lat), center_lon=str(m.lon))
    elif "center_lat" in enviados or "center_lon" in enviados:
        enviados["centro_nome"] = ""


def salvar_config_ia(request: Request, form: dict[str, str]) -> tuple[bool, str]:
    """Save the AI and center fields present in `form`; returns (ok, message)."""
    enviados = _campos_alterados(
        form,
        {
            campo: form.get(campo)
            for campo in ("gemini_analyze_models", "centro_nome", "center_lat", "center_lon")
        },
    )
    try:
        _validar_ia(enviados)
        _aplicar_cidade(enviados)
    except ValueError as exc:
        return False, _("Erro: %(erro)s", erro=exc)
    # A blank secret never overwrites the saved one; only the checkbox clears it.
    chave = form.get("gemini_api_key", "").strip()
    if form.get("limpar_gemini_api_key"):
        enviados["gemini_api_key"] = ""
    elif chave and not _intocado(form, "gemini_api_key", chave):
        enviados["gemini_api_key"] = chave
    with _sf(request)() as s:
        valores = _o_que_muda(s, request.app.state.cfg, enviados)
        if not valores:
            return True, _(
                "Nada mudou na configuracao de IA: nenhum campo desta secao foi alterado."
            )
        set_settings(s, valores)
    salvos = [
        _(ROTULOS_IA[campo]) + ("" if valores[campo] else " " + _("(apagada)"))
        for campo in ROTULOS_IA
        if campo in valores
    ]
    return True, _("Salvo na IA: %(campos)s.", campos=lista(salvos))


@router.post("/system/ia")
def save_ia(request: Request, form: dict = Depends(_formulario)):
    ok, msg = salvar_config_ia(request, form)
    return _redirect("/system", msg, erro=not ok)


def _volta_segura(volta: str) -> str | None:
    """A same-site path from the language selector, without any flash message."""
    if not volta.startswith("/") or volta.startswith("//") or "\\" in volta:
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in volta):
        return None
    caminho, _sep, consulta = volta.partition("?")
    resto = [(k, v) for k, v in parse_qsl(consulta) if k not in ("msg", "erro")]
    return f"{caminho}?{urlencode(resto)}" if resto else caminho


@router.post("/system/idioma")
def save_idioma(request: Request, idioma: str = Form(""), volta: str = Form("")):
    if idioma not in assistente.IDIOMAS:
        msg = _("Erro: idioma desconhecido: %(idioma)s", idioma=idioma)
        return _redirect("/system", msg, erro=True)
    with _sf(request)() as s:
        set_settings(s, {assistente.CHAVE_IDIOMA: idioma})
    destino = _volta_segura(volta)
    if destino:
        return RedirectResponse(destino, status_code=303)
    # This answer is already in the new language.
    i18n.definir(idioma)
    return _redirect("/system", _("Idioma salvo."))


def _cadeia_normalizada(texto: str) -> str:
    """Chain in the stored format: `a:1:2,b:3:4`."""
    return ",".join(parte.strip() for parte in re.split(r"[,\n]", texto) if parte.strip())


@router.post("/system/ia/test")
def test_ia(request: Request):
    ok, msg = executar_teste_ia(request)
    return _redirect("/system", msg, erro=not ok)


def executar_teste_ia(request: Request) -> tuple[bool, str]:
    """Make a real AI call with the current keys; returns (ok, message)."""
    from app.ai.providers import AllProvidersExhausted, MalformedResponse, pool_efetivo

    # With a bad key, one click can spend a request on every model in the
    # chain, so repeated clicks could burn the daily quota.
    agora = time.monotonic()
    ultimo = getattr(request.app.state, "ia_test_last", None)
    if ultimo is None:
        ultimo = float("-inf")
    if agora - ultimo < IA_TEST_COOLDOWN_S:
        faltam = int(IA_TEST_COOLDOWN_S - (agora - ultimo)) + 1
        return True, _(
            "Espere %(s)ss para testar de novo (cada teste gasta cota dos modelos).", s=faltam
        )
    pool_fn = request.app.state.ia_pool_fn or (
        lambda: pool_efetivo(_sf(request), request.app.state.cfg)
    )
    pool = pool_fn()
    chain = pool.chain_analyze
    if not chain:
        return True, _("Configure a chave do Gemini antes de testar.")
    request.app.state.ia_test_last = agora
    try:
        _dados, modelo = pool.complete_json(
            chain,
            "Responda apenas com um objeto JSON, nada mais.",
            'Responda com o JSON exato: {"ok": true}',
        )
    except AllProvidersExhausted as exc:
        falhas = exc.falhas_de_provedor
        if falhas:
            # An invalid key lands here (401 rotates the chain like a 5xx), so
            # report it as a key problem rather than exhausted quota.
            detalhe = ", ".join(f"{modelo} ({motivo})" for modelo, motivo in falhas.items())
            return False, _(
                "Teste falhou: o provedor recusou a chamada, confira a chave. %(detalhe)s",
                detalhe=detalhe,
            )
        return False, _("Teste falhou: a cota de hoje acabou em todos os provedores configurados.")
    except MalformedResponse as exc:
        return False, _("Teste falhou: resposta invalida de %(modelo)s.", modelo=exc.model)
    return True, _("Teste OK: %(modelo)s respondeu.", modelo=modelo)


@router.post("/system/notifications/{notification_id}/resolve")
def resolve_uncertain_notification(request: Request, notification_id: int, action: str = Form(...)):
    if action not in {"mark_sent", "retry"}:
        raise HTTPException(status_code=400, detail=_("acao invalida"))
    with _sf(request)() as s:
        row = s.get(Notification, notification_id)
        if row is None or row.status != "delivery_unknown":
            raise HTTPException(status_code=409, detail=_("envio nao esta incerto"))
        row.status = "sent" if action == "mark_sent" else "pending"
        row.error = f"resolvido manualmente: {action}"
        if action == "mark_sent":
            row.sent_at = row.sent_at or utcnow()
        transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
        s.commit()
    log.info(
        "notification transition notification_id=%s status=%s "
        "seller_result=%s telegram_message_id=%s",
        *transition,
    )
    return _redirect("/system", _("Envio incerto atualizado."))


@router.post("/system/backup")
def manual_backup(request: Request):
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
    dest = run_backup(cfg.db_path, cfg.backup_dir, cfg.backup_keep, com_hora=True)
    return _redirect("/system", _("Backup criado: %(nome)s", nome=dest.name))


@router.post("/system/backup/agenda")
def salvar_agenda_de_backup(
    request: Request, frequencia: str = Form(""), horas: str = Form(""), copias: str = Form("")
):
    try:
        intervalo = _intervalo_de_backup(frequencia, horas.strip())
        _numero(copias.strip(), int, _("as copias guardadas"), minimo=1, maximo=MAX_COPIAS)
    except ValueError as exc:
        return _redirect("/system", _("Erro: %(erro)s", erro=exc), erro=True)
    with _sf(request)() as s:
        set_settings(
            s,
            {
                chave_de("backup_intervalo_horas"): str(intervalo),
                chave_de("backup_keep"): str(int(copias)),
            },
        )
    return _redirect("/system", _("Agenda de backup salva."))
