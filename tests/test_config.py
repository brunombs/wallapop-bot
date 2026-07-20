import os
from unittest import mock

from app.config import Config, load_config


def test_defaults():
    with mock.patch.dict(os.environ, {}, clear=True):
        cfg = load_config()
    assert cfg.max_pages == 100
    assert cfg.request_delay_min == 2.0
    assert cfg.confirm_margin == 10
    assert cfg.gemini_analyze_models.startswith("gemini-3.1-flash-lite:500:15")
    assert cfg.db_path == "data/wallapop.db"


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
