"""Configuracao por variaveis de ambiente com padroes seguros."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    db_path: str = "data/wallapop.db"
    backup_dir: str = "data/backups"
    backup_keep: int = 7
    request_delay_min: float = 2.0
    request_delay_max: float = 4.0
    max_pages: int = 100
    detail_budget_per_cycle: int = 20
    default_interval_minutes: int = 5
    full_sweep_hour: int = 7
    confirm_margin: int = 10
    ai_budget_per_cycle: int = 10
    # Anuncios por CHAMADA de extracao. A cota dos provedores e por requisicao
    # por dia, entao o lote e o que multiplica o alcance de uma cota fixa: 8
    # anuncios por chamada rendem oito vezes mais que o anuncio por chamada da
    # versao anterior. Acima de 10 a atencao do `flash-lite` comeca a cair e ele
    # passa a OMITIR anuncios do lote, que custa a requisicao inteira de novo.
    ai_batch_size: int = 8
    ai_backlog_alert: int = 50
    block_alert_minutes: int = 30
    gemini_api_key: str = ""
    # cadeias no formato modelo:rpd:intervalo[:raciocinio]. Os intervalos respeitam o RPM de
    # cada modelo (15 RPM => 4 s, 30 RPM => 2 s, 5 RPM => 12 s), entao a cadeia
    # nunca bate mais rapido do que a cota por minuto permite.
    # Os nomes sao conferidos contra o `models.list` da API (teste
    # `test_cadeias_padrao_so_citam_modelos_que_existem`): dois nomes daqui
    # nunca existiram — `gemini-3-flash` (o real e `gemini-3-flash-preview`) e
    # `gemma-4-26b-it` (o real e `gemma-4-26b-a4b-it`). Nome morto na cadeia
    # nao e inofensivo: `_available` deixa passar, `_count` gasta uma unidade
    # da cota do dia e so entao o 404 chega, entao a perna morta COBRA sem
    # nunca responder.
    # O Gemma tem RPM 30, mas TPM de so 16 mil: um lote de 8 custa ~4 mil
    # tokens (prompt de ~2.500 medido em 22/11/2026, mais a resposta), entao
    # ele aguenta ~4 chamadas por minuto. Com intervalo de 2 s ele estourava o
    # TPM na terceira chamada; 15 s fica dentro.
    #
    # Revisao de 23/11/2026:
    # - extracao com raciocinio `minimal`: ler titulo e descricao e tarefa
    #   simples (todos os modelos concordaram em 99-100% no "e o produto?",
    #   23 mil pares), e raciocinar menos gasta menos token e responde antes;
    # - sai o `gemma-4-26b-a4b-it`: ele deixava anuncio de fora do lote;
    # - juiz com `high`: e a decisao mais cara (a OLX faz igual, ADR 0027);
    # - saem `gemini-3.7-flash` e `gemini-3.5-flash`, que o Google redireciona
    #   para o 3.8 e o 3.6 (e-mails de 10/2026): eram o mesmo modelo duas
    #   vezes, dividindo a mesma cota; sai `gemini-2.5-flash`, que responde 404.
    #
    # Revisao de 26/11/2026 (medida pela tabela `ai_uso`, nivel gratuito):
    # - sai o `gemma-4-31b-it`: 5 respostas em 47 chamadas (41 HTTP 503);
    # - o `gemini-3.8-flash` deu 0 respostas em 20 chamadas ao juiz (17 HTTP
    #   503 "high demand", 3 timeouts) e saiu em 25/11. Voltou em 26/11 como
    #   ULTIMO da cadeia: so e chamado se os outros falharem, tem cota propria
    #   (20 por dia) e, com o limite de 45 s do juiz, o pior caso e esperar
    #   45 s a mais num alerta que sairia sem juiz;
    # - entra o `gemini-4-hydrogen` no padrao do juiz (ja estava no banco);
    # - o Groq saiu do projeto (39% das respostas fora do formato).
    gemini_analyze_models: str = (
        "gemini-3.5-flash-lite:500:4:minimal,gemini-3.1-flash-lite:500:4:minimal")
    # Segunda olhada (modo sombra, app/ai/olhada.py): comeca no 3.1 porque a
    # cota dele quase nao e usada pela extracao.
    gemini_olhada_models: str = (
        "gemini-3.1-flash-lite:500:4:low,gemini-3.5-flash-lite:500:4:low")
    gemini_confirm_models: str = (
        "gemini-3.6-flash:20:12:high,gemini-3-flash-preview:20:12:high,"
        "gemini-4-hydrogen:20:12:high,gemini-3.8-flash:20:12:high")
    # centro regional das buscas (Madri por padrao); toda requisicao leva
    # latitude e longitude, o Wallapop devolve resultado torto sem elas
    center_lat: str = "40.4168"
    center_lon: str = "-3.7038"
    # espaco em disco e retencao
    teto_banco_mb: int = 5000
    alerta_banco_mb: int = 4000
    retencao_dias: int = 120
    poda_payload_dias: int = 7
    # trava da janela da mediana: fica so em env, fora do painel, para a regua
    # de preco nao morrer num clique distraido
    piso_retencao_dias: int = 90
    ref_window_days: int = 90
    ref_min_samples: int = 5
    log_level: str = "INFO"


def _get(name: str, default, cast):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return cast(raw)


def load_config() -> Config:
    return Config(
        db_path=_get("DB_PATH", "data/wallapop.db", str),
        backup_dir=_get("BACKUP_DIR", "data/backups", str),
        backup_keep=_get("BACKUP_KEEP", 7, int),
        request_delay_min=_get("REQUEST_DELAY_MIN", 2.0, float),
        request_delay_max=_get("REQUEST_DELAY_MAX", 4.0, float),
        max_pages=_get("MAX_PAGES", 100, int),
        detail_budget_per_cycle=_get("DETAIL_BUDGET_PER_CYCLE", 20, int),
        default_interval_minutes=_get("DEFAULT_INTERVAL_MINUTES", 5, int),
        full_sweep_hour=_get("FULL_SWEEP_HOUR", 7, int),
        confirm_margin=_get("CONFIRM_MARGIN", 10, int),
        ai_budget_per_cycle=_get("AI_BUDGET_PER_CYCLE", 10, int),
        ai_batch_size=_get("AI_BATCH_SIZE", 8, int),
        ai_backlog_alert=_get("AI_BACKLOG_ALERT", 50, int),
        block_alert_minutes=_get("BLOCK_ALERT_MINUTES", 30, int),
        gemini_api_key=_get("GEMINI_API_KEY", "", str),
        gemini_analyze_models=_get(
            "GEMINI_ANALYZE_MODELS", Config.gemini_analyze_models, str),
        gemini_olhada_models=_get(
            "GEMINI_OLHADA_MODELS", Config.gemini_olhada_models, str),
        gemini_confirm_models=_get(
            "GEMINI_CONFIRM_MODELS", Config.gemini_confirm_models, str),
        center_lat=_get("CENTER_LAT", "40.4168", str),
        center_lon=_get("CENTER_LON", "-3.7038", str),
        teto_banco_mb=_get("TETO_BANCO_MB", 5000, int),
        alerta_banco_mb=_get("ALERTA_BANCO_MB", 4000, int),
        retencao_dias=_get("RETENCAO_DIAS", 120, int),
        poda_payload_dias=_get("PODA_PAYLOAD_DIAS", 7, int),
        piso_retencao_dias=_get("PISO_RETENCAO_DIAS", 90, int),
        ref_window_days=_get("REF_WINDOW_DAYS", 90, int),
        ref_min_samples=_get("REF_MIN_SAMPLES", 5, int),
        log_level=_get("LOG_LEVEL", "INFO", str),
    )
