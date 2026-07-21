def test_health(web):
    client, _app = web
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["worker_alive"] is False
    assert data["seconds_since_last_loop"] is None


def test_raiz_redireciona_para_buscas(web):
    client, _app = web
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 303, 307)
    assert resp.headers["location"] == "/searches"


def test_import_do_modulo_nao_cria_banco(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import importlib

    import app.api.main as main_module
    importlib.reload(main_module)
    assert not (tmp_path / "data").exists()
