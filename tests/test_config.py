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
