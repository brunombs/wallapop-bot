from datetime import datetime, timedelta
import logging
import os
from pathlib import Path

import pytest
from sqlalchemy import text

from app import limites as limites_mod
from app.db import MADRID, now_madrid, utcnow
from app.migrate import create_pre_migration_backup
from app.models import Analysis, Notification, Search, Seller
from app.settings_store import get_setting, set_setting
from app.wallapop.client import WallapopBlocked
from app.worker import Worker, full_sweep_due, incremental_due, run_backup
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, detail, item


def _search(**kw):
    defaults = dict(name="s", url="u", api_params="{}", chat_id="-1",
                    baseline_done=True, interval_minutes=5)
    defaults.update(kw)
    return Search(**defaults)


def test_incremental_due():
    now = utcnow()
    assert incremental_due(_search(last_incremental_at=None), now) is True
    recent = _search(last_incremental_at=now - timedelta(minutes=2))
    assert incremental_due(recent, now) is False
    old = _search(last_incremental_at=now - timedelta(minutes=6))
    assert incremental_due(old, now) is True
    assert incremental_due(_search(baseline_done=False), now) is False


def test_full_sweep_due():
    madrid_8h = datetime(2026, 7, 20, 8, 0, tzinfo=MADRID)
    madrid_6h = datetime(2026, 7, 20, 6, 0, tzinfo=MADRID)
    never = _search(full_sweep_done_at=None)
    assert full_sweep_due(never, madrid_8h, 7) is True
    assert full_sweep_due(never, madrid_6h, 7) is False
    done_today = _search(full_sweep_done_at=datetime(2026, 7, 20, 5, 30))
    assert full_sweep_due(done_today, madrid_8h, 7) is False
    done_yesterday = _search(full_sweep_done_at=datetime(2026, 7, 19, 5, 30))
    assert full_sweep_due(done_yesterday, madrid_8h, 7) is True


def test_completa_que_atravessou_a_meia_noite_nao_dispara_de_novo(sf, cfg):
    """A agenda olha o FIM da varredura; a cobertura do gone, o inicio.

    Uma completa retomada comeca ontem e termina hoje. Carimbar a agenda com o
    inicio faria `full_sweep_due` dizer "ontem, esta vencida" e uma segunda
    volta completa sairia no mesmo dia, no pior momento possivel.
    """
    madrid_8h = datetime(2026, 7, 20, 8, 0, tzinfo=MADRID)
    atravessou = _search(last_full_sweep_at=datetime(2026, 7, 19, 23, 40),
                         full_sweep_done_at=datetime(2026, 7, 20, 0, 20))
    assert full_sweep_due(atravessou, madrid_8h, 7) is False


def test_run_backup_cria_e_poda(cfg, sf):
    for i in range(9):
        Path(cfg.backup_dir).mkdir(parents=True, exist_ok=True)
        (Path(cfg.backup_dir) / f"wallapop-2026-01-0{i}.db").write_text("x")
    dest = run_backup(cfg.db_path, cfg.backup_dir, keep=7)
    assert dest.exists()
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"))
    assert len(backups) == 7


def test_backup_pre_migracao_nao_entra_na_retencao_diaria(cfg, sf):
    backup_dir = Path(cfg.backup_dir)
    pre_migracao = create_pre_migration_backup(cfg.db_path, cfg.backup_dir)
    diarios_antigos = [
        backup_dir / "wallapop-2026-01-01.db",
        backup_dir / "wallapop-2026-01-02.db",
    ]
    for diario in diarios_antigos:
        diario.write_text("backup diario")

    atual = run_backup(cfg.db_path, cfg.backup_dir, keep=2)

    assert pre_migracao.exists()
    assert set(backup_dir.glob("wallapop-*.db")) == {
        diarios_antigos[-1], atual,
    }


def test_run_backup_preserva_anterior_e_retencao_se_copia_falha(
        cfg, sf, monkeypatch):
    import app.worker as worker_mod

    backup_dir = Path(cfg.backup_dir)
    backup_dir.mkdir(parents=True)
    anterior = backup_dir / f"wallapop-{worker_mod.today_madrid()}.db"
    antigo = backup_dir / "wallapop-2026-01-01.db"
    anterior.write_text("backup anterior")
    antigo.write_text("backup antigo")

    class _ConexaoQueFalha:
        def execute(self, _sql, params):
            Path(params[0]).write_text("copia incompleta")
            raise OSError("disco cheio")

        def close(self):
            pass

    monkeypatch.setattr(
        worker_mod.sqlite3, "connect", lambda _path: _ConexaoQueFalha())

    with pytest.raises(OSError, match="disco cheio"):
        run_backup(cfg.db_path, cfg.backup_dir, keep=1)

    assert anterior.read_text() == "backup anterior"
    assert antigo.read_text() == "backup antigo"
    assert not list(backup_dir.glob(".*.tmp"))


def test_run_backup_verifica_temporario_antes_de_trocar_e_podar(
        cfg, sf, monkeypatch):
    import app.worker as worker_mod

    backup_dir = Path(cfg.backup_dir)
    backup_dir.mkdir(parents=True)
    antigo = backup_dir / "wallapop-2026-01-01.db"
    antigo.write_text("backup antigo")
    destino = backup_dir / f"wallapop-{worker_mod.today_madrid()}.db"
    eventos = []

    class _ResultadoQuickCheck:
        def fetchone(self):
            return ("ok",)

    class _Conexao:
        def __init__(self, path):
            self.path = Path(path)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, sql, params=None):
            if sql == "PRAGMA quick_check":
                eventos.append(("quick_check", self.path))
                return _ResultadoQuickCheck()
            caminho = Path(params[0])
            eventos.append(("vacuum", caminho))
            caminho.write_text("backup novo")

        def close(self):
            pass

    monkeypatch.setattr(
        worker_mod.sqlite3, "connect", lambda path: _Conexao(path))
    replace_real = os.replace

    def _replace_depois_da_verificacao(origem, alvo):
        eventos.append(("replace", Path(origem), Path(alvo), antigo.exists()))
        replace_real(origem, alvo)

    monkeypatch.setattr(worker_mod.os, "replace", _replace_depois_da_verificacao)

    criado = run_backup(cfg.db_path, cfg.backup_dir, keep=1)

    caminho_temporario = eventos[0][1]
    assert eventos == [
        ("vacuum", caminho_temporario),
        ("quick_check", caminho_temporario),
        ("replace", caminho_temporario, destino, True),
    ]
    assert caminho_temporario.parent == destino.parent
    assert caminho_temporario != destino
    assert criado == destino
    assert destino.read_text() == "backup novo"
    assert not antigo.exists()


def _worker(sf, cfg, client=None, pool=None, gate_de=None, **cfg_over):
    from dataclasses import replace
    fake_time = [1000.0]
    worker = Worker(sf, replace(cfg, full_sweep_hour=0, **cfg_over),
                    client=client or FakeWallapopClient(pages=[[]]),
                    pool=pool or FakePool([]),
                    clock=lambda: fake_time[0],
                    gate=gate_de(fake_time) if gate_de else None)
    return worker, fake_time


def test_loop_roda_baseline_e_incremental(sf, cfg):
    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        search = s.query(Search).one()
        assert search.baseline_done is True
    assert worker.last_loop_at is not None


def test_fila_de_ia_roda_antes_da_coleta(sf, cfg, monkeypatch):
    """Uma varredura lenta nao pode segurar o backlog que ja estava pronto."""
    import app.worker as worker_mod

    eventos = []

    class _ClienteComEventos(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            eventos.append("coleta")
            return super().search_page(params, next_page)

    monkeypatch.setattr(
        worker_mod, "process_pending",
        lambda *_args, **_kwargs: eventos.append("ia") or 0)
    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    worker, _t = _worker(
        sf, cfg, client=_ClienteComEventos(pages=[[item("a")]]))

    worker.loop_once()

    assert eventos[:2] == ["ia", "coleta"]


# --------------------- override corrompido nao aborta o ciclo (T1.21) -----
#
# Fix report da revisao (Critical 1): antes do fix, uma linha corrompida em
# `profile_overrides` (`ref_price_floor_eur='garbage'`) atravessava
# `overrides.aplicar` sem checagem de tipo, virava um campo do dataclass do
# perfil VIVO, e so explodia dentro do laco de varredura
# (`app.sweeps.vale_o_detalhe`, `price >= floor`). Uma excecao ali nao e
# capturada por busca, e sim so no topo de `Worker.run`, entao o CICLO
# INTEIRO abortava a cada 5s ate a linha ser corrigida na mao no banco.

def test_ciclo_roda_normal_com_override_corrompido_no_banco(sf, cfg):
    """`ref_price_floor_eur='garbage'` so morde em `app.sweeps.vale_o_detalhe`
    (`listing.price >= perfil.ref_price_floor_eur`), que so roda para
    anuncio NOVO numa varredura INCREMENTAL (a baseline e silenciosa e nao
    enfileira analise nenhuma). Por isso a busca aqui ja nasce com baseline
    feito, para o ciclo cair direto no incremental e exercitar o ponto exato
    que o probe da revisao descreveu.
    """
    with sf() as s:
        make_search(s, baseline_done=True, profile_key="generico")
        s.execute(text(
            "INSERT INTO profile_overrides (profile_key, ref_price_floor_eur, "
            "updated_at) VALUES ('generico', 'garbage', '2026-01-01 00:00:00')"))
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)

    worker.loop_once()  # nao pode levantar (era TypeError: '>=' nao definido
                        # entre float e str, propagando ate abortar o ciclo)

    with sf() as s:
        search = s.query(Search).one()
        # o resto do ciclo rodou normal: a varredura incremental chegou ao
        # fim e carimbou o horario
        assert search.last_incremental_at is not None
    assert worker.last_loop_at is not None


@pytest.mark.parametrize("api_params_invalido", ["{", "[]"])
def test_api_params_invalido_isola_so_a_busca_defeituosa(
        sf, cfg, api_params_invalido):
    """JSON quebrado ou JSON que nao e objeto nao pode abortar outra busca."""
    with sf() as s:
        make_search(
            s, name="defeituosa", api_params=api_params_invalido,
            interval_minutes=0, full_sweep_done_at=utcnow(),
        )
        valida = make_search(
            s, name="valida", api_params='{"keywords": "valida"}',
            interval_minutes=0, full_sweep_done_at=utcnow(),
        )
        s.commit()
        valida_id = valida.id

    client = FakeWallapopClient(pages=[[]])
    worker, _t = _worker(sf, cfg, client=client)

    worker.loop_once()

    assert [call["params"]["keywords"] for call in client.search_calls] == [
        "valida"]
    with sf() as s:
        assert s.get(Search, valida_id).last_incremental_at is not None


def test_bloqueio_pausa_a_busca_e_alerta_com_todas_paradas(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _fake_time = _worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    with sf() as s:
        busca = s.query(Search).one()
        assert busca.block_level == 1
        assert busca.blocked_until > utcnow()
        # alerta de bloqueio no grupo de erros: a unica busca ativa esta parada
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    worker.loop_once()  # busca em cooldown: nem tenta, entao nao corta de novo
    with sf() as s:
        assert s.query(Search).one().block_level == 1
    # o prazo vence e o wallapop volta: mensagem de normalizacao
    with sf() as s:
        s.query(Search).one().blocked_until = utcnow() - timedelta(seconds=1)
        s.commit()
    client.raise_blocked = False
    client.pages = [[]]
    worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 2
        assert "normalizadas" in ops[1].text
        busca = s.query(Search).one()
        assert (busca.block_level, busca.blocked_until) == (0, None)


class _BloqueiaUma(FakeWallapopClient):
    """Bloqueia so a busca cujas palavras-chave sao o alvo."""

    def __init__(self, alvo, **kw):
        super().__init__(**kw)
        self.alvo = alvo

    def search_page(self, params, next_page=None):
        if params.get("keywords") == self.alvo:
            raise WallapopBlocked("HTTP 429")
        return super().search_page(params, next_page)


def test_ciclo_acorda_a_espera_por_comparaveis(sf, cfg):
    """O repontuador so existe se o ciclo o chamar (T1.22, achado F7).

    Ate aqui `rescore` nao tinha chamador nenhum e `score_analysis` so rodava
    na extracao e na queda de preco: a analise que nasceu sem comparaveis ficava
    sem nota para sempre, mesmo depois de a variante encher de anuncios.
    """
    from tests.factories import make_comparaveis
    from tests.test_analyze import PAYLOAD_IPHONE

    with sf() as s:
        # Varreduras em dia: a completa do fake (vazia) marcaria o alvo `gone`,
        # e anuncio que sumiu nao avisa.
        search = make_search(s, profile_key="iphone", min_score=70,
                             last_incremental_at=utcnow(),
                             full_sweep_done_at=utcnow())
        alvo = make_listing(s, search, price=320.0)
        alvo_id = alvo.id
        s.add(Analysis(listing_id=alvo_id, trigger="new", status="done",
                       profile_key="iphone", is_product=True, score=None,
                       ref_kind="none", extracted=PAYLOAD_IPHONE,
                       variant_key="iphone_13_pro_128", confidence=1.0))
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        s.commit()

    worker, _t = _worker(sf, cfg)
    worker.loop_once()

    with sf() as s:
        analise = s.query(Analysis).filter_by(listing_id=alvo_id).one()
        assert analise.ref_kind == "exact"
        assert analise.score == 84
        assert s.query(Notification).filter_by(listing_id=alvo_id).count() == 1


def test_feedback_humano_nao_altera_score_nem_decisao_do_worker(sf, cfg):
    """O feedback e diagnostico: o worker deve ignorar ate um veredito ruim."""
    from tests.factories import make_comparaveis
    from tests.test_analyze import PAYLOAD_IPHONE

    with sf() as s:
        search = make_search(
            s, profile_key="iphone", min_score=70,
            last_incremental_at=utcnow(), full_sweep_done_at=utcnow(),
        )
        ids = []
        for veredito in (None, "ruim"):
            listing = make_listing(s, search, price=320.0)
            ids.append(listing.id)
            s.add(Analysis(
                listing_id=listing.id, trigger="new", status="done",
                profile_key="iphone", is_product=True, score=None,
                ref_kind="none", extracted=PAYLOAD_IPHONE,
                variant_key="iphone_13_pro_128", confidence=1.0,
                human_verdict=veredito,
                human_note="nao compraria" if veredito else None,
                evaluated_at=utcnow() if veredito else None,
                evaluation_score=65 if veredito else None,
                evaluation_min_score=70 if veredito else None,
            ))
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        s.commit()

    worker, _t = _worker(sf, cfg)
    worker.loop_once()

    with sf() as s:
        analyses = s.query(Analysis).filter(Analysis.listing_id.in_(ids)).all()
        assert {analysis.score for analysis in analyses} == {84}
        assert s.query(Notification).filter(
            Notification.listing_id.in_(ids)).count() == 2
        avaliada = next(a for a in analyses if a.human_verdict == "ruim")
        assert avaliada.evaluation_score == 65
        assert avaliada.evaluation_min_score == 70


def _duas_buscas(s):
    azarada = make_search(s, name="azarada",
                          api_params='{"keywords": "azarada"}')
    outra = make_search(s, name="outra", api_params='{"keywords": "outra"}')
    return azarada.id, outra.id


def test_bloqueio_de_uma_busca_nao_para_as_demais(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        id_azarada, id_outra = _duas_buscas(s)
        s.commit()
    client = _BloqueiaUma("azarada", pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    with sf() as s:
        assert s.get(Search, id_azarada).block_level == 1
        assert s.get(Search, id_outra).block_level in (0, None)
        assert s.get(Search, id_outra).last_incremental_at is not None
        # O primeiro 403/429 acorda o dono, mesmo que as demais buscas sigam.
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_bloqueio_imediato_avisa_uma_vez_ate_o_freio_voltar_a_cem(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        id_azarada, _ = _duas_buscas(s)
        s.commit()
    client = _BloqueiaUma("azarada", pages=[[]])
    worker, _t = _worker(sf, cfg, client=client)

    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
        s.get(Search, id_azarada).blocked_until = utcnow() - timedelta(seconds=1)
        s.commit()

    # Outro 429 no mesmo episodio corta o freio, mas nao repete Telegram. Um
    # novo Worker prova que a deduplicacao nao depende so da memoria do processo.
    worker = _worker(sf, cfg, client=client)[0]
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
        set_setting(s, limites_mod.CHAVE_FATOR, "100")
        s.get(Search, id_azarada).blocked_until = utcnow() - timedelta(seconds=1)
        s.commit()

    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 2


def test_alerta_imediato_nao_repete_enquanto_todas_seguem_bloqueadas(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        _duas_buscas(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, fake_time = _worker(sf, cfg, client=client, block_alert_minutes=30)
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    # Simula reinicio do container durante o mesmo episodio. O fator do
    # autofreio fica salvo no banco e deve continuar sendo a deduplicacao.
    worker, fake_time = _worker(
        sf, cfg, client=client, block_alert_minutes=30)
    fake_time[0] += 30 * 60
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    fake_time[0] += 30 * 60
    worker.loop_once()
    with sf() as s:  # uma vez por episodio
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_bloqueio_corta_o_autofreio_uma_vez_por_ciclo(sf, cfg):
    from app import limites
    with sf() as s:
        _duas_buscas(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        # duas buscas bloqueadas no mesmo ciclo, um corte so: o sinal e o
        # Wallapop reclamando, e ele reclamou uma vez
        assert limites.fator_do_freio(s) == 70


def test_teto_de_paginas_esgotado_pula_as_varreduras(sf, cfg):
    from app import limites
    with sf() as s:
        make_search(s)
        limites.registrar_consumo(s, paginas=100000)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    assert client.search_calls == []


def test_aviso_de_cota_sem_canal_nao_grava_carimbo(sf, cfg, caplog):
    """Sem destino de ops, a faixa continua elegivel para a proxima tentativa."""
    with sf() as s:
        limites_mod.registrar_consumo(s, vendedores=960)
        s.commit()
    worker, _ = _worker(sf, cfg)

    with caplog.at_level(logging.WARNING, logger="app.worker"):
        worker._avisar_uso_das_coletas()

    assert "canal de operacoes nao configurado" in caplog.text
    with sf() as s:
        assert get_setting(s, "alerta_uso_vendedores_dia") == ""


def test_aviso_de_cota_sem_canal_loga_uma_vez_so(sf, cfg, caplog):
    """Sem canal, o aviso ia para o log a CADA ciclo de 5 s (49 linhas em 2 h
    na VPS, 22/11/2026), afogando o resto do log."""
    with sf() as s:
        limites_mod.registrar_consumo(s, vendedores=960)
        s.commit()
    worker, _ = _worker(sf, cfg)

    with caplog.at_level(logging.WARNING, logger="app.worker"):
        for _ in range(3):
            worker._avisar_uso_das_coletas()

    assert caplog.text.count("canal de operacoes nao configurado") == 1


def test_consumo_do_ciclo_e_contabilizado(sf, cfg):
    from app import limites
    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        assert limites.resta_paginas(s) < limites.teto(s, limites.CHAVE_PAGINAS_HORA)


def test_feed_mudo_avisa_uma_vez_por_episodio(sf, cfg, monkeypatch):
    agora = datetime(2099, 1, 1)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = _worker(sf, cfg, client=client)
    for _ in range(2):
        worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 0
    worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 1
        assert "emudeceu" in ops[0].text
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_busca_com_config_invalida_nao_desarma_o_detector_de_feed_mudo(
        sf, cfg, monkeypatch):
    """Uma busca com `api_params` quebrado (isolada pelo COL-004) nao pode, de
    quebra, silenciar o detector de feed mudo das buscas VALIDAS: ela nunca
    passa por `_registra_incremental`, entao ficaria presa em zero para
    sempre e `len(mudas) == len(vivas)` nunca se realizaria enquanto ela
    existisse.
    """
    agora = datetime(2099, 1, 1)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        make_search(s, interval_minutes=0, full_sweep_done_at=agora,
                    api_params="{")
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = _worker(sf, cfg, client=client)
    for _ in range(3):
        worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 1
        assert "emudeceu" in ops[0].text


def test_uma_busca_com_itens_desarma_o_detector_de_feed_mudo(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s, interval_minutes=0, api_params='{"keywords": "vazia"}')
        make_search(s, interval_minutes=0, api_params='{"keywords": "cheia"}')
        s.commit()

    class _SoUmaTrazItens(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            self.pages = [[item("visto")]] if params.get("keywords") == "cheia" \
                else [[]]
            return super().search_page(params, next_page)

    worker, _t = _worker(sf, cfg, client=_SoUmaTrazItens())
    for _ in range(5):
        worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 0


def test_incremental_due_ganha_ruido_por_busca_e_ciclo(sf, cfg):
    """O jitter tira as buscas do alinhamento sem mudar o intervalo medio."""
    from app import limites
    agora = datetime(2026, 8, 7, 12, 30)
    vencidas = 0
    for search_id in range(1, 60):
        busca = _search(id=search_id, interval_minutes=10,
                        last_incremental_at=agora - timedelta(minutes=10))
        ruido = limites.ruido_do_intervalo(search_id, agora)
        # a due-ness segue exatamente o ruido daquela busca naquele ciclo
        assert incremental_due(busca, agora) is (ruido <= 0)
        vencidas += int(incremental_due(busca, agora))
    assert 0 < vencidas < 59  # nem todas juntas, nem nenhuma


def test_backlog_alerta_uma_vez_por_dia(sf, cfg):
    from app.ai.providers import AllProvidersExhausted
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        search = make_search(s)
        search.full_sweep_done_at = utcnow()
        for i in range(3):
            listing = make_listing(s, search)
            s.add(Analysis(listing_id=listing.id, trigger="new"))
        s.commit()
    pool = FakePool([AllProvidersExhausted("fim"), AllProvidersExhausted("fim")])
    worker, _t = _worker(sf, cfg, pool=pool, ai_backlog_alert=3)
    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_backlog_de_ia_avisa_como_rotina(sf, cfg, monkeypatch):
    """Cota esgotada e o dia a dia do free tier, e a propria mensagem diz
    "nada se perde, processo quando renovar": e relatorio, nao alarme."""
    import app.worker as worker_mod
    avisos = []
    monkeypatch.setattr(worker_mod, "notify_ops",
                        lambda s, t, rotina=False: avisos.append(rotina))
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        search = make_search(s)
        search.full_sweep_done_at = utcnow()
        for i in range(3):
            listing = make_listing(s, search)
            s.add(Analysis(listing_id=listing.id, trigger="new"))
        s.commit()
    worker, _t = _worker(sf, cfg, ai_backlog_alert=3)

    worker._check_backlog()

    assert avisos == [True]


def test_backup_diario_uma_vez(sf, cfg):
    with sf() as s:
        s.commit()
    worker, _t = _worker(sf, cfg)
    worker.loop_once()
    worker.loop_once()
    from pathlib import Path
    assert len(list(Path(cfg.backup_dir).glob("wallapop-*.db"))) == 1


def test_pool_de_ia_reconstruido_so_quando_a_assinatura_muda(sf, cfg):
    from app.settings_store import set_settings
    construidos = []

    def _fabrica(cfg_efetiva, _sf):
        construidos.append(cfg_efetiva)
        return FakePool([])

    worker = Worker(sf, cfg, client=FakeWallapopClient(pages=[[]]),
                    pool=FakePool([]), pool_factory=_fabrica,
                    clock=lambda: 1000.0)
    inicial = worker.pool
    worker.loop_once()
    assert worker.pool is inicial and construidos == []  # banco vazio: nada muda
    with sf() as s:
        set_settings(s, {"gemini_api_key": "nova"})
    worker.loop_once()
    # a propriedade publica e o que rota e poller leem: precisa ver o pool novo
    assert worker.pool is not inicial
    assert worker.pool is worker._pool
    assert construidos[-1].gemini_api_key == "nova"
    novo = worker.pool
    worker.loop_once()
    assert worker.pool is novo  # assinatura estavel: nao reconstroi de novo


def test_config_efetiva_do_banco_vale_no_ciclo(sf, cfg):
    from app.settings_store import set_settings
    with sf() as s:
        set_settings(s, {"poda_payload_dias": "3"})
    worker, _t = _worker(sf, cfg, poda_payload_dias=7)
    worker.loop_once()
    assert worker.cfg_efetiva.poda_payload_dias == 3


def test_watchdog_stale():
    from datetime import timedelta
    from app.worker import watchdog_stale
    now = utcnow()
    assert watchdog_stale(None, now) is False
    assert watchdog_stale(now - timedelta(seconds=599), now) is False
    assert watchdog_stale(now - timedelta(seconds=600), now) is True


def test_watchdog_encerra_processo_quando_travado(sf, cfg):
    from datetime import timedelta
    from app.worker import Watchdog
    worker, _t = _worker(sf, cfg)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))
    dog.check()
    assert exits == []  # nunca rodou: nao mata
    worker.last_loop_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]
    worker.last_loop_at = utcnow()
    dog.check()
    assert exits == [1]  # saudavel: nao mata de novo


def test_watchdog_nao_mata_ao_voltar_de_sleep(sf, cfg, monkeypatch):
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])
    worker, _t = _worker(sf, cfg)
    worker.last_loop_at = relogio[0]
    exits = []
    dog = worker_mod.Watchdog(
        worker, exit_fn=lambda: exits.append(1), check_every_s=60.0)

    dog.check()
    relogio[0] += timedelta(seconds=601)  # processo inteiro ficou suspenso
    dog.check()

    assert exits == []
    relogio[0] += timedelta(seconds=60)
    dog.check()
    assert exits == [1]


def test_watchdog_gap_exatamente_no_limite_nao_recebe_perdao(
        sf, cfg, monkeypatch):
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])
    worker, _t = _worker(sf, cfg)
    worker.last_loop_at = relogio[0]
    exits = []
    dog = worker_mod.Watchdog(
        worker, exit_fn=lambda: exits.append(1), check_every_s=60.0)

    dog.check()
    relogio[0] += timedelta(seconds=180)
    worker.last_loop_at = relogio[0] - timedelta(seconds=600)
    dog.check()

    assert exits == [1]


def test_watchdog_ainda_mata_travamento_real_com_checks_regulares(
        sf, cfg, monkeypatch):
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])
    worker, _t = _worker(sf, cfg)
    worker.last_loop_at = relogio[0]
    exits = []
    dog = worker_mod.Watchdog(
        worker, exit_fn=lambda: exits.append(1), check_every_s=60.0)

    dog.check()
    for _ in range(10):
        relogio[0] += timedelta(seconds=60)
        dog.check()

    assert exits == [1]


def test_watchdog_cobre_travamento_antes_do_primeiro_loop(sf, cfg):
    from datetime import timedelta
    from app.worker import Watchdog
    worker, _t = _worker(sf, cfg)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))
    dog.check()
    assert exits == []  # recem-criado: dentro da carencia
    dog._started_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]  # nunca completou 1 loop e passou da carencia: mata


def test_erro_generico_do_wallapop_nao_derruba_o_loop(sf, cfg):
    from app.wallapop.client import WallapopError

    class _ErroClient(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            raise WallapopError("HTTP 500")

    with sf() as s:
        make_search(s)  # baseline_done=True e last_incremental_at=None: due
        s.commit()
    worker, _t = _worker(sf, cfg, client=_ErroClient())
    worker.loop_once()  # nao pode propagar
    assert worker.last_loop_at is not None


def test_heartbeat_durante_varreduras(sf, cfg):
    with sf() as s:
        make_search(s, baseline_done=False)
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = _worker(sf, cfg, client=client)
    calls = []
    original = worker._heartbeat

    def _spy():
        calls.append(1)
        original()

    worker._heartbeat = _spy
    worker.loop_once()
    # inicio + 1 por busca no minimo (2 buscas) + apos IA: >= 4 no shape atual,
    # >= 3 mantem o teste robusto a pequenos ajustes de onde o heartbeat bate.
    assert len(calls) >= 3


def test_watchdog_nao_mata_busca_que_progride_entre_detalhes(
        sf, cfg, monkeypatch):
    """Dois detalhes lentos somam mais de 600 s, mas cada um progride antes
    do limiar e precisa renovar o heartbeat para o watchdog nao matar o ciclo.
    """
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])

    with sf() as s:
        make_search(s, interval_minutes=0, full_sweep_done_at=relogio[0])
        s.commit()

    exits = []
    dog = None

    class _DetalhesLentos(FakeWallapopClient):
        def item_detail(self, item_id):
            for _ in range(5):
                relogio[0] += timedelta(seconds=60)
                dog.check()
            relogio[0] += timedelta(seconds=1)
            dog.check()
            return super().item_detail(item_id)

    client = _DetalhesLentos(
        pages=[[item("n1"), item("n2")]],
        details={"n1": detail("n1"), "n2": detail("n2")},
    )
    worker, _t = _worker(sf, cfg, client=client)
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1))

    worker.loop_once()

    assert client.detail_calls == ["n1", "n2"]
    assert exits == []


def test_watchdog_nao_mata_fila_ia_que_progride_entre_anuncios(
        sf, cfg, monkeypatch):
    """Dois anuncios lentos somam mais de 600 s, mas cada um progride antes
    do limiar e precisa renovar o heartbeat dentro de `process_pending`.
    """
    import app.ai.extract as extract_mod
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])

    with sf() as s:
        search = make_search(s)
        ids = []
        for _ in range(2):
            listing = make_listing(s, search, detail_fetched=True)
            s.add(Analysis(listing_id=listing.id, trigger="new",
                           price_at=listing.price, profile_key="iphone"))
            ids.append(listing.id)
        s.commit()

    pool = FakePool([[
        {"id": listing_id, "is_target": True, "confidence": 0.9,
         "model": "iphone 13 pro", "storage": 128}
        for listing_id in ids
    ]])
    worker, _t = _worker(sf, cfg, pool=pool)
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1))
    aplicar_real = extract_mod._apply_extraction

    def _aplicar_lento(*args, **kwargs):
        for _ in range(5):
            relogio[0] += timedelta(seconds=60)
            dog.check()
        relogio[0] += timedelta(seconds=1)
        dog.check()
        return aplicar_real(*args, **kwargs)

    monkeypatch.setattr(extract_mod, "_apply_extraction", _aplicar_lento)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    worker.loop_once()

    assert exits == []


def test_busca_que_nem_varreu_nao_ganha_o_nivel_zero_de_graca(sf, cfg):
    """Perdao so por varredura limpa, nunca por ciclo em que ela nao venceu."""
    with sf() as s:
        busca = make_search(s, interval_minutes=600,
                            last_incremental_at=utcnow(),
                            full_sweep_done_at=utcnow())
        busca.block_level = 2
        busca.blocked_until = utcnow() - timedelta(seconds=1)
        s.commit()
    worker, _t = _worker(sf, cfg, client=FakeWallapopClient(pages=[[]]))
    worker.loop_once()
    with sf() as s:
        assert s.query(Search).one().block_level == 2


def test_uso_de_detalhes_avisa_em_oitenta_e_cem_sem_repetir(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        limites_mod.registrar_consumo(s, detalhes=1600)
        s.commit()
    worker, _t = _worker(sf, cfg)

    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 1
        assert "Detalhes" in textos[0] and "80%" in textos[0]
        limites_mod.registrar_consumo(s, detalhes=400)
        s.commit()

    worker.loop_once()
    worker = _worker(sf, cfg)[0]
    worker.loop_once()  # o carimbo sobrevive ao restart
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 2
        assert "Detalhes" in textos[1] and "100%" in textos[1]


def test_uso_de_vendedores_avisa_em_oitenta_e_cem_sem_repetir(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        limites_mod.registrar_consumo(s, vendedores=960)
        s.commit()
    worker, _t = _worker(sf, cfg)

    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 1
        assert "Vendedores" in textos[0] and "80%" in textos[0]
        limites_mod.registrar_consumo(s, vendedores=240)
        s.commit()

    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 2
        assert "Vendedores" in textos[1] and "100%" in textos[1]


@pytest.mark.parametrize("tipo,quantidade", [
    ("detalhes", 2000),
    ("vendedores", 1200),
])
def test_uso_que_salta_direto_a_cem_avisa_oitenta_e_cem(
        sf, cfg, tipo, quantidade):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        limites_mod.registrar_consumo(s, **{tipo: quantidade})
        s.commit()

    _worker(sf, cfg)[0].loop_once()

    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 2
        assert "80%" in textos[0]
        assert "100%" in textos[1]


def test_balde_de_vendedor_nao_estoura_com_stats_da_conta_nova(sf, cfg):
    from tests.test_fila_vendedores import waiting_notification

    registrado = int((utcnow() - timedelta(days=3)).timestamp() * 1000)
    waiting_notification(sf, utcnow(), seller_id="v1")
    with sf() as s:
        limites_mod.registrar_consumo(s, vendedores=1199)
        s.commit()
    client = FakeWallapopClient(
        pages=[[item("novo", user_id="v1")]],
        details={"novo": detail("novo")},
        sellers={"v1": {"id": "v1", "registrado_em_ms": registrado,
                         "tipo": "normal", "raw": {}}})

    _worker(sf, cfg, client=client)[0].loop_once()

    assert client.seller_calls == ["v1"]
    assert client.seller_stats_calls == []
    with sf() as s:
        assert limites_mod.resta_vendedores(s) == 0
        assert s.get(Seller, "v1").vendas is None


def test_worker_libera_vendedor_antes_da_primeira_pagina(sf, cfg):
    from tests.test_fila_vendedores import waiting_notification

    nid = waiting_notification(sf, utcnow())
    observed = []

    class OrderedClient(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            with sf() as s:
                observed.append(s.get(Notification, nid).status)
            return super().search_page(params, next_page)

    client = OrderedClient(pages=[[]], sellers={"seller-1": {
        "registrado_em_ms": 1_500_000_000_000, "tipo": "normal", "raw": {}}})
    _worker(sf, cfg, client=client)[0].loop_once()
    assert observed and all(status == "pending" for status in observed)
    assert client.seller_calls == ["seller-1"]


def test_worker_bloqueio_vendedor_freia_avisa_e_para_api_no_ciclo(sf, cfg):
    from tests.test_fila_vendedores import waiting_notification

    nid = waiting_notification(sf, utcnow())
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_listing(s, s.query(Search).one(), seller_id="historic")
        s.commit()

    class BlockedSeller(FakeWallapopClient):
        def user_profile(self, user_id):
            self.seller_calls.append(user_id)
            raise WallapopBlocked("HTTP 429")

    client = BlockedSeller(pages=[[item("unused")]])
    _worker(sf, cfg, client=client)[0].loop_once()
    with sf() as s:
        assert s.get(Notification, nid).status == "waiting_seller"
        assert limites_mod.fator_do_freio(s) == 70
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    assert client.seller_calls == ["seller-1"]
    assert client.search_calls == client.detail_calls == []


def test_worker_backfill_um_por_120_segundos_com_debito(sf, cfg):
    now = utcnow()
    with sf() as s:
        search = make_search(s, active=False)
        for index in range(3):
            make_listing(s, search, seller_id=f"h{index}",
                         first_seen_at=now + timedelta(seconds=index))
        s.commit()
    client = FakeWallapopClient()
    worker, clock = _worker(sf, cfg, client=client)
    worker.loop_once()
    assert client.seller_calls == ["h2"]
    clock[0] += 119
    worker.loop_once()
    assert client.seller_calls == ["h2"]
    clock[0] += 1
    worker.loop_once()
    assert client.seller_calls == ["h2", "h1"]
    with sf() as s:
        assert limites_mod.resta_vendedores(s) == 1198


def test_worker_espera_dinamica_respeita_proxima_tentativa(sf, cfg, monkeypatch):
    from tests.test_fila_vendedores import waiting_notification

    now = utcnow()
    nid = waiting_notification(sf, now)
    with sf() as s:
        s.get(Notification, nid).seller_next_attempt_at = now + timedelta(seconds=2)
        s.commit()
    monkeypatch.setattr("app.fila_vendedores.utcnow", lambda: now)

    class OneWait:
        def __init__(self):
            self.delays = []

        def wait(self, delay):
            self.delays.append(delay)
            return True

    stop = OneWait()
    Worker(sf, cfg, FakeWallapopClient(), FakePool([]), stop_event=stop).run()
    assert stop.delays == [2.0]


def test_worker_nao_morre_se_leitura_da_agenda_falha(sf, cfg, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def locked(_sf):
        raise OperationalError("select agenda", {}, Exception("database is locked"))

    monkeypatch.setattr("app.worker.segundos_ate_proximo_vendedor", locked)

    class StopAfterWait:
        def wait(self, delay):
            assert delay == 5.0
            return True

    Worker(sf, cfg, FakeWallapopClient(), FakePool([]), stop_event=StopAfterWait()).run()


def _zera_o_gasto(sf):
    with sf() as s:
        for chave in (limites_mod.CHAVE_GASTO_PAGINAS_DIA,
                      limites_mod.CHAVE_GASTO_PAGINAS_HORA,
                      limites_mod.CHAVE_GASTO_DETALHES_DIA):
            set_setting(s, chave, "")
        s.commit()


def test_teto_esgotado_avisa_uma_vez_e_rearma_quando_a_janela_abre(sf, cfg):
    """Teto no fim para TUDO, inclusive as incrementais: o dono precisa saber.

    Sem o aviso, o bot fica em silencio com o heartbeat batendo, o watchdog
    satisfeito e o detector de feed mudo cego (ele so conta incremental que
    rodou): a tela inteira diz que esta tudo bem enquanto nenhum alerta sai.
    """
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        limites_mod.registrar_consumo(s, paginas=100000)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    worker.loop_once()
    assert client.search_calls == []
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 1  # uma vez por episodio, nao um por ciclo de 5 s
        assert "teto" in ops[0].text.lower()
    _zera_o_gasto(sf)
    worker.loop_once()          # janela abriu: volta a varrer e rearma o aviso
    assert client.search_calls != []
    with sf() as s:
        limites_mod.registrar_consumo(s, paginas=100000)
        s.commit()
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 2


def test_teto_esgotado_nao_retem_o_aviso_de_normalizacao(sf, cfg):
    """O return precoce nao pode engolir o "voltou a responder" pendente."""
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _t = _worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    with sf() as s:
        s.query(Search).one().blocked_until = utcnow() - timedelta(seconds=1)
        limites_mod.registrar_consumo(s, paginas=100000)
        s.commit()
    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
    assert any("normalizadas" in t for t in textos)


def test_completa_cede_a_vez_quando_o_teto_esta_no_fim(sf, cfg, monkeypatch):
    """As incrementais sao o alerta; a completa e manutencao e espera.

    Sem a reserva, uma completa truncada (que agora retenta a cada ciclo)
    drenaria o teto horario nos primeiros minutos e as incrementais ficariam
    sem nada pelo resto da hora.
    """
    agora = datetime(2026, 12, 9, 8, 0, 30)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        _duas_buscas(s)
        sobra = limites_mod.reserva_para_incrementais([5, 5], agora) + 2
        limites_mod.registrar_consumo(
            s, paginas=limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA) - sobra)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        buscas = s.query(Search).all()
        assert all(b.last_incremental_at is not None for b in buscas)
        assert all(b.last_full_sweep_at is None for b in buscas)


def test_completa_nao_come_a_reserva_da_hora(sf, cfg, monkeypatch):
    """A completa nao pode descer o balde alem do que as incrementais ainda
    vao pedir ate a hora virar (antes sobravam 6 paginas e a hora ficava muda)."""
    agora = datetime(2026, 12, 9, 8, 0, 30)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        for b in s.query(Search):
            pass
        _duas_buscas(s)
        for b in s.query(Search):
            b.last_incremental_at = agora
        limites_mod.definir_teto(s, limites_mod.CHAVE_PAGINAS_HORA, 100)
        s.commit()
    client = FakeWallapopClient(pages=[[item(f"p{i}")] for i in range(300)])
    worker, _t = _worker(sf, cfg, client=client)
    # a completa so e devida porque full_sweep_hour=0 e nunca rodou
    for _ in range(60):
        worker.loop_once(ia=False)
    with sf() as s:
        assert limites_mod.resta_paginas(s) >= 26


def test_baselines_dividem_as_paginas_disponiveis(sf, cfg):
    """Uma baseline funda nao pode gastar as paginas da busca seguinte."""
    with sf() as s:
        make_search(s, name="larga", baseline_done=False,
                    api_params='{"keywords": "larga"}')
        make_search(s, name="estreita", baseline_done=False,
                    api_params='{"keywords": "estreita"}')
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        limites_mod.registrar_consumo(s, paginas=teto - 2)
        s.commit()
    client = FakeWallapopClient(
        pages=[[item("a")], [item("b")], [item("c")]])
    worker, _t = _worker(sf, cfg, client=client, max_pages=100)

    worker._run_sweeps()

    palavras = [call["params"]["keywords"] for call in client.search_calls]
    assert palavras == ["larga", "estreita"]


def test_primeira_busca_gira_entre_ciclos_com_uma_pagina_livre(sf, cfg):
    """Saldo minimo nao pode favorecer para sempre o menor id."""
    with sf() as s:
        for nome in ("a", "b", "c"):
            make_search(s, name=nome, baseline_done=False,
                        api_params=f'{{"keywords": "{nome}"}}')
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        limites_mod.registrar_consumo(s, paginas=teto - 1)
        s.commit()
    client = FakeWallapopClient(
        pages=[[item("p0")], [item("p1")], [item("p2")]])
    worker, _t = _worker(sf, cfg, client=client, max_pages=100)

    worker._run_sweeps()
    _zera_o_gasto(sf)  # representa a abertura da proxima janela horaria
    with sf() as s:
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        limites_mod.registrar_consumo(s, paginas=teto - 1)
        s.commit()
    worker._run_sweeps()

    primeiras = [call["params"]["keywords"] for call in client.search_calls]
    assert primeiras == ["a", "b"]


def test_buscas_identicas_compartilham_a_pagina_no_mesmo_ciclo(sf, cfg):
    """Dois consumidores da mesma coleta nao duplicam a chamada externa."""
    mesmos_params = '{"keywords": "macbook m1"}'
    with sf() as s:
        primeiro = make_search(s, name="sensor", baseline_done=False,
                               notify_enabled=False, api_params=mesmos_params)
        segundo = make_search(s, name="alerta", baseline_done=False,
                              notify_enabled=True, api_params=mesmos_params)
        ids = (primeiro.id, segundo.id)
        s.commit()
    client = FakeWallapopClient(pages=[[item("mac")]])
    worker, _t = _worker(sf, cfg, client=client)

    worker._run_sweeps()

    assert len(client.search_calls) == 1
    with sf() as s:
        assert all(s.get(Search, search_id).baseline_done for search_id in ids)


def test_gasto_e_debitado_pagina_a_pagina(sf, cfg):
    """Debito no fim do ciclo some no os._exit(1) do watchdog, e um kill loop
    faria o bot regastar o teto inteiro a cada restart, que e o oposto do que
    o anti-ban quer."""
    class _EspiaSobra(FakeWallapopClient):
        def __init__(self, sf_, **kw):
            super().__init__(**kw)
            self._sf = sf_
            self.sobras = []

        def search_page(self, params, next_page=None):
            with self._sf() as s:
                self.sobras.append(limites_mod.resta_paginas(s))
            return super().search_page(params, next_page)

    with sf() as s:
        make_search(s, baseline_done=False)
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        s.commit()
    client = _EspiaSobra(sf, pages=[[item("a")], [item("b")], [item("c")]])
    worker, _t = _worker(sf, cfg, client=client)
    for _ in range(3):
        worker.loop_once()
    # Um turno por ciclo, sempre debitado ANTES de a chamada sair.
    assert client.sobras == [teto - 1, teto - 2, teto - 3]


def test_watchdog_nao_mata_repontuacao_que_progride_entre_analises(
        sf, cfg, monkeypatch):
    """Regressao do ciclo de reinicios de 11/2026: a repontuacao rodava sem
    heartbeat, e duas analises lentas somadas passavam dos 600 s."""
    import json

    import app.ai.analyze as analyze_mod
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])

    with sf() as s:
        search = make_search(s, profile_key="iphone")
        for _ in range(2):
            listing = make_listing(s, search)
            s.add(Analysis(
                listing_id=listing.id, trigger="new", status="done",
                profile_key="iphone", is_product=True, ref_kind="none",
                extracted=json.dumps({"is_target": True, "confidence": 1.0,
                                      "model": "iphone 13 pro",
                                      "storage_gb": 128})))
        s.commit()

    worker, _t = _worker(sf, cfg)
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1))
    pontuadas = []

    def _pontuar_lento(session, config, listing, analysis):
        for _ in range(5):
            relogio[0] += timedelta(seconds=60)
            dog.check()
        relogio[0] += timedelta(seconds=1)
        dog.check()
        pontuadas.append(analysis.id)

    monkeypatch.setattr(analyze_mod, "rescore", _pontuar_lento)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    worker.loop_once()

    assert len(pontuadas) == 2
    assert exits == []


def test_watchdog_grava_a_pilha_das_threads_antes_de_encerrar(sf, cfg, capfd):
    """Sem a pilha, o log so dizia "travado" e nunca ONDE: descobrir que era a
    repontuacao exigiu reproduzir o travamento fora da VPS."""
    from app.worker import Watchdog

    worker, _t = _worker(sf, cfg)
    worker.last_loop_at = utcnow() - timedelta(seconds=601)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))

    dog.check()

    assert exits == [1]
    assert "most recent call first" in capfd.readouterr().err


def test_etapa_lenta_do_ciclo_aparece_no_log(sf, cfg, caplog, monkeypatch):
    worker, fake_time = _worker(sf, cfg)

    def _repontuar_lento():
        fake_time[0] += 45.0

    monkeypatch.setattr(worker, "_repontuar", _repontuar_lento)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    lentas = [r for r in caplog.records if "etapa lenta" in r.getMessage()]
    assert len(lentas) == 1
    assert "repontuacao" in lentas[0].getMessage()
    assert "45" in lentas[0].getMessage()


def test_ciclo_rapido_nao_gera_log_de_etapa(sf, cfg, caplog, monkeypatch):
    worker, _t = _worker(sf, cfg)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    assert not [r for r in caplog.records if "etapa lenta" in r.getMessage()]


def _gate_no_relogio(fake_time):
    """Fila de 3 s fixos que dorme no MESMO relogio falso do worker."""
    def _dorme(segundos):
        fake_time[0] += segundos
    return limites_mod.RequestGate(3.0, 3.0, clock=lambda: fake_time[0],
                                   sleep=_dorme, ruido=lambda a, _b: a)


def test_pausas_da_fila_nao_contam_como_etapa_lenta(sf, cfg, caplog,
                                                     monkeypatch):
    """Regressao 24/11/2026: as varreduras levavam 30-50 s quase so de pausa
    anti-ban (2-4 s entre requisicoes) e enchiam o log de "etapa lenta". Aqui:
    15 requisicoes, 42 s de pausa e 7,5 s de trabalho de verdade."""
    worker, fake_time = _worker(sf, cfg, gate_de=_gate_no_relogio)

    def _varredura_com_pausas():
        for _ in range(15):
            worker._gate.wait()
            fake_time[0] += 0.5
    monkeypatch.setattr(worker, "_run_sweeps", _varredura_com_pausas)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    assert not [r for r in caplog.records if "etapa lenta" in r.getMessage()]


def test_trabalho_lento_entre_pausas_ainda_aparece_no_log(sf, cfg, caplog,
                                                          monkeypatch):
    """Descontar a fila nao pode esconder a etapa lenta de verdade: 35 s de
    trabalho travado somados a 7,5 s de pausa, e o log diz quanto foi pausa."""
    worker, fake_time = _worker(sf, cfg, gate_de=_gate_no_relogio)

    def _varredura_lenta():
        for _ in range(4):
            worker._gate.wait()
            fake_time[0] += 0.5
        fake_time[0] += 35.0
    monkeypatch.setattr(worker, "_run_sweeps", _varredura_lenta)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    lentas = [r for r in caplog.records if "etapa lenta" in r.getMessage()]
    assert len(lentas) == 1
    assert lentas[0].levelno == logging.INFO
    assert "varreduras levou 44.5 s" in lentas[0].getMessage()
    assert "7.5 s de pausa da fila" in lentas[0].getMessage()


def test_completa_nao_encosta_na_reserva_de_detalhes(sf, cfg):
    """O re-detalhe semanal da completa usava o mesmo teto diario que o
    anuncio novo e sem reserva: em 22/11/2026 o teto de 2.000 acabou as 19h
    UTC e o anuncio novo da noite ficou sem detalhe. As paginas ja tinham
    reserva; os detalhes passam a ter tambem."""
    from types import SimpleNamespace
    worker, _t = _worker(sf, cfg)
    contado = SimpleNamespace(paginas=0, detalhes=0)
    poucos = limites_mod.DETALHES_RESERVADOS_PARA_INCREMENTAIS - 1

    completa = worker._cfg_da_vez(1000, poucos, contado, reserva=6)
    incremental = worker._cfg_da_vez(1000, poucos, contado)

    assert completa.detail_budget_per_cycle == 0
    assert incremental.detail_budget_per_cycle == min(
        cfg.detail_budget_per_cycle, poucos)
