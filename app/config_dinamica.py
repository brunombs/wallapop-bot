"""Configuracao efetiva: o que esta no banco sobrepoe o que esta no `.env`.

Por que: o painel tem que ser autossuficiente. Trocar a chave do Gemini nao
pode exigir editar arquivo no servidor, rebuildar imagem e reiniciar container,
o oposto de "um site que se opera pelo navegador".

A ordem "banco vence env" nao e nova aqui: e a mesma que o Telegram ja usava
para token e chat de erros desde que o dashboard ganhou o formulario. Este
modulo generaliza a ideia para as credenciais de IA e o centro regional, e
devolve um `Config` inteiro, para que quem consome nao precise saber de onde
cada campo veio.

O `.env` continua sendo lido como ultimo recurso, de proposito: e ele que
garante que a instalacao nao fique sem IA enquanto o dono nao salva nada pelo
painel. Depois disso as linhas podem sair do `.env` e nada muda.

Cuidado ao acrescentar campo aqui: so entra o que e seguro trocar a quente. Os
campos de infraestrutura (`db_path`, `backup_dir`, `log_level`) ficam de fora
porque sao lidos antes de existir banco para consultar.
"""
from __future__ import annotations

import logging
import os
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Config, load_config
from app.models import Setting

log = logging.getLogger(__name__)

# campo do Config -> (chave na tabela settings, conversor)
CAMPOS_NO_BANCO: dict[str, tuple[str, type]] = {
    "gemini_api_key": ("gemini_api_key", str),
    "gemini_analyze_models": ("gemini_analyze_models", str),
    "gemini_confirm_models": ("gemini_confirm_models", str),
    "groq_api_key": ("groq_api_key", str),
    "groq_model": ("groq_model", str),
    "groq_daily_budget": ("groq_daily_budget", int),
    "groq_min_interval": ("groq_min_interval", float),
    "center_lat": ("center_lat", str),
    "center_lon": ("center_lon", str),
    # Espaco em disco: entram os quatro que o dono muda quando o servidor muda.
    # Fica de fora `piso_retencao_dias`, a trava amarrada a `ref_window_days`:
    # trava editavel a quente e como a regua de preco morre num clique
    # distraido. Continua so em env.
    "teto_banco_mb": ("teto_banco_mb", int),
    "alerta_banco_mb": ("alerta_banco_mb", int),
    "retencao_dias": ("retencao_dias", int),
    "poda_payload_dias": ("poda_payload_dias", int),
}

# `telegram_token` e `error_chat_id` tambem moram em `settings`, mas nao viram
# campo de `Config`: sao lidos direto por `app/telegram.py` a cada envio.

# Os campos que decidem QUEM atende a IA. Mudou um deles, o pool do worker
# precisa ser reconstruido (ver `assinatura_ia`).
CAMPOS_DE_IA = (
    "gemini_api_key",
    "gemini_analyze_models",
    "gemini_confirm_models",
    "groq_api_key",
    "groq_model",
    "groq_daily_budget",
    "groq_min_interval",
)

# variavel de ambiente correspondente a cada campo, para a etiqueta de
# procedencia que o painel mostra
ENV_DE_CAMPO: dict[str, str] = {
    "gemini_api_key": "GEMINI_API_KEY",
    "gemini_analyze_models": "GEMINI_ANALYZE_MODELS",
    "gemini_confirm_models": "GEMINI_CONFIRM_MODELS",
    "groq_api_key": "GROQ_API_KEY",
    "groq_model": "GROQ_MODEL",
    "groq_daily_budget": "GROQ_DAILY_BUDGET",
    "groq_min_interval": "GROQ_MIN_INTERVAL",
    "center_lat": "CENTER_LAT",
    "center_lon": "CENTER_LON",
    "teto_banco_mb": "TETO_BANCO_MB",
    "alerta_banco_mb": "ALERTA_BANCO_MB",
    "retencao_dias": "RETENCAO_DIAS",
    "poda_payload_dias": "PODA_PAYLOAD_DIAS",
}


def chave_de(campo: str) -> str:
    """Nome da linha em `settings` que guarda este campo."""
    return CAMPOS_NO_BANCO[campo][0]


def valores_no_banco(session: Session) -> dict[str, str]:
    """Os campos gravados pelo painel, ja sem vazios.

    Uma consulta so: `config_efetiva` e chamada em rota que o painel bate a
    cada troca de aba, e treze `session.get` seriam treze idas ao banco.
    """
    chaves = [chave for chave, _conv in CAMPOS_NO_BANCO.values()]
    linhas = session.execute(
        select(Setting.key, Setting.value).where(Setting.key.in_(chaves))).all()
    por_chave = {k: v.strip() for k, v in linhas if v and v.strip()}
    return {
        campo: por_chave[chave]
        for campo, (chave, _conv) in CAMPOS_NO_BANCO.items()
        if chave in por_chave
    }


def config_efetiva(session: Session, cfg: Config | None = None) -> Config:
    """O `Config` que vale de verdade: o `.env` com o banco por cima."""
    cfg = cfg or load_config()
    guardados = valores_no_banco(session)
    mudancas: dict[str, object] = {}
    for campo, bruto in guardados.items():
        conversor = CAMPOS_NO_BANCO[campo][1]
        try:
            mudancas[campo] = conversor(bruto)
        except (TypeError, ValueError):
            # Valor impossivel no banco nao pode derrubar a configuracao
            # inteira: cai para o env e avisa alto, senao vira silencio.
            log.warning("config: valor invalido em settings.%s (%r), usando o do .env",
                        chave_de(campo), bruto)
    return replace(cfg, **mudancas) if mudancas else cfg


def origens(session: Session, cfg: Config | None = None) -> dict[str, str | None]:
    """De onde cada campo esta vindo: "painel", "env", "padrao" ou None.

    O painel exibe isso ao lado de cada campo. Sem essa etiqueta, um campo
    preenchido nao distingue "eu salvei isto aqui" de "isto ainda vem do
    arquivo do servidor", que e justamente a duvida que este modulo existe para
    acabar.

    A pergunta e respondida olhando o `os.environ` DIRETO, e nao o valor do
    `Config`. Campos como as cadeias de modelos e o centro regional tem padrao
    embutido no codigo, entao um `Config` preenchido nao prova que alguem
    escreveu aquilo num arquivo: numa instalacao nova, sem `.env` e sem banco,
    todos eles diriam "vem do .env" sobre um valor que ninguem pos la.
    """
    guardados = valores_no_banco(session)
    efetiva = config_efetiva(session, cfg)
    out: dict[str, str | None] = {}
    for campo in CAMPOS_NO_BANCO:
        if campo in guardados:
            out[campo] = "painel"
        elif (os.environ.get(ENV_DE_CAMPO[campo]) or "").strip():
            out[campo] = "env"
        elif str(getattr(efetiva, campo, "") or "").strip():
            # Nem banco nem ambiente: e o default do dataclass em `app/config.py`.
            out[campo] = "padrao"
        else:
            out[campo] = None
    return out


def assinatura_de_config(cfg: Config) -> tuple:
    """Retrato dos campos de IA de um `Config` qualquer, sem tocar no banco."""
    return tuple(getattr(cfg, campo) for campo in CAMPOS_DE_IA)


def assinatura_ia(session: Session, cfg: Config | None = None) -> tuple:
    """Retrato dos campos de IA em vigor, para detectar mudanca entre ciclos.

    O worker reconstroi o `ProviderPool` quando esta tupla muda, e SO quando
    muda: o pool carrega em memoria o intervalo entre chamadas
    (`_last_call`) e o recuo por (cadeia, modelo) diante de erro transitorio
    (`_disabled_until`, cujo tempo passou a vir do retry-after do provedor
    quando ha um, 03/09/2026), que reconstruir apagaria, e o bot voltaria a
    bater num provedor que acabou de recusar.
    """
    return assinatura_de_config(config_efetiva(session, cfg))
