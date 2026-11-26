import os
from unittest import mock

from app.config import Config, load_config


def test_defaults():
    with mock.patch.dict(os.environ, {}, clear=True):
        cfg = load_config()
    assert cfg.max_pages == 100
    assert cfg.request_delay_min == 2.0
    assert cfg.confirm_margin == 10
    assert cfg.gemini_analyze_models.startswith("gemini-3.5-flash-lite:500:4")
    assert cfg.gemini_confirm_models.startswith("gemini-3.6-flash:20:12")
    # 26/11/2026: o 3.8 Flash volta ao juiz, mas por ULTIMO (so e chamado se
    # os outros falharem). O Gemma segue fora da analise (5 respostas em 47
    # chamadas, medido em `ai_uso`)
    assert [m.split(":")[0] for m in cfg.gemini_confirm_models.split(",")] == [
        "gemini-3.6-flash", "gemini-3-flash-preview", "gemini-4-hydrogen",
        "gemini-3.8-flash"]
    assert cfg.gemini_confirm_models.endswith("gemini-3.8-flash:20:12:high")
    assert "gemma" not in cfg.gemini_analyze_models
    assert not hasattr(cfg, "groq_api_key")
    assert cfg.db_path == "data/wallapop.db"
    assert (cfg.center_lat, cfg.center_lon) == ("40.4168", "-3.7038")
    assert cfg.piso_retencao_dias == 90
    assert cfg.ref_window_days == 90
    assert cfg.ref_min_samples == 5


def test_env_overrides():
    env = {"MAX_PAGES": "3", "REQUEST_DELAY_MIN": "0.5", "GEMINI_API_KEY": "abc"}
    with mock.patch.dict(os.environ, env, clear=True):
        cfg = load_config()
    assert cfg.max_pages == 3
    assert cfg.request_delay_min == 0.5
    assert cfg.gemini_api_key == "abc"


def test_config_is_frozen():
    cfg = Config()
    try:
        cfg.max_pages = 1
        raised = False
    except Exception:
        raised = True
    assert raised


def test_cadeias_padrao_nao_citam_modelo_que_nao_existe():
    """Nome de modelo morto na cadeia COBRA cota sem nunca responder.

    Conferido contra o `models.list` da API em 02/09/2026: `gemini-3-flash` e
    `gemma-4-26b-it` estavam nos padroes e nao existem (os reais sao
    `gemini-3-flash-preview` e `gemma-4-26b-a4b-it`). O estrago nao e so a
    perna faltar: em `ProviderPool.complete_json`, `_available` deixa passar e
    `_count` gasta uma unidade da cota do dia ANTES da chamada, e so entao o
    404 chega. Ou seja, a perna morta consumia a cota de uma perna viva.

    Esta lista e a dos nomes que ja se provaram inexistentes. Ela nao substitui
    olhar o `models.list` ao trocar a cadeia — so impede a volta destes dois.
    """
    from app.config import Config

    # 23/11/2026: o 2.5 Flash respondia 404, e o 3.5 e o 3.7 Flash sao
    # redirecionados pelo Google para o 3.6 e o 3.8 (mesma cota duas vezes)
    mortos = ("gemini-3-flash:", "gemma-4-26b-it:", "gemini-2.5-flash:",
              "gemini-3.5-flash:", "gemini-3.7-flash:")
    cadeias = f"{Config.gemini_analyze_models},{Config.gemini_confirm_models},"
    for nome in mortos:
        assert nome not in cadeias, f"{nome} nao existe na API do Gemini"
