"""Tela de Sistema: Telegram, IA e backup."""
from __future__ import annotations

import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select

from app import espaco, limites
from app.api.comum import (
    ROTULOS_ORIGEM,
    _cotas_das_cadeias,
    _formulario,
    _numero,
    _redirect,
    _sf,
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
from app.worker import run_backup

router = APIRouter()


# intervalo minimo entre dois testes de IA de verdade (o teste gasta cota)
IA_TEST_COOLDOWN_S = 60.0


# Campos do Telegram editaveis no painel, com o nome que a mensagem de
# "salvo" usa. Moram so na tabela `settings` (nao ha .env para eles).
CAMPOS_TELEGRAM = {
    "telegram_token": "token do bot",
    "telegram_chat_id": "chat do forum principal",
    "telegram_topic_id": "topico global",
    "error_chat_id": "chat de ops",
    "error_topic_id": "topico de alarmes",
    "rotina_topic_id": "topico de rotina",
}


# Nome de cada campo de IA na mensagem de "salvo".
ROTULOS_IA = {
    "gemini_api_key": "chave do Gemini",
    "gemini_analyze_models": "cadeia de analise",
    "center_lat": "latitude do centro",
    "center_lon": "longitude do centro",
}


# Espaco em disco: so leitura no painel (vem do banco ou do env).
CAMPOS_ESPACO = {
    "teto_banco_mb": "Teto do banco (MB)",
    "alerta_banco_mb": "Alerta do banco (MB)",
    "retencao_dias": "Retencao (dias)",
    "poda_payload_dias": "Poda de payload (dias)",
}


# ------------------------------------------------------------------ /system
#
# Uma tela so (onda 4, 12/2026): a saude de agora no topo e o resto em secoes
# recolhidas. O custo de cada bloco foi medido num banco sintetico de 100 mil
# anuncios e 150 mil analises: as tres secoes abaixo passam de ~150 ms (ou
# perto, e a primeira leitura do dbstat do Banco) e por isso so sao montadas
# quando o dono abre a secao, por `GET /system/secao/<nome>`. Sem JS, o link
# "ver" da secao abre o mesmo conteudo numa pagina propria.

TITULOS_PESADAS = {
    "perfis": "Perfis",
    "silencio": "Silêncio contável",
    "banco": "Banco, disco e backups",
}


def _ctx_perfis(request: Request, s, cfg) -> dict:
    return {"perfis": _perfis_com_saude(s)}


def _ctx_silencio(request: Request, s, cfg) -> dict:
    fora_catalogo, sem_chave = _fora_do_catalogo_e_sem_chave(s)
    return {"recusas": _recusas(s), "fora_catalogo": fora_catalogo,
            "sem_chave": sem_chave}


def _ctx_banco(request: Request, s, cfg) -> dict:
    origem_bruta = origens(s, request.app.state.cfg)
    origem_ia = {campo: ROTULOS_ORIGEM[valor]
                 for campo, valor in origem_bruta.items()}
    espaco_cfg = [{"rotulo": rotulo, "valor": getattr(cfg, campo),
                   "origem": origem_ia[campo], "bruto": origem_bruta[campo],
                   "env": ENV_DE_CAMPO[campo]}
                  for campo, rotulo in CAMPOS_ESPACO.items()]
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"), reverse=True)
    return {"banco": espaco.retrato(s, cfg), "espaco_cfg": espaco_cfg,
            "backups": backups}


_CONTEXTOS_PESADAS = {"perfis": _ctx_perfis, "silencio": _ctx_silencio,
                      "banco": _ctx_banco}


@router.get("/system/secao/{nome}")
def secao_sob_demanda(request: Request, nome: str, fragmento: int = 0):
    """O conteudo de uma secao pesada. `fragmento=1` (o JS) devolve so o HTML
    do corpo; sem ele, uma pagina inteira (o link "ver", sem JS)."""
    montar = _CONTEXTOS_PESADAS.get(nome)
    if montar is None:
        raise HTTPException(status_code=404, detail="secao desconhecida")
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        contexto = montar(request, s, cfg)
    if fragmento:
        return templates.TemplateResponse(
            request=request, name=f"_sis_{nome}.html", context=contexto)
    return templates.TemplateResponse(
        request=request, name="sistema_secao.html",
        context={**contexto, "nome": nome, "titulo": TITULOS_PESADAS[nome]})


@router.get("/system")
def system_page(request: Request, msg: str = ""):
    agora = utcnow()
    saude = saude_agora(request)
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        origem_bruta = origens(s, request.app.state.cfg)
        origem_ia = {campo: ROTULOS_ORIGEM[valor]
                    for campo, valor in origem_bruta.items()}
        buscas = _por_busca(s, agora, _incrementais_vazias(request))
        fila = _fila_status(s)
        freio = limites.estado_freio(s)
        failed = s.execute(select(func.count()).select_from(Analysis)
                           .where(Analysis.status == "failed")).scalar()
        ops = s.execute(select(Notification)
                        .where(Notification.reason == "ops")
                        .order_by(Notification.created_at.desc())
                        .limit(20)).scalars().all()
        uncertain_notifications = s.execute(
            select(Notification)
            .where(Notification.status == "delivery_unknown")
            .order_by(Notification.created_at)
        ).scalars().all()
        waiting_seller_count = s.execute(
            select(func.count()).select_from(Notification)
            .where(Notification.status == "waiting_seller")
        ).scalar()
        pending_oldest_seconds = (
            max(0, int((agora - fila["tg_mais_velha"]).total_seconds()))
            if fila["tg_mais_velha"] is not None else None)
        seller_limit = limites.teto_configurado(
            s, limites.CHAVE_VENDEDORES_DIA)
        seller_usage = 0
        if seller_limit > 0:
            seller_limit = limites.teto(s, limites.CHAVE_VENDEDORES_DIA)
            seller_usage = max(0, seller_limit - limites.resta_vendedores(s))
        # Nada oculto (fase de desenvolvimento, painel atras do Tailscale): o
        # valor que vale aparece inteiro, com a procedencia ao lado.
        telegram = {}
        for campo in CAMPOS_TELEGRAM:
            valor = get_setting(s, campo)
            telegram[campo] = {
                "valor": valor,
                "origem": ROTULOS_ORIGEM["painel" if valor.strip() else None]}
        quotas, erro_cadeia = _cotas_das_cadeias(s, cfg)
    worker = request.app.state.worker
    heartbeat_idade_s = None
    _laco, batida = _batida_mais_velha(request.app)
    if batida is not None:
        heartbeat_idade_s = int((agora - batida).total_seconds())
    return templates.TemplateResponse(
        request=request, name="system.html",
        context={"msg": msg, "saude": saude,
                 "com_problema": {d["secao"] for d in saude["detalhes"]},
                 "worker_vivo": bool(worker is not None and worker.is_alive()),
                 "worker_ausente": worker is None,
                 "heartbeat_idade_s": heartbeat_idade_s,
                 "buscas": buscas, "fila": fila, "freio": freio,
                 "failed": failed, "ops": ops,
                 "uncertain_notifications": uncertain_notifications,
                 "unknown_count": len(uncertain_notifications),
                 "waiting_seller_count": waiting_seller_count,
                 "pending_oldest_seconds": pending_oldest_seconds,
                 "seller_usage": seller_usage, "seller_limit": seller_limit,
                 "seller_reserved": limites.VENDEDORES_RESERVA_ALERTAS,
                 "quotas": quotas, "erro_cadeia": erro_cadeia,
                 "telegram": telegram, "cfg": cfg, "origem_ia": origem_ia,
                 "origem_bruta": origem_bruta, "pesadas": TITULOS_PESADAS})


def _intocado(form: dict[str, str], campo: str, valor: str,
              normalizar=lambda v: v.strip()) -> bool:
    """O dono nao mexeu no campo: o valor enviado e o que a pagina mostrou.

    Caso real (23/11/2026): uma aba aberta havia horas regravou os topicos de
    ops com valores velhos por cima dos novos, porque o Salvar mandava a secao
    inteira. Campo que o dono nao tocou nao e gravado, mesmo que o banco tenha
    mudado depois de a pagina abrir. Sem `orig_*` (cliente antigo, teste), o
    campo conta como alterado.
    """
    orig = form.get(f"orig_{campo}")
    return orig is not None and normalizar(orig) == valor


def _lista_do_que_salvou(rotulos: list[str]) -> str:
    return ", ".join(rotulos[:-1]) + " e " + rotulos[-1] if len(rotulos) > 1 \
        else rotulos[0]


@router.post("/system/telegram")
def save_telegram(request: Request, form: dict = Depends(_formulario)):
    salvos = []
    with _sf(request)() as s:
        for campo, rotulo in CAMPOS_TELEGRAM.items():
            if campo not in form:
                continue  # campo de outra secao
            valor = form[campo].strip()
            if _intocado(form, campo, valor):
                continue
            if campo == "telegram_token" and not valor:
                continue  # token em branco nunca apaga o salvo
            if valor == get_setting(s, campo).strip():
                continue
            set_setting(s, campo, valor)
            salvos.append(rotulo)
        s.commit()
    if not salvos:
        return _redirect("/system", "Nada mudou no Telegram: nenhum campo "
                                    "desta secao foi alterado.")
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


@router.post("/system/ia")
def save_ia(request: Request, gemini_api_key: str | None = Form(None),
            limpar_gemini_api_key: bool = Form(False),
            gemini_analyze_models: str | None = Form(None),
            center_lat: str | None = Form(None),
            center_lon: str | None = Form(None),
            form: dict = Depends(_formulario)):
    from app.ai.providers import parse_chain
    from app.config_dinamica import valores_no_banco

    enviados = {
        "gemini_analyze_models": gemini_analyze_models,
        "center_lat": center_lat,
        "center_lon": center_lon,
    }
    # campo ausente no POST e "sem mudanca", nunca "apague": um formulario
    # parcial nao pode zerar o que o dono salvou noutra tela
    enviados = {campo: bruto.strip() for campo, bruto in enviados.items()
                if bruto is not None}
    # A caixa da cadeia aceita um modelo por linha; grava no formato de
    # sempre, separado por virgula e sem espacos.
    for campo in ("gemini_analyze_models",):
        if campo in enviados:
            enviados[campo] = _cadeia_normalizada(enviados[campo])
    # campo que o dono nao tocou nao e gravado nem validado: uma pagina
    # desatualizada nao regrava valor velho, e um campo torto de outra secao
    # nao trava o Salvar desta
    enviados = {
        campo: valor for campo, valor in enviados.items()
        if not _intocado(form, campo, valor,
                         _cadeia_normalizada if campo.endswith("_models")
                         else (lambda v: v.strip()))}
    try:
        for campo in ("gemini_analyze_models",):
            if enviados.get(campo):
                parse_chain(enviados[campo])
        if enviados.get("center_lat"):
            _numero(enviados["center_lat"], float, "a latitude do centro",
                    minimo=-90, maximo=90)
        if enviados.get("center_lon"):
            _numero(enviados["center_lon"], float, "a longitude do centro",
                    minimo=-180, maximo=180)
    except ValueError as exc:
        return _redirect("/system", f"Erro: {exc}")
    # segredo em branco nunca sobrescreve o que ja esta salvo (mesmo padrao do
    # token do Telegram); so o checkbox dedicado apaga de proposito
    for campo, bruto, limpar in (("gemini_api_key", gemini_api_key,
                                  limpar_gemini_api_key),):
        if limpar:
            enviados[campo] = ""
        elif (bruto or "").strip() and not _intocado(form, campo, bruto.strip()):
            enviados[campo] = bruto.strip()
    with _sf(request)() as s:
        efetiva = config_efetiva(s, request.app.state.cfg)
        guardados = valores_no_banco(s)
        valores = {}
        for campo, bruto in enviados.items():
            # gravar o valor que ja vale promoveria o campo a "salvo aqui" sem
            # ninguem ter mudado nada, e a etiqueta de procedencia passaria a
            # mentir sobre o formulario inteiro
            if bruto == str(getattr(efetiva, campo, "") or ""):
                continue
            if not bruto and campo not in guardados:
                continue  # nada salvo aqui: nao ha o que apagar
            valores[campo] = bruto
        if not valores:
            return _redirect("/system", "Nada mudou na configuracao de IA: "
                                        "nenhum campo desta secao foi alterado.")
        set_settings(s, valores)
    salvos = [ROTULOS_IA[campo] + (" (apagada)" if not valores[campo] else "")
              for campo in ROTULOS_IA if campo in valores]
    return _redirect("/system", f"Salvo na IA: {_lista_do_que_salvou(salvos)}.")


def _cadeia_normalizada(texto: str) -> str:
    """Cadeia como o banco guarda: `a:1:2,b:3:4`, sem espacos nem linhas."""
    return ",".join(parte.strip() for parte in re.split(r"[,\n]", texto)
                    if parte.strip())


@router.post("/system/ia/test")
def test_ia(request: Request):
    """Faz uma chamada real de IA com as chaves vigentes e diz quem atendeu.

    Espelha o teste do Telegram pelo mesmo motivo: colar uma chave invalida e
    o erro mais provavel desta tela, e sem prova imediata ele so apareceria
    horas depois como silencio (nenhum anuncio analisado).
    """
    from app.ai.providers import AllProvidersExhausted, MalformedResponse, pool_efetivo

    # Um clique gasta uma requisicao de CADA modelo da cadeia (o pool conta
    # antes de chamar e segue adiante quando o provedor recusa), e cada POST
    # monta um pool novo, sem o recuo em memoria que segura a mao. Sem esta
    # trava, vinte cliques com a chave errada zeravam a cota do dia.
    agora = time.monotonic()
    ultimo = getattr(request.app.state, "ia_test_last", 0.0) or 0.0
    if agora - ultimo < IA_TEST_COOLDOWN_S:
        faltam = int(IA_TEST_COOLDOWN_S - (agora - ultimo)) + 1
        return _redirect("/system", f"Espere {faltam}s para testar de novo "
                                    f"(cada teste gasta cota dos modelos).")
    pool_fn = request.app.state.ia_pool_fn or (
        lambda: pool_efetivo(_sf(request), request.app.state.cfg))
    pool = pool_fn()
    chain = pool.chain_analyze
    if not chain:
        return _redirect(
            "/system", "Configure a chave do Gemini antes de testar.")
    request.app.state.ia_test_last = agora
    try:
        _dados, modelo = pool.complete_json(
            chain,
            "Responda apenas com um objeto JSON, nada mais.",
            'Responda com o JSON exato: {"ok": true}')
    except AllProvidersExhausted as exc:
        falhas = exc.falhas_de_provedor
        if falhas:
            # chave invalida cai aqui: o 401 rotaciona a cadeia igual a um 5xx
            # e chegava como "acabou a cota", que manda o dono esperar amanha
            # por um problema que ele resolve agora
            detalhe = ", ".join(f"{modelo} ({motivo})"
                                for modelo, motivo in falhas.items())
            return _redirect("/system", f"Teste falhou: o provedor recusou a "
                                        f"chamada, confira a chave. {detalhe}")
        return _redirect(
            "/system",
            "Teste falhou: a cota de hoje acabou em todos os provedores configurados.")
    except MalformedResponse as exc:
        return _redirect("/system", f"Teste falhou: resposta invalida de {exc.model}.")
    return _redirect("/system", f"Teste OK: {modelo} respondeu.")


@router.post("/system/backup")
def manual_backup(request: Request):
    cfg = request.app.state.cfg
    dest = run_backup(cfg.db_path, cfg.backup_dir, cfg.backup_keep)
    return _redirect("/system", f"Backup criado: {dest.name}")
