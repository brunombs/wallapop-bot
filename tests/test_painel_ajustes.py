"""Language selector, search row wording, listing order, review flag and backup schedule."""

import re
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api.main import create_app
from app.api.rotas_anuncios import _url_da_lista
from app.config import load_config
from app.config_dinamica import config_efetiva
from app.db import MADRID, today_madrid, utcnow
from app.models import Analysis
from app.settings_store import get_setting, set_settings
from app.worker import backup_devido
from tests.conftest import SENHA, USUARIO, entrar, token_csrf
from tests.factories import make_listing, make_search, make_worker

# ---------------------------------------------------------------- language


def test_topo_mostra_tres_bandeiras_com_nome_e_marca_a_ativa(web):
    client, _app = web
    html = client.get("/searches").text
    for nome in ("Español", "Português (Brasil)", "English"):
        assert f'aria-label="{nome}"' in html
    ativos = re.findall(r'class="bandeira ativo"[^>]*aria-label="([^"]+)"', html)
    assert ativos == ["Português (Brasil)"]


def test_bandeira_grava_o_idioma_e_volta_para_a_mesma_pagina(web):
    client, app = web
    resp = client.post(
        "/system/idioma",
        data={"idioma": "en", "volta": "/listings?q=iphone&msg=velho&erro=1"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/listings?q=iphone"
    with app.state.sf() as s:
        assert get_setting(s, "idioma") == "en"


@pytest.mark.parametrize("volta", ["//evil.example", "https://evil.example", "x", "/a\\b", "/a\nb"])
def test_bandeira_nao_redireciona_para_fora(web, volta):
    client, _app = web
    resp = client.post(
        "/system/idioma", data={"idioma": "es", "volta": volta}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/system?msg=")


def test_bandeira_com_idioma_desconhecido_e_recusada(web):
    client, app = web
    resp = client.post("/system/idioma", data={"idioma": "fr", "volta": "/searches"})
    assert "erro=1" in str(resp.url)
    with app.state.sf() as s:
        assert get_setting(s, "idioma") == ""


# ------------------------------------------------------------- search row


def test_linha_da_busca_com_texto_novo_e_sem_ver_mais(web):
    client, app = web
    with app.state.sf() as s:
        make_search(s, name="iphone", teto_eur=300)
        s.commit()
    html = client.get("/searches").text
    assert "ver anúncios" in html and "anúncios →" not in html
    assert "paga até 300 €" in html
    assert "ainda não verificada" in html
    assert "ver mais" not in html and "b-abrir" not in html
    assert 'class="b-seta"' in html


def test_linha_diz_quando_verificou(web):
    client, app = web
    with app.state.sf() as s:
        make_search(s, last_incremental_at=utcnow())
        s.commit()
    assert "verificada agora" in client.get("/searches").text


# ---------------------------------------------------------- listing order


def _anuncio(s, busca, id, preco, nota, desconto, horas):
    anuncio = make_listing(
        s, busca, id=id, title=id, price=preco, first_seen_at=utcnow() - horas * _HORA
    )
    s.add(
        Analysis(
            listing_id=anuncio.id,
            trigger="new",
            status="done",
            score=nota,
            discount_pct=desconto,
        )
    )


_HORA = timedelta(hours=1)


def _ordem_da_pagina(client, consulta=""):
    html = client.get(f"/listings?dias=0{consulta}").text
    return re.findall(r'class="a-titulo" href="/listings/([^"]+)"', html)


def test_anuncios_ordenam_por_preco_nota_e_desconto(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        _anuncio(s, b, "a", preco=300, nota=60, desconto=0.10, horas=1)
        _anuncio(s, b, "b", preco=100, nota=90, desconto=0.05, horas=2)
        _anuncio(s, b, "c", preco=200, nota=75, desconto=0.40, horas=3)
        s.commit()
    assert _ordem_da_pagina(client) == ["a", "b", "c"]
    assert _ordem_da_pagina(client, "&ordem=recentes") == ["a", "b", "c"]
    assert _ordem_da_pagina(client, "&ordem=preco") == ["b", "c", "a"]
    assert _ordem_da_pagina(client, "&ordem=nota") == ["b", "c", "a"]
    assert _ordem_da_pagina(client, "&ordem=desconto") == ["c", "a", "b"]
    assert _ordem_da_pagina(client, "&ordem=qualquer") == ["a", "b", "c"]


def test_anuncios_sem_nota_ficam_no_fim_da_ordem_por_nota(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        make_listing(s, b, id="sem", title="sem", first_seen_at=utcnow())
        _anuncio(s, b, "com", preco=100, nota=10, desconto=0.0, horas=5)
        s.commit()
    assert _ordem_da_pagina(client, "&ordem=nota") == ["com", "sem"]


def test_ordem_vai_na_url_e_acompanha_a_paginacao():
    filtros = {"search_id": 0, "status": "", "min_score": 0, "q": "", "dias": 7, "ordem": "preco"}
    assert "ordem=preco" in _url_da_lista(filtros, pagina=1)
    assert "ordem" not in _url_da_lista({**filtros, "ordem": "recentes"}, pagina=1)


def test_seletor_de_ordem_marca_a_escolhida(web):
    client, _app = web
    html = client.get("/listings?ordem=nota").text
    assert re.search(r'<option value="nota"\s+selected>', html)


# ------------------------------------------------------------ review flag


@pytest.fixture
def web_sem_revisao(cfg):
    app = create_app(cfg=replace(cfg, revisao=False), start_threads=False)
    with app.state.sf() as s:
        auth.criar_dono(s, USUARIO, SENHA)
    with TestClient(app) as client:
        assert entrar(client).status_code == 303
        client.headers["X-CSRF-Token"] = token_csrf(client, "/system")
        app.state.menu_cache = None
        yield client, app


def test_revisao_desligada_devolve_404_nas_telas_e_nas_acoes(web_sem_revisao):
    client, _app = web_sem_revisao
    for caminho in ("/enviados", "/calados", "/revisao", "/revisao/export.json"):
        assert client.get(caminho).status_code == 404
    assert client.post("/enviados/1/comentario", data={"comentario": "x"}).status_code == 404
    assert client.post("/calados/1", data={}).status_code == 404


def test_revisao_desligada_some_do_menu_e_nao_conta(web_sem_revisao, monkeypatch):
    client, app = web_sem_revisao
    import app.api.menu as menu

    def _nao_deve_rodar(*_a, **_k):
        raise AssertionError("contou a revisao com a flag desligada")

    monkeypatch.setattr(menu, "_sem_revisao", _nao_deve_rodar)
    html = client.get("/searches").text
    nav = re.search(r'<nav class="tabs".*?</nav>', html, re.S).group(0)
    assert "/enviados" not in nav and "Revisar" not in nav
    assert 'href="/system"' in nav


def test_revisao_ligada_aparece_no_menu(web):
    client, _app = web
    assert 'href="/enviados"' in client.get("/searches").text


@pytest.mark.parametrize(
    "valor,esperado", [("on", True), ("1", True), ("TRUE", True), ("", False), ("off", False)]
)
def test_flag_revisao_do_ambiente(monkeypatch, valor, esperado):
    monkeypatch.setenv("REVISAO", valor)
    assert load_config().revisao is esperado


def test_revisao_vem_desligada_por_padrao(monkeypatch):
    monkeypatch.delenv("REVISAO", raising=False)
    assert load_config().revisao is False


# ---------------------------------------------------------- backup schedule


def _em(dia, hora, minuto=0):
    return datetime(2026, 12, dia, hora, minuto, tzinfo=MADRID)


def test_backup_diario_roda_depois_das_4h_no_dia_seguinte():
    ontem = _em(8, 4, 7)
    assert not backup_devido(_em(8, 20), ontem, 24)
    assert not backup_devido(_em(9, 3, 59), ontem, 24)
    assert backup_devido(_em(9, 4, 0), ontem, 24)


def test_primeiro_backup_espera_as_4h_so_de_um_dia_para_cima():
    assert not backup_devido(_em(9, 3), None, 24)
    assert backup_devido(_em(9, 4), None, 24)
    assert backup_devido(_em(9, 3), None, 6)


@pytest.mark.parametrize("horas,dias", [(168, 7), (336, 14), (720, 30)])
def test_backup_semanal_quinzenal_e_mensal_contam_dias(horas, dias):
    ultimo = _em(1, 4)
    antes = datetime(2026, 12, 1 + dias - 1, 23, 0, tzinfo=MADRID)
    quando = datetime(2026, 12, 1 + dias, 4, 0, tzinfo=MADRID)
    assert not backup_devido(antes, ultimo, horas)
    assert backup_devido(quando, ultimo, horas)


def test_backup_por_horas_conta_o_tempo_e_nao_espera_a_madrugada():
    ultimo = _em(9, 4, 0)
    assert not backup_devido(_em(9, 9, 59), ultimo, 6)
    assert backup_devido(_em(9, 10, 0), ultimo, 6)
    assert backup_devido(_em(9, 22, 0), ultimo, 1)


def _relogio(monkeypatch, quando: list):
    monkeypatch.setattr("app.worker.now_madrid", lambda: quando[0])
    monkeypatch.setattr("app.worker.today_madrid", lambda: quando[0].strftime("%Y-%m-%d"))


def _copias(cfg):
    return sorted(p.name for p in Path(cfg.backup_dir).glob("wallapop-*.db"))


def test_worker_faz_backup_a_cada_intervalo_em_horas(sf, cfg, monkeypatch):
    quando = [_em(9, 10, 0)]
    _relogio(monkeypatch, quando)
    worker, _t = make_worker(sf, cfg, backup_intervalo_horas=2, backup_keep=2)
    worker.loop_once()
    worker.loop_once()
    assert _copias(cfg) == ["wallapop-2026-12-09T1000.db"]
    quando[0] = _em(9, 11, 59)
    worker.loop_once()
    assert len(_copias(cfg)) == 1
    quando[0] = _em(9, 12, 0)
    worker.loop_once()
    quando[0] = _em(9, 14, 0)
    worker.loop_once()
    # Only the two newest are kept.
    assert _copias(cfg) == ["wallapop-2026-12-09T1200.db", "wallapop-2026-12-09T1400.db"]


def test_worker_semanal_espera_sete_dias(sf, cfg, monkeypatch):
    quando = [_em(9, 10, 0)]
    _relogio(monkeypatch, quando)
    worker, _t = make_worker(sf, cfg, backup_intervalo_horas=168)
    worker.loop_once()
    assert _copias(cfg) == ["wallapop-2026-12-09.db"]
    quando[0] = _em(15, 23, 0)
    worker.loop_once()
    assert len(_copias(cfg)) == 1
    quando[0] = _em(16, 4, 0)
    worker.loop_once()
    assert _copias(cfg) == ["wallapop-2026-12-09.db", "wallapop-2026-12-16.db"]


def test_worker_le_a_agenda_gravada_pelo_painel(sf, cfg, monkeypatch):
    from app.settings_store import set_settings

    with sf() as s:
        set_settings(s, {"backup_intervalo_horas": "1", "backup_keep": "5"})
    quando = [_em(9, 10, 0)]
    _relogio(monkeypatch, quando)
    worker, _t = make_worker(sf, cfg)
    worker.loop_once()
    quando[0] = _em(9, 11, 0)
    worker.loop_once()
    assert len(_copias(cfg)) == 2


def test_worker_aceita_o_marcador_antigo_de_um_dia(sf, cfg, monkeypatch):
    from app.settings_store import set_settings

    with sf() as s:
        set_settings(s, {"last_backup_date": "2026-12-09"})
    quando = [_em(9, 10, 0)]
    _relogio(monkeypatch, quando)
    worker, _t = make_worker(sf, cfg)
    worker.loop_once()
    assert _copias(cfg) == []
    quando[0] = _em(10, 4, 0)
    worker.loop_once()
    assert len(_copias(cfg)) == 1


# ------------------------------------------------------ backup panel form


def _agenda(client, **dados):
    return client.post("/system/backup/agenda", data=dados, follow_redirects=False)


def test_painel_grava_frequencia_e_copias(web):
    client, app = web
    resp = _agenda(client, frequencia="semanal", horas="", copias="5")
    assert resp.status_code == 303 and "erro=1" not in resp.headers["location"]
    with app.state.sf() as s:
        efetiva = config_efetiva(s, app.state.cfg)
    assert efetiva.backup_intervalo_horas == 168 and efetiva.backup_keep == 5
    html = client.get("/system/secao/banco?fragmento=1").text
    assert re.search(r'<option value="semanal"\s+selected>', html)
    assert 'value="5"' in html


def test_painel_aceita_numero_de_horas(web):
    client, app = web
    _agenda(client, frequencia="horas", horas="6", copias="3")
    with app.state.sf() as s:
        assert config_efetiva(s, app.state.cfg).backup_intervalo_horas == 6
    html = client.get("/system/secao/banco?fragmento=1").text
    assert re.search(r'<option value="horas"\s+selected>', html)


@pytest.mark.parametrize(
    "dados",
    [
        {"frequencia": "horas", "horas": "0", "copias": "3"},
        {"frequencia": "horas", "horas": "abc", "copias": "3"},
        {"frequencia": "horas", "horas": "", "copias": "3"},
        {"frequencia": "diario", "horas": "", "copias": "0"},
        {"frequencia": "diario", "horas": "", "copias": "x"},
        {"frequencia": "anual", "horas": "", "copias": "3"},
    ],
)
def test_painel_recusa_agenda_invalida_sem_gravar(web, dados):
    client, app = web
    resp = _agenda(client, **dados)
    assert "erro=1" in resp.headers["location"]
    with app.state.sf() as s:
        assert get_setting(s, "backup_intervalo_horas") == ""
        assert get_setting(s, "backup_keep") == ""


def test_backup_manual_respeita_as_copias_do_painel(web):
    client, app = web
    _agenda(client, frequencia="diario", horas="", copias="1")
    backup_dir = Path(app.state.cfg.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / "wallapop-2026-01-01.db").write_text("velho")
    client.post("/system/backup", follow_redirects=False)
    assert len(list(backup_dir.glob("wallapop-*.db"))) == 1


# ----------------------------------------------- stored silence reasons


def test_motivos_gravados_no_banco_seguem_com_o_texto_original(web):
    from app import silencios
    from app.models import Silencio

    client, app = web
    assert silencios.MOTIVO_SENSOR == "busca sensor"
    assert silencios.MOTIVO_ANTES_DA_BASELINE == "acervo anterior a baseline"
    with app.state.sf() as s:
        b = make_search(s, name="b-silencio", teto_eur=500)
        for motivo in ("busca sensor", "acervo anterior a baseline"):
            a = make_listing(s, b, title=motivo, price=100.0)
            s.add(Silencio(listing_id=a.id, search_id=b.id, motivo=motivo, price_at=100.0))
        s.commit()
    html = client.get("/calados?marca=todos&dias=0").text
    assert "busca que só coleta preços" in html
    assert "já estava à venda na primeira leitura" in html


@pytest.mark.parametrize("volta", ["/\t/evil.com", "/\x00x", "/a\x0bb", "/a\x7fb", " /x", "\t/x"])
def test_volta_recusa_caracteres_de_controle(web, volta):
    client, _app = web
    resp = client.post(
        "/system/idioma", data={"idioma": "es", "volta": volta}, follow_redirects=False
    )
    assert resp.headers["location"].startswith("/system?msg=")


@pytest.mark.parametrize("volta", ["/%09/evil.com", "/listings?q=a+b", "/searches"])
def test_volta_aceita_caminhos_normais(web, volta):
    client, _app = web
    resp = client.post(
        "/system/idioma", data={"idioma": "es", "volta": volta}, follow_redirects=False
    )
    assert resp.headers["location"].startswith(volta.split("?")[0])


def test_backup_manual_nao_e_podado_com_agenda_por_horas(web):
    client, app = web
    backup_dir = Path(app.state.cfg.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    hoje = today_madrid()
    for hora in ("0000", "0600", "1200"):
        (backup_dir / f"wallapop-{hoje}T{hora}.db").write_text("x")
    with app.state.sf() as s:
        set_settings(s, {"backup_keep": "3", "backup_intervalo_horas": "6"})
    client.post("/system/backup", follow_redirects=False)
    nomes = sorted(p.name for p in backup_dir.glob("wallapop-*.db"))
    assert len(nomes) == 3
    assert f"wallapop-{hoje}T0000.db" not in nomes


def test_valores_do_ambiente_fora_do_limite_sao_corrigidos(monkeypatch):
    from app.config import load_config

    monkeypatch.setenv("BACKUP_INTERVALO_HORAS", "0")
    monkeypatch.setenv("BACKUP_KEEP", "0")
    cfg = load_config()
    assert (cfg.backup_intervalo_horas, cfg.backup_keep) == (1, 1)
    monkeypatch.setenv("BACKUP_INTERVALO_HORAS", "999999")
    monkeypatch.setenv("BACKUP_KEEP", "-4")
    cfg = load_config()
    assert (cfg.backup_intervalo_horas, cfg.backup_keep) == (8760, 1)


def test_valores_gravados_a_mao_no_banco_tambem_tem_piso(sf, cfg):
    from app.config_dinamica import config_efetiva

    with sf() as s:
        set_settings(s, {"backup_intervalo_horas": "0", "backup_keep": "0"})
        efetiva = config_efetiva(s, cfg)
    assert (efetiva.backup_intervalo_horas, efetiva.backup_keep) == (1, 1)


def test_backup_devido_e_poda_se_defendem_de_valores_menores_que_um(tmp_path):
    from app.worker import backup_devido, run_backup

    agora = datetime(2026, 12, 1, 12, 0, tzinfo=MADRID)
    assert not backup_devido(agora, agora, 0)
    assert not backup_devido(agora, agora - timedelta(minutes=30), -3)
    db = tmp_path / "a.db"
    sqlite3.connect(db).execute("create table t (x)").connection.commit()
    for dia in ("01", "02"):
        (tmp_path / f"wallapop-2026-01-{dia}.db").write_text("x")
    run_backup(str(db), str(tmp_path), keep=0)
    assert len(list(tmp_path.glob("wallapop-*.db"))) == 1
