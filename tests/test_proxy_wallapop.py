"""Optional HTTP proxy for every Wallapop request (API and image CDN)."""

from dataclasses import replace
from unittest import mock

import pytest

from app.config import load_config
from app.config_dinamica import cfg_do_cliente
from app.settings_store import set_settings
from app.wallapop.client import WallapopClient, proxy_sem_senha

PROXY = "http://192.0.2.10:8888"


def _sessao_criada_com(cfg) -> dict:
    with mock.patch("curl_cffi.requests.Session") as sessao:
        WallapopClient(cfg)
    return sessao.call_args.kwargs


def test_sem_proxy_a_sessao_sai_direto(cfg):
    kwargs = _sessao_criada_com(replace(cfg, wallapop_proxy=""))
    assert kwargs["proxies"] is None
    assert kwargs["impersonate"] == "chrome"


def test_com_proxy_api_e_cdn_saem_pelo_proxy(cfg):
    kwargs = _sessao_criada_com(replace(cfg, wallapop_proxy=f"  {PROXY} "))
    assert kwargs["proxies"] == {"https": PROXY, "http": PROXY}


def test_imagens_do_cdn_usam_a_mesma_sessao_do_cliente(cfg):
    with mock.patch("curl_cffi.requests.Session") as sessao:
        cliente = WallapopClient(replace(cfg, wallapop_proxy=PROXY))
    assert cliente.imagens()._session is sessao.return_value


def test_proxy_vem_do_env(monkeypatch):
    monkeypatch.setenv("WALLAPOP_PROXY", PROXY)
    assert load_config().wallapop_proxy == PROXY


def test_proxy_salvo_no_banco_vence_o_env(sf, cfg):
    with sf() as s:
        set_settings(s, {"wallapop_proxy": PROXY})
    assert cfg_do_cliente(sf, replace(cfg, wallapop_proxy="http://outro:1")).wallapop_proxy == PROXY


@pytest.mark.parametrize(
    "url, esperado",
    [
        (PROXY, PROXY),
        ("http://usuario:segredo@192.0.2.10:8888", "http://usuario:***@192.0.2.10:8888"),
        ("", ""),
    ],
)
def test_proxy_sem_senha_esconde_so_a_senha(url, esperado):
    assert proxy_sem_senha(url) == esperado


def test_sistema_mostra_saida_direta_sem_proxy(web):
    client, _app = web
    assert "Saída para o Wallapop" in client.get("/system").text
    assert "direta" in client.get("/system").text


def test_sistema_mostra_o_proxy_sem_a_senha(web):
    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"wallapop_proxy": "http://usuario:Xq7senha@192.0.2.10:8888"})
    pagina = client.get("/system").text
    assert "http://usuario:***@192.0.2.10:8888" in pagina
    assert "Xq7senha" not in pagina
