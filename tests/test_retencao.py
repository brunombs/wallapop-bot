"""Retention, payload pruning and disk ceiling.

Every function here deletes data permanently, so most tests check what must
survive.
"""

import sqlite3
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import event, select, text

from app import espaco, retencao
from app.db import make_engine, utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, PricePoint, Silencio
from app.settings_store import get_setting, set_setting
from tests.factories import make_listing, make_search


def _velho(dias: int):
    return utcnow() - timedelta(days=dias)


def _com_orbita(session, search, **kw):
    """A listing with all its satellites: history, analysis, alert and pair."""
    listing = make_listing(session, search, **kw)
    session.add(PricePoint(listing_id=listing.id, price=listing.price))
    session.add(Analysis(listing_id=listing.id, trigger="new", status="done"))
    session.add(
        Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id="-1",
            reason="new",
            text="oi",
            status="sent",
        )
    )
    session.flush()
    return listing


def test_poda_zera_payload_velho_e_preserva_o_texto_do_rescore(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        velho = make_listing(
            s,
            busca,
            first_seen_at=_velho(30),
            raw='{"a": 1}',
            detail_raw='{"b": 2}',
            detail_fetched_at=_velho(30),
            description="iPhone 13 Pro 128GB azul",
            attrs='{"marca": "apple"}',
        )
        s.commit()
        alvo = velho.id

        assert retencao.podar_payloads(s, cfg) == 2

        podado = s.get(Listing, alvo)
        s.refresh(podado)
        assert podado.raw is None
        assert podado.detail_raw is None
        # `title`, `description` and `attrs` feed `derive` on every rescore.
        assert podado.description == "iPhone 13 Pro 128GB azul"
        assert podado.attrs == '{"marca": "apple"}'
        assert podado.title


def test_poda_nao_toca_payload_recente(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        novo = make_listing(
            s,
            busca,
            first_seen_at=_velho(2),
            raw='{"a": 1}',
            detail_raw='{"b": 2}',
            detail_fetched_at=_velho(2),
        )
        s.commit()
        alvo = novo.id

        assert retencao.podar_payloads(s, cfg) == 0

        guardado = s.get(Listing, alvo)
        s.refresh(guardado)
        assert guardado.raw == '{"a": 1}'
        assert guardado.detail_raw == '{"b": 2}'


def test_cada_coluna_envelhece_pelo_proprio_carimbo(sf, cfg):
    """`raw` ages by `first_seen_at`, `detail_raw` by `detail_fetched_at`.

    Otherwise a refetched old listing would be pruned again every day.
    """
    with sf() as s:
        busca = make_search(s)
        antigo_redetalhado = make_listing(
            s,
            busca,
            first_seen_at=_velho(300),
            raw='{"a": 1}',
            detail_raw='{"b": 2}',
            detail_fetched_at=_velho(1),
        )
        s.commit()
        alvo = antigo_redetalhado.id

        assert retencao.podar_payloads(s, cfg) == 1

        linha = s.get(Listing, alvo)
        s.refresh(linha)
        assert linha.raw is None
        assert linha.detail_raw == '{"b": 2}'


def test_poda_grava_null_de_verdade_e_nao_reencontra_o_mesmo_lote(sf, cfg):
    """Pruning must store SQL NULL, not JSON null, or the same batch loops forever."""
    with sf() as s:
        busca = make_search(s)
        for _ in range(3):
            make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

        retencao.podar_payloads(s, cfg)

        nulos = s.execute(text("select count(*) from listings where raw is null")).scalar()
        assert nulos == 3
        # a second pass finds nothing
        assert retencao.podar_payloads(s, cfg) == 0


def test_poda_respeita_o_orcamento_da_rodada(sf, cfg, monkeypatch):
    monkeypatch.setattr(retencao, "LOTE_PAYLOAD", 2)
    with sf() as s:
        busca = make_search(s)
        for _ in range(5):
            make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

        # two now, the rest in the next run
        assert retencao.podar_payloads(s, cfg, maximo=2) == 2
        restantes = s.execute(text("select count(*) from listings where raw is not null")).scalar()
        assert restantes == 3


def test_poda_carimba_a_hora_em_que_rodou(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

        retencao.podar_payloads(s, cfg)

        assert get_setting(s, espaco.CHAVE_ULTIMA_PODA)


def test_retencao_apaga_o_inativo_velho_com_toda_a_orbita(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        morto = _com_orbita(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        s.commit()
        alvo = morto.id

        assert retencao.aplicar_retencao(s, cfg) == 1

        assert s.get(Listing, alvo) is None
        assert s.execute(select(PricePoint).where(PricePoint.listing_id == alvo)).first() is None
        assert s.execute(select(Analysis).where(Analysis.listing_id == alvo)).first() is None
        assert (
            s.execute(select(Notification).where(Notification.listing_id == alvo)).first() is None
        )
        assert (
            s.execute(select(ListingSearch).where(ListingSearch.listing_id == alvo)).first() is None
        )


def test_retencao_nao_deixa_orfao_no_banco(sf, cfg):
    """Checked by SQLite itself with `pragma foreign_key_check`."""
    with sf() as s:
        busca = make_search(s)
        _com_orbita(s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200))
        s.commit()
        retencao.aplicar_retencao(s, cfg)
        s.commit()

    con = sqlite3.connect(cfg.db_path)
    assert con.execute("pragma foreign_key_check").fetchall() == []
    con.close()


def test_toda_tabela_que_aponta_para_listings_esta_na_purga(sf, cfg):
    """The purge list must match every table with a foreign key to `listings`."""
    con = sqlite3.connect(cfg.db_path)
    tabelas = [
        r[0]
        for r in con.execute(
            "select name from sqlite_master where type='table' "
            "and name not like 'sqlite_%' and name != 'alembic_version'"
        )
    ]
    apontam = {
        t
        for t in tabelas
        if any(fk[2] == "listings" for fk in con.execute(f'pragma foreign_key_list("{t}")'))
    }
    con.close()

    assert apontam == {m.__tablename__ for m in retencao.SATELITES}


def test_retencao_preserva_o_ativo_e_o_recente(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        # old, but still for sale
        ativo = make_listing(
            s, busca, status="active", first_seen_at=_velho(400), last_seen_at=_velho(400)
        )
        # dead, but seen yesterday
        recente = make_listing(
            s, busca, status="gone", first_seen_at=_velho(400), last_seen_at=_velho(1)
        )
        s.commit()
        ids = (ativo.id, recente.id)

        assert retencao.aplicar_retencao(s, cfg) == 0

        assert s.get(Listing, ids[0]) is not None
        assert s.get(Listing, ids[1]) is not None


def test_retencao_apaga_o_descartado_velho(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        descartado = make_listing(
            s,
            busca,
            discarded=True,
            status="active",
            first_seen_at=_velho(200),
            last_seen_at=_velho(200),
        )
        s.commit()
        alvo = descartado.id

        assert retencao.aplicar_retencao(s, cfg) == 1
        assert s.get(Listing, alvo) is None


def test_retencao_nunca_alcanca_a_janela_da_mediana(sf, cfg):
    """Listings inside `ref_window_days` are live comparables and must survive.

    `last_seen_at >= first_seen_at` and the retention floor of 90 days guarantee it.
    """
    with sf() as s:
        busca = make_search(s)
        # inside the 90-day window
        dentro = make_listing(
            s, busca, status="gone", first_seen_at=_velho(89), last_seen_at=_velho(89)
        )
        s.commit()
        alvo = dentro.id

        # even with only 30 days of retention configured
        curto = replace(cfg, retencao_dias=30)
        assert retencao.aplicar_retencao(s, curto) == 0
        assert s.get(Listing, alvo) is not None

        sobreviventes = s.execute(select(Listing.first_seen_at)).scalars().all()
        corte_da_regua = utcnow() - timedelta(days=cfg.ref_window_days)
        assert all(x > corte_da_regua for x in sobreviventes)


def test_piso_segura_mesmo_com_a_invariante_dos_carimbos_quebrada(sf, cfg):
    """The floor holds even if `last_seen_at < first_seen_at`."""
    with sf() as s:
        busca = make_search(s)
        torto = make_listing(
            s, busca, status="gone", first_seen_at=_velho(10), last_seen_at=_velho(200)
        )
        s.commit()
        alvo = torto.id

        assert retencao.aplicar_retencao(s, cfg) == 0
        assert s.get(Listing, alvo) is not None


def test_piso_trava_retencao_configurada_abaixo_da_janela(cfg):
    curto = replace(cfg, retencao_dias=30)
    assert espaco.prazo_de_retencao(curto) == 90
    assert espaco.piso_de_seguranca(curto) == 90
    # the floor also holds if only the env floor is lowered
    frouxo = replace(cfg, piso_retencao_dias=10)
    assert espaco.piso_de_seguranca(frouxo) == frouxo.ref_window_days


def test_retencao_respeita_o_orcamento_da_rodada(sf, cfg, monkeypatch):
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 2)
    with sf() as s:
        busca = make_search(s)
        for dias in (200, 201, 202, 203, 204):
            make_listing(
                s, busca, status="gone", first_seen_at=_velho(dias), last_seen_at=_velho(dias)
            )
        s.commit()

        assert retencao.aplicar_retencao(s, cfg, maximo=2) == 2
        assert s.execute(select(Listing)).scalars().all().__len__() == 3


def test_retencao_apaga_do_mais_velho_para_o_mais_novo(sf, cfg, monkeypatch):
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 1)
    with sf() as s:
        busca = make_search(s)
        antigo = make_listing(
            s, busca, status="gone", first_seen_at=_velho(300), last_seen_at=_velho(300)
        )
        menos_antigo = make_listing(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        s.commit()
        ids = (antigo.id, menos_antigo.id)

        retencao.aplicar_retencao(s, cfg, maximo=1)

        assert s.get(Listing, ids[0]) is None
        assert s.get(Listing, ids[1]) is not None


def test_tamanho_do_banco_soma_wal_e_shm(sf, cfg):
    from pathlib import Path

    with sf() as s:
        busca = make_search(s)
        for _ in range(50):
            make_listing(s, busca, raw="x" * 2000)
        s.commit()

        medido = espaco.tamanho_do_banco(cfg.db_path)

    principal = Path(cfg.db_path)
    soma = sum(
        p.stat().st_size
        for p in (principal, Path(f"{cfg.db_path}-wal"), Path(f"{cfg.db_path}-shm"))
        if p.exists()
    )
    assert medido == soma
    # measuring only the main file would miss the WAL
    assert Path(f"{cfg.db_path}-wal").exists()
    assert medido > principal.stat().st_size


def test_tamanho_do_banco_ignora_arquivo_que_nao_existe(tmp_path):
    assert espaco.tamanho_do_banco(str(tmp_path / "nao-existe.db")) == 0


def test_faixa_do_disco_muda_nos_limiares_de_atencao_e_alerta(cfg):
    assert espaco.faixa(10 * espaco.MB, cfg) == "ok"
    assert espaco.faixa(4001 * espaco.MB, cfg) == "atencao"
    assert espaco.faixa(5001 * espaco.MB, cfg) == "alerta"


def test_retrato_mostra_o_numero_medido_e_nunca_previsao(sf, cfg):
    with sf() as s:
        r = espaco.retrato(s, cfg)
    assert set(r) == {
        "medido_em",
        "banco_bytes",
        "teto_bytes",
        "alerta_bytes",
        "falta_bytes",
        "faixa",
        "tabelas",
        "politica",
        "ultima_poda",
        "ultima_retencao",
        "ultima_passagem_do_teto",
    }
    assert r["falta_bytes"] == r["teto_bytes"] - r["banco_bytes"]
    assert r["politica"]["piso_dias"] == 90
    assert any(t["tabela"] == "listings" for t in r["tabelas"])


def _tamanho_fixo(monkeypatch, bytes_: int):
    monkeypatch.setattr(espaco, "tamanho_do_banco", lambda _p: bytes_)


def test_guardiao_abaixo_do_teto_nao_apaga_nada(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, status="gone", first_seen_at=_velho(300), last_seen_at=_velho(300))
        s.commit()

        r = retencao.guardiao_de_teto(s, cfg)

        assert r.acima_do_teto is False
        assert r.apagados == 0
        assert s.execute(select(Listing)).scalars().all()


def test_guardiao_acima_do_teto_apaga_e_carimba(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    # 2 MB against a 1 MB ceiling with 4 listings: 512 KB each, so the target
    # is ceil(1 MB / 512 KB * 1.2) = 3.
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303):
            make_listing(
                s, busca, status="gone", first_seen_at=_velho(dias), last_seen_at=_velho(dias)
            )
        s.commit()

        r = retencao.guardiao_de_teto(s, pequeno)

        assert r.acima_do_teto is True
        assert r.meta == 3
        assert r.apagados == 3
        assert r.piso_bloqueou is False
        assert get_setting(s, espaco.CHAVE_ULTIMA_PASSAGEM_TETO)
        assert len(s.execute(select(Listing)).scalars().all()) == 1


def test_guardiao_repousa_24h_com_carimbo_no_banco(sf, cfg, monkeypatch):
    """The cooldown lives in `settings`, so a restart does not reset it."""
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303):
            make_listing(
                s, busca, status="gone", first_seen_at=_velho(dias), last_seen_at=_velho(dias)
            )
        s.commit()
        retencao.guardiao_de_teto(s, pequeno)
        s.commit()

    # a new session stands for a restarted worker
    with sf() as s:
        r = retencao.guardiao_de_teto(s, pequeno)
        assert r.em_repouso is True
        assert r.apagados == 0
        assert len(s.execute(select(Listing)).scalars().all()) == 1


def test_guardiao_nao_desce_do_piso_nem_toca_no_ativo(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 4 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        # dead but inside the 90-day floor
        novo_morto = make_listing(
            s, busca, status="gone", first_seen_at=_velho(10), last_seen_at=_velho(10)
        )
        # old but active: deleting it would re-alert it as new
        velho_ativo = make_listing(
            s, busca, status="active", first_seen_at=_velho(500), last_seen_at=_velho(1)
        )
        s.commit()
        ids = (novo_morto.id, velho_ativo.id)

        r = retencao.guardiao_de_teto(s, pequeno)

        assert r.apagados == 0
        assert r.piso_bloqueou is True
        assert s.get(Listing, ids[0]) is not None
        assert s.get(Listing, ids[1]) is not None


def test_guardiao_nunca_apaga_mais_que_o_teto_por_passagem(sf, cfg, monkeypatch):
    """A huge target signals a wrong calculation, so it is capped."""
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 5000 * espaco.MB)
    monkeypatch.setattr(retencao, "TETO_MAX_POR_PASSAGEM", 2)
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 1)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303, 304):
            make_listing(
                s, busca, status="gone", first_seen_at=_velho(dias), last_seen_at=_velho(dias)
            )
        s.commit()

        r = retencao.guardiao_de_teto(s, pequeno)

        assert r.meta == 2
        assert r.apagados == 2
        assert len(s.execute(select(Listing)).scalars().all()) == 3


def test_guardiao_com_banco_vazio_nao_divide_por_zero(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        r = retencao.guardiao_de_teto(s, pequeno)
        assert r.acima_do_teto is True
        assert r.apagados == 0


def _alerta_do(session, listing):
    return (
        session.execute(select(Notification).where(Notification.listing_id == listing.id))
        .scalars()
        .one()
    )


def test_retencao_preserva_anuncio_com_alerta_comentado(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        comentado = _com_orbita(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        _alerta_do(s, comentado).comentario = "otimo"
        _alerta_do(s, comentado).sent_at = _velho(100)
        sem = _com_orbita(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        _alerta_do(s, sem).sent_at = _velho(100)
        s.commit()
        a, b = comentado.id, sem.id

        assert retencao.aplicar_retencao(s, cfg) == 1

        assert s.get(Listing, a) is not None
        assert s.get(Listing, b) is None


def test_retencao_preserva_alerta_recente(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        recente = _com_orbita(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        _alerta_do(s, recente).sent_at = _velho(10)
        s.commit()
        alvo = recente.id

        assert retencao.aplicar_retencao(s, cfg) == 0
        assert s.get(Listing, alvo) is not None


def test_retencao_preserva_calado_marcado(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        marcado = make_listing(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        solto = make_listing(
            s, busca, status="gone", first_seen_at=_velho(200), last_seen_at=_velho(200)
        )
        s.add_all(
            [
                Silencio(listing_id=marcado.id, search_id=busca.id, motivo="x", devia_avisar=True),
                Silencio(listing_id=solto.id, search_id=busca.id, motivo="x"),
            ]
        )
        s.commit()
        a, b = marcado.id, solto.id

        assert retencao.aplicar_retencao(s, cfg) == 1

        assert s.get(Listing, a) is not None
        assert s.get(Listing, b) is None
        # the loose silence went too, without breaking the foreign key
        assert s.query(Silencio).count() == 1


def test_guardiao_nao_apaga_anuncio_com_alerta_comentado(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303):
            listing = make_listing(
                s, busca, status="gone", first_seen_at=_velho(dias), last_seen_at=_velho(dias)
            )
            if dias == 303:  # the oldest, first in line for deletion
                s.add(
                    Notification(
                        listing_id=listing.id,
                        search_id=busca.id,
                        chat_id="-1",
                        reason="new",
                        text="x",
                        status="sent",
                        sent_at=_velho(200),
                        comentario="bom",
                    )
                )
        s.commit()

        retencao.guardiao_de_teto(s, pequeno)

        restantes = s.execute(select(Listing)).scalars().all()
        assert len(restantes) >= 1
        assert any(x.first_seen_at < _velho(302) for x in restantes)


def _ops(session) -> list[str]:
    return [
        n.text
        for n in session.execute(select(Notification).where(Notification.reason == "ops"))
        .scalars()
        .all()
    ]


def test_virada_de_faixa_avisa_uma_vez_so(sf, cfg, monkeypatch):
    with sf() as s:
        set_setting(s, "error_chat_id", "-100")
        s.commit()

        # first measurement: not a state change
        _tamanho_fixo(monkeypatch, 10 * espaco.MB)
        retencao.faxina_de_espaco(s, cfg)
        assert _ops(s) == []
        assert get_setting(s, espaco.CHAVE_FAIXA_VIGENTE) == "ok"

        # into the yellow band: warns
        _tamanho_fixo(monkeypatch, 4500 * espaco.MB)
        retencao.faxina_de_espaco(s, cfg)
        avisos = _ops(s)
        assert len(avisos) == 1
        assert "🟡" in avisos[0]

        # still yellow: silent
        retencao.faxina_de_espaco(s, cfg)
        assert len(_ops(s)) == 1

        # back to green: warns again
        _tamanho_fixo(monkeypatch, 10 * espaco.MB)
        retencao.faxina_de_espaco(s, cfg)
        avisos = _ops(s)
        assert len(avisos) == 2
        assert "🟢" in avisos[1]


def test_faxina_respeita_o_repouso_de_24h_gravado_no_banco(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        make_listing(s, busca, status="gone", first_seen_at=_velho(300), last_seen_at=_velho(300))
        s.commit()

        retencao.faxina_de_espaco(s, cfg)
        assert s.execute(text("select count(*) from listings where raw is not null")).scalar() == 0
        assert len(s.execute(select(Listing)).scalars().all()) == 1

        # a second run on the same day repeats nothing
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        make_listing(s, busca, status="gone", first_seen_at=_velho(300), last_seen_at=_velho(300))
        s.commit()

        retencao.faxina_de_espaco(s, cfg)
        assert s.execute(text("select count(*) from listings where raw is not null")).scalar() == 1
        assert len(s.execute(select(Listing)).scalars().all()) == 3


def test_faxina_volta_a_agir_depois_de_24h(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()
        retencao.faxina_de_espaco(s, cfg)

        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        set_setting(s, espaco.CHAVE_ULTIMA_PODA, (utcnow() - timedelta(hours=25)).isoformat())
        s.commit()

        retencao.faxina_de_espaco(s, cfg)
        assert s.execute(text("select count(*) from listings where raw is not null")).scalar() == 0


def test_faxina_avisa_quando_o_piso_impede_a_limpeza(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 4 * espaco.MB)
    with sf() as s:
        set_setting(s, "error_chat_id", "-100")
        set_setting(s, espaco.CHAVE_FAIXA_VIGENTE, "alerta")
        busca = make_search(s)
        make_listing(s, busca, status="gone", first_seen_at=_velho(10), last_seen_at=_velho(10))
        s.commit()

        retencao.faxina_de_espaco(s, pequeno)

        avisos = _ops(s)
        assert any("piso" in a for a in avisos)
        assert len(s.execute(select(Listing)).scalars().all()) == 1


def test_faxina_avisa_como_rotina(sf, cfg, monkeypatch):
    """The cleanup message is routine, not an alarm.

    Ages sit between the floor (90) and the normal retention (120), so only the
    disk guard can delete them.
    """
    avisos = []
    monkeypatch.setattr(
        retencao, "notify_ops", lambda s, t, rotina=False: avisos.append((t, rotina))
    )
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (100, 101, 102, 103):
            make_listing(
                s, busca, status="gone", first_seen_at=_velho(dias), last_seen_at=_velho(dias)
            )
        s.commit()

        retencao.faxina_de_espaco(s, pequeno)

        faxina = [rotina for texto, rotina in avisos if "🧹" in texto]
        assert faxina == [True]


def test_faxina_nao_quebra_sem_chat_de_ops(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 4500 * espaco.MB)
    with sf() as s:
        set_setting(s, espaco.CHAVE_FAIXA_VIGENTE, "ok")
        s.commit()
        retencao.faxina_de_espaco(s, cfg)
        assert get_setting(s, espaco.CHAVE_FAIXA_VIGENTE) == "atencao"


def test_worker_roda_a_faxina_no_ciclo(sf, cfg, monkeypatch):
    from app.worker import Worker
    from tests.fakes import FakePool, FakeWallapopClient

    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

    worker = Worker(sf, cfg, FakeWallapopClient(pages=[[]]), FakePool([]))
    worker.loop_once()

    with sf() as s:
        assert s.execute(text("select count(*) from listings where raw is not null")).scalar() == 0
        assert get_setting(s, espaco.CHAVE_ULTIMA_PODA)


def test_auto_vacuum_incremental_esta_ligado_no_banco_novo(sf, cfg):
    """`auto_vacuum` set after `journal_mode=WAL` is silently ignored."""
    with sf() as s:
        assert s.execute(text("pragma auto_vacuum")).scalar() == 2


def test_conexao_nova_nao_espera_quem_esta_gravando(sf, cfg):
    """Setting `auto_vacuum` takes the write lock, even with the value it already has."""
    outro = sqlite3.connect(cfg.db_path)
    outro.execute("BEGIN IMMEDIATE")
    engine = make_engine(cfg.db_path)
    comandos = []

    @event.listens_for(engine, "connect", insert=True)
    def _anotar(conexao, _registro):
        conexao.set_trace_callback(comandos.append)

    try:
        with engine.connect() as con:
            con.execute(text("SELECT count(*) FROM settings"))
    finally:
        engine.dispose()
        outro.close()
    assert "PRAGMA journal_mode=WAL" in comandos
    assert not [c for c in comandos if c.startswith("PRAGMA auto_vacuum=")]


def test_revisao_010_liga_o_auto_vacuum_em_banco_que_ja_existe(tmp_path):
    """An existing database only gets auto_vacuum through revision 010's VACUUM."""
    from alembic import command
    from sqlalchemy import create_engine

    from app.db import make_engine
    from app.migrate import _cfg, run_migrations

    db = str(tmp_path / "legado.db")
    # Raw engine without the project pragmas, migrated for real up to 009:
    # `create_all` plus `stamp` would create tables that later revisions add.
    bruto = create_engine(f"sqlite:///{db}")
    command.upgrade(_cfg(bruto), "009")
    bruto.dispose()

    con = sqlite3.connect(db)
    assert con.execute("pragma auto_vacuum").fetchone()[0] == 0
    con.close()

    run_migrations(make_engine(db))

    con = sqlite3.connect(db)
    assert con.execute("pragma auto_vacuum").fetchone()[0] == 2
    con.close()


def test_purga_devolve_paginas_ao_sistema(sf, cfg, monkeypatch):
    """Purged pages must leave the file, not just move to the free list."""
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 50)
    with sf() as s:
        busca = make_search(s)
        for _ in range(300):
            make_listing(
                s,
                busca,
                status="gone",
                first_seen_at=_velho(300),
                last_seen_at=_velho(300),
                raw="x" * 4000,
                detail_raw="y" * 4000,
            )
        s.commit()
        paginas_antes = s.execute(text("pragma page_count")).scalar()

        retencao.aplicar_retencao(s, cfg)
        s.commit()

        paginas_depois = s.execute(text("pragma page_count")).scalar()
        livres = s.execute(text("pragma freelist_count")).scalar()
        assert livres == 0
        # it really shrank
        assert paginas_depois < paginas_antes * 0.2


def test_faxina_apaga_silencio_velho_sem_marca(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        ls = [make_listing(s, busca) for _ in range(3)]
        s.add_all(
            [
                Silencio(
                    listing_id=ls[0].id, search_id=busca.id, motivo="x", atualizado_em=_velho(70)
                ),
                Silencio(
                    listing_id=ls[1].id,
                    search_id=busca.id,
                    motivo="x",
                    atualizado_em=_velho(70),
                    comentario="bom calado",
                ),
                Silencio(
                    listing_id=ls[2].id, search_id=busca.id, motivo="x", atualizado_em=_velho(5)
                ),
            ]
        )
        s.commit()

        retencao.faxina_de_espaco(s, cfg)

        restantes = {x.listing_id for x in s.query(Silencio).all()}
        assert restantes == {ls[1].id, ls[2].id}
