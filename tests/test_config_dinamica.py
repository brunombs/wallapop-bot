"""Configuracao efetiva: o que esta no banco sobrepoe o que veio do .env."""
import os
from dataclasses import replace
from unittest import mock

from sqlalchemy import event, select

from app.config_dinamica import (
    CAMPOS_NO_BANCO,
    assinatura_ia,
    config_efetiva,
    origens,
    valores_no_banco,
)
from app.models import Setting
from app.settings_store import set_settings


def test_banco_vence_env(sf, cfg):
    base = replace(cfg, gemini_api_key="do-env", groq_daily_budget=900,
                   groq_min_interval=2.5, center_lat="40.4168")
    with sf() as s:
        set_settings(s, {"gemini_api_key": "do-painel",
                         "groq_daily_budget": "300",
                         "groq_min_interval": "1.5",
                         "center_lat": "41.3874"})
    with sf() as s:
        efetiva = config_efetiva(s, base)
    assert efetiva.gemini_api_key == "do-painel"
    assert efetiva.groq_daily_budget == 300     # convertido para int
    assert efetiva.groq_min_interval == 1.5     # convertido para float
    assert efetiva.center_lat == "41.3874"
    # campo de infraestrutura nao entra no banco e continua como estava
    assert efetiva.db_path == base.db_path


def test_banco_vazio_devolve_o_config_do_env(sf, cfg):
    base = replace(cfg, gemini_api_key="do-env")
    with sf() as s:
        efetiva = config_efetiva(s, base)
    assert efetiva == base


def test_valor_em_branco_no_banco_nao_apaga_o_env(sf, cfg):
    base = replace(cfg, gemini_api_key="do-env")
    with sf() as s:
        set_settings(s, {"gemini_api_key": "   "})
    with sf() as s:
        assert config_efetiva(s, base).gemini_api_key == "do-env"


def test_valor_invalido_no_banco_cai_para_env_com_aviso(sf, cfg, caplog):
    base = replace(cfg, groq_daily_budget=900, gemini_api_key="do-env")
    with sf() as s:
        set_settings(s, {"groq_daily_budget": "muitos",
                         "gemini_api_key": "do-painel"})
    with sf() as s, caplog.at_level("WARNING"):
        efetiva = config_efetiva(s, base)
    assert efetiva.groq_daily_budget == 900          # caiu para o env
    # o campo torto nao derruba os outros
    assert efetiva.gemini_api_key == "do-painel"
    assert any("groq_daily_budget" in rec.getMessage() for rec in caplog.records)


def test_origens_devolve_painel_env_e_padrao(sf, cfg):
    with sf() as s:
        set_settings(s, {"gemini_api_key": "do-painel"})
    with mock.patch.dict(os.environ, {"GROQ_API_KEY": "do-env"}, clear=True):
        with sf() as s:
            marcas = origens(s, replace(cfg, groq_api_key="do-env"))
    assert marcas["gemini_api_key"] == "painel"
    assert marcas["groq_api_key"] == "env"
    assert marcas["groq_model"] == "padrao"   # default embutido no codigo
    assert marcas["center_lat"] == "padrao"


def test_origens_marca_none_quando_ninguem_definiu(sf, cfg):
    with mock.patch.dict(os.environ, {}, clear=True):
        with sf() as s:
            marcas = origens(s, cfg)
    assert marcas["gemini_api_key"] is None   # Config nasce com string vazia
    assert marcas["groq_api_key"] is None


def test_set_settings_grava_todas_as_chaves_num_commit_so(sf):
    valores = {chave: "1" for chave, _conv in CAMPOS_NO_BANCO.values()}
    commits = []
    with sf() as s:
        event.listen(s, "after_commit", lambda _s: commits.append(1))
        set_settings(s, valores)
    assert commits == [1]
    with sf() as s:
        gravadas = set(s.execute(select(Setting.key)).scalars())
    assert gravadas == set(valores)


def test_valores_no_banco_faz_uma_consulta_so(sf):
    with sf() as s:
        set_settings(s, {"gemini_api_key": "k", "groq_model": "m"})
    consultas = []
    with sf() as s:
        event.listen(s.get_bind(), "before_cursor_execute",
                     lambda *a: consultas.append(a[2]))
        lidos = valores_no_banco(s)
    assert lidos == {"gemini_api_key": "k", "groq_model": "m"}
    assert len(consultas) == 1


def test_assinatura_ia_muda_quando_a_chave_muda(sf, cfg):
    with sf() as s:
        antes = assinatura_ia(s, cfg)
    with sf() as s:
        set_settings(s, {"gemini_api_key": "nova"})
    with sf() as s:
        depois = assinatura_ia(s, cfg)
    assert antes != depois
    # campo que nao decide quem atende a IA nao mexe na assinatura: o pool
    # carrega o recuo em memoria e reconstruir a toa apaga esse recuo
    with sf() as s:
        set_settings(s, {"center_lat": "41.3874"})
    with sf() as s:
        assert assinatura_ia(s, cfg) == depois


def test_piso_de_retencao_fica_fora_do_banco():
    # a trava da janela da mediana nao pode morrer num clique no painel
    assert "piso_retencao_dias" not in CAMPOS_NO_BANCO
