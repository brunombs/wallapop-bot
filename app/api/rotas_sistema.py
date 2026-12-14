"""System page: health, Telegram, AI and backup."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select

from app import assistente, espaco, limites, municipios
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
from app.config_dinamica import ENV_DE_CAMPO, config_efetiva, origens
from app.db import utcnow
from app.models import Analysis, Notification
from app.settings_store import get_setting, set_setting, set_settings
from app.telegram import send_test
from app.wallapop.client import proxy_sem_senha
from app.worker import run_backup

router = APIRouter()
log = logging.getLogger(__name__)


# Minimum interval between AI tests, since each test uses quota.
IA_TEST_COOLDOWN_S = 60.0


# Telegram fields editable in the panel, with their label in the "saved"
# message. They exist only in the `settings` table.
CAMPOS_TELEGRAM = {
    "telegram_token": "token do bot",
    "telegram_chat_id": "chat do forum principal",
    "telegram_topic_id": "topico global",
    "error_chat_id": "chat de ops",
    "error_topic_id": "topico de alarmes",
    "rotina_topic_id": "topico de rotina",
}


# Label of each AI field in the "saved" message.
ROTULOS_IA = {
    "gemini_api_key": "chave do Gemini",
    "gemini_analyze_models": "cadeia de analise",
    "centro_nome": "cidade",
    "center_lat": "latitude do centro",
    "center_lon": "longitude do centro",
}


# Disk space settings are read-only in the panel.
CAMPOS_ESPACO = {
    "teto_banco_mb": "Teto do banco (MB)",
    "alerta_banco_mb": "Alerta do banco (MB)",
    "retencao_dias": "Retencao (dias)",
    "poda_payload_dias": "Poda de payload (dias)",
}


# These sections take ~150 ms each on a large database, so they are loaded
# only when opened, via `GET /system/secao/<nome>`.

TITULOS_PESADAS = {
    "perfis": "Perfis",
    "silencio": "Silêncio contável",
    "banco": "Banco, disco e backups",
}


def _ctx_perfis(request: Request, s, cfg) -> dict:
    return {"perfis": _perfis_com_saude(s)}


def _ctx_silencio(request: Request, s, cfg) -> dict:
    fora_catalogo, sem_chave = _fora_do_catalogo_e_sem_chave(s)
    return {"recusas": _recusas(s), "fora_catalogo": fora_catalogo, "sem_chave": sem_chave}


def _ctx_banco(request: Request, s, cfg) -> dict:
    origem_bruta = origens(s, request.app.state.cfg)
    origem_ia = {campo: ROTULOS_ORIGEM[valor] for campo, valor in origem_bruta.items()}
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
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"), reverse=True)
    return {"banco": espaco.retrato(s, cfg), "espaco_cfg": espaco_cfg, "backups": backups}


_CONTEXTOS_PESADAS = {"perfis": _ctx_perfis, "silencio": _ctx_silencio, "banco": _ctx_banco}


@router.get("/system/secao/{nome}")
def secao_sob_demanda(request: Request, nome: str, fragmento: int = 0):
    """A heavy section: just the body with `fragmento=1`, else a full page."""
    montar = _CONTEXTOS_PESADAS.get(nome)
    if montar is None:
        raise HTTPException(status_code=404, detail="secao desconhecida")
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
            "origem": ROTULOS_ORIGEM["painel" if valor.strip() else None],
        }
    return telegram


def _segundos_desde(quando, agora) -> int | None:
    return None if quando is None else int((agora - quando).total_seconds())


@router.get("/system")
def system_page(request: Request, msg: str = ""):
    agora = utcnow()
    saude = saude_agora(request)
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        origem_bruta = origens(s, request.app.state.cfg)
        origem_ia = {campo: ROTULOS_ORIGEM[valor] for campo, valor in origem_bruta.items()}
        buscas = _por_busca(s, agora, _incrementais_vazias(request))
        fila = _fila_status(s)
        freio = limites.estado_freio(s)
        envios = _envios_e_falhas(s)
        seller_usage, seller_limit = _cota_de_vendedores(s)
        telegram = _campos_do_telegram(s)
        idioma = assistente.idioma(s)
        quotas, erro_cadeia = _cotas_das_cadeias(s, cfg)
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


def _lista_do_que_salvou(rotulos: list[str]) -> str:
    return ", ".join(rotulos[:-1]) + " e " + rotulos[-1] if len(rotulos) > 1 else rotulos[0]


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
            salvos.append(rotulo)
        s.commit()
    if not salvos:
        return _redirect(
            "/system", "Nada mudou no Telegram: nenhum campo desta secao foi alterado."
        )
    return _redirect("/system", f"Salvo no Telegram: {_lista_do_que_salvou(salvos)}.")


@router.post("/system/telegram/test")
def test_telegram(request: Request, chat_id: str = Form("")):
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        target = chat_id.strip() or get_setting(s, "error_chat_id")
    if not token or not target:
        return _redirect("/system", "Configure token e chat antes de testar.")
    send_fn = request.app.state.send_test_fn or send_test
    ok, detail = send_fn(token, target)
    prefix = "Teste OK" if ok else "Teste falhou"
    return _redirect("/system", f"{prefix}: {detail}")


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
        _numero(enviados["center_lat"], float, "a latitude do centro", minimo=-90, maximo=90)
    if enviados.get("center_lon"):
        _numero(enviados["center_lon"], float, "a longitude do centro", minimo=-180, maximo=180)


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
            raise ValueError(
                f"cidade desconhecida: {enviados['centro_nome']} (escolha uma da lista)"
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
        return False, f"Erro: {exc}"
    # A blank secret never overwrites the saved one; only the checkbox clears it.
    chave = form.get("gemini_api_key", "").strip()
    if form.get("limpar_gemini_api_key"):
        enviados["gemini_api_key"] = ""
    elif chave and not _intocado(form, "gemini_api_key", chave):
        enviados["gemini_api_key"] = chave
    with _sf(request)() as s:
        valores = _o_que_muda(s, request.app.state.cfg, enviados)
        if not valores:
            return True, "Nada mudou na configuracao de IA: nenhum campo desta secao foi alterado."
        set_settings(s, valores)
    salvos = [
        ROTULOS_IA[campo] + (" (apagada)" if not valores[campo] else "")
        for campo in ROTULOS_IA
        if campo in valores
    ]
    return True, f"Salvo na IA: {_lista_do_que_salvou(salvos)}."


@router.post("/system/ia")
def save_ia(request: Request, form: dict = Depends(_formulario)):
    _ok, msg = salvar_config_ia(request, form)
    return _redirect("/system", msg)


@router.post("/system/idioma")
def save_idioma(request: Request, idioma: str = Form("")):
    if idioma not in assistente.IDIOMAS:
        return _redirect("/system", f"Erro: idioma desconhecido: {idioma}")
    with _sf(request)() as s:
        set_settings(s, {assistente.CHAVE_IDIOMA: idioma})
    return _redirect("/system", "Idioma salvo.")


def _cadeia_normalizada(texto: str) -> str:
    """Chain in the stored format: `a:1:2,b:3:4`."""
    return ",".join(parte.strip() for parte in re.split(r"[,\n]", texto) if parte.strip())


@router.post("/system/ia/test")
def test_ia(request: Request):
    return _redirect("/system", executar_teste_ia(request))


def executar_teste_ia(request: Request) -> str:
    """Make a real AI call with the current keys and report which model answered."""
    from app.ai.providers import AllProvidersExhausted, MalformedResponse, pool_efetivo

    # With a bad key, one click can spend a request on every model in the
    # chain, so repeated clicks could burn the daily quota.
    agora = time.monotonic()
    ultimo = getattr(request.app.state, "ia_test_last", 0.0) or 0.0
    if agora - ultimo < IA_TEST_COOLDOWN_S:
        faltam = int(IA_TEST_COOLDOWN_S - (agora - ultimo)) + 1
        return f"Espere {faltam}s para testar de novo (cada teste gasta cota dos modelos)."
    pool_fn = request.app.state.ia_pool_fn or (
        lambda: pool_efetivo(_sf(request), request.app.state.cfg)
    )
    pool = pool_fn()
    chain = pool.chain_analyze
    if not chain:
        return "Configure a chave do Gemini antes de testar."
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
            return f"Teste falhou: o provedor recusou a chamada, confira a chave. {detalhe}"
        return "Teste falhou: a cota de hoje acabou em todos os provedores configurados."
    except MalformedResponse as exc:
        return f"Teste falhou: resposta invalida de {exc.model}."
    return f"Teste OK: {modelo} respondeu."


@router.post("/system/notifications/{notification_id}/resolve")
def resolve_uncertain_notification(request: Request, notification_id: int, action: str = Form(...)):
    if action not in {"mark_sent", "retry"}:
        raise HTTPException(status_code=400, detail="acao invalida")
    with _sf(request)() as s:
        row = s.get(Notification, notification_id)
        if row is None or row.status != "delivery_unknown":
            raise HTTPException(status_code=409, detail="envio nao esta incerto")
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
    return _redirect("/system", "Envio incerto atualizado.")


@router.post("/system/backup")
def manual_backup(request: Request):
    cfg = request.app.state.cfg
    dest = run_backup(cfg.db_path, cfg.backup_dir, cfg.backup_keep)
    return _redirect("/system", f"Backup criado: {dest.name}")
