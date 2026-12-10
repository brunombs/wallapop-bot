import os
from unittest import mock

from app.config import Config, load_config


def test_config_sem_variaveis_de_ambiente_usa_os_padroes():
    with mock.patch.dict(os.environ, {}, clear=True):
        cfg = load_config()
    assert cfg.max_pages == 100
    assert cfg.request_delay_min == 2.0
    assert cfg.gemini_analyze_models.startswith("gemini-3.5-flash-lite:500:4")
    # Gemma stays out of analysis (5 answers in 47 calls, see `ai_uso`)
    assert "gemma" not in cfg.gemini_analyze_models
    assert not hasattr(cfg, "groq_api_key")
    assert cfg.db_path == "data/wallapop.db"
    assert (cfg.center_lat, cfg.center_lon) == ("40.4168", "-3.7038")
    assert cfg.piso_retencao_dias == 90
    assert cfg.ref_window_days == 90
    assert cfg.ref_min_samples == 5


def test_variaveis_de_ambiente_sobrescrevem_os_padroes():
    env = {"MAX_PAGES": "3", "REQUEST_DELAY_MIN": "0.5", "GEMINI_API_KEY": "abc"}
    with mock.patch.dict(os.environ, env, clear=True):
        cfg = load_config()
    assert cfg.max_pages == 3
    assert cfg.request_delay_min == 0.5
    assert cfg.gemini_api_key == "abc"


def test_config_e_imutavel():
    cfg = Config()
    try:
        cfg.max_pages = 1
        raised = False
    except Exception:
        raised = True
    assert raised


def test_cadeias_padrao_nao_citam_modelo_que_nao_existe():
    """Default chains must not name models that do not exist.

    A dead model still spends quota: `ProviderPool._count` charges the daily quota
    before the call, and only then the 404 arrives. Not a substitute for checking
    `models.list` when changing the chain.
    """
    from app.config import Config

    # 2.5 Flash returns 404; 3.5 and 3.7 Flash are redirected by Google to 3.6
    # and 3.8 (the same quota twice)
    mortos = (
        "gemini-3-flash:",
        "gemma-4-26b-it:",
        "gemini-2.5-flash:",
        "gemini-3.5-flash:",
        "gemini-3.7-flash:",
    )
    cadeias = f"{Config.gemini_analyze_models},"
    for nome in mortos:
        assert nome not in cadeias, f"{nome} nao existe na API do Gemini"


def test_config_guarda_tres_copias_de_backup_por_padrao(monkeypatch):
    monkeypatch.delenv("BACKUP_KEEP", raising=False)
    assert Config().backup_keep == 3
    assert load_config().backup_keep == 3
