"""Retencao do acervo, poda de payload e teto de espaco (ADR 0034 em SQLite).

Toda funcao aqui APAGA, e o erro so tem uma direcao: perda permanente. Por
isso a maior parte destes testes nao verifica o que sumiu, e sim o que TINHA
que sobrar (o anuncio dentro da janela da mediana, o texto que alimenta o
rescore, a linha ativa que carrega o dedup).
"""
import sqlite3
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import select, text

from app import espaco, retencao
from app.db import utcnow
from app.models import (Analysis, Listing, ListingSearch, Notification,
                        PricePoint, Silencio)
from app.settings_store import get_setting, set_setting
from tests.factories import make_listing, make_search


def _velho(dias: int):
    return utcnow() - timedelta(days=dias)


def _com_orbita(session, search, **kw):
    """Um anuncio com tudo que pendura nele: historico, analise, alerta e par."""
    listing = make_listing(session, search, **kw)
    session.add(PricePoint(listing_id=listing.id, price=listing.price))
    session.add(Analysis(listing_id=listing.id, trigger="new", status="done"))
    session.add(Notification(listing_id=listing.id, search_id=search.id,
                             chat_id="-1", reason="new", text="oi",
                             status="sent"))
    session.flush()
    return listing


# --- poda de payload --------------------------------------------------------


def test_poda_zera_payload_velho_e_preserva_o_texto_do_rescore(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        velho = make_listing(
            s, busca, first_seen_at=_velho(30), raw='{"a": 1}',
            detail_raw='{"b": 2}', detail_fetched_at=_velho(30),
            description="iPhone 13 Pro 128GB azul", attrs='{"marca": "apple"}')
        s.commit()
        alvo = velho.id

        assert retencao.podar_payloads(s, cfg) == 2

        podado = s.get(Listing, alvo)
        s.refresh(podado)
        assert podado.raw is None
        assert podado.detail_raw is None
        # `title`, `description` e `attrs` alimentam `derive` a cada rescore:
        # zera-los degradaria nota em silencio meses depois.
        assert podado.description == "iPhone 13 Pro 128GB azul"
        assert podado.attrs == '{"marca": "apple"}'
        assert podado.title


def test_poda_nao_toca_payload_recente(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        novo = make_listing(s, busca, first_seen_at=_velho(2), raw='{"a": 1}',
                            detail_raw='{"b": 2}',
                            detail_fetched_at=_velho(2))
        s.commit()
        alvo = novo.id

        assert retencao.podar_payloads(s, cfg) == 0

        guardado = s.get(Listing, alvo)
        s.refresh(guardado)
        assert guardado.raw == '{"a": 1}'
        assert guardado.detail_raw == '{"b": 2}'


def test_cada_coluna_envelhece_pelo_proprio_carimbo(sf, cfg):
    """`raw` por `first_seen_at`, `detail_raw` por `detail_fetched_at`.

    Trocar os dois criaria um defeito PERMANENTE: o redetalhe regrava
    `detail_raw` em anuncio antigo que ainda esta vivo, e julgado por
    `first_seen_at` ele seria zerado toda manha e regravado toda tarde, para
    sempre.
    """
    with sf() as s:
        busca = make_search(s)
        antigo_redetalhado = make_listing(
            s, busca, first_seen_at=_velho(300), raw='{"a": 1}',
            detail_raw='{"b": 2}', detail_fetched_at=_velho(1))
        s.commit()
        alvo = antigo_redetalhado.id

        assert retencao.podar_payloads(s, cfg) == 1

        linha = s.get(Listing, alvo)
        s.refresh(linha)
        assert linha.raw is None
        assert linha.detail_raw == '{"b": 2}'


def test_poda_grava_null_de_verdade_e_nao_reencontra_o_mesmo_lote(sf, cfg):
    """A pergunta e feita ao BANCO, nao ao Python.

    Foi assim que o porte da OLX descobriu que `.values(raw=None)` em coluna
    JSONB gravava o valor JSON `null`: a coluna deixava de ser SQL NULL,
    `IS NOT NULL` continuava verdadeiro e o lote seguinte reencontrava as
    mesmas linhas, num laco infinito.
    """
    with sf() as s:
        busca = make_search(s)
        for _ in range(3):
            make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

        retencao.podar_payloads(s, cfg)

        nulos = s.execute(text(
            "select count(*) from listings where raw is null")).scalar()
        assert nulos == 3
        # segunda passagem nao acha nada: prova de que o predicado fechou
        assert retencao.podar_payloads(s, cfg) == 0


def test_poda_respeita_o_orcamento_da_rodada(sf, cfg, monkeypatch):
    monkeypatch.setattr(retencao, "LOTE_PAYLOAD", 2)
    with sf() as s:
        busca = make_search(s)
        for _ in range(5):
            make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

        # dois agora, e o resto fica para a rodada seguinte
        assert retencao.podar_payloads(s, cfg, maximo=2) == 2
        restantes = s.execute(text(
            "select count(*) from listings where raw is not null")).scalar()
        assert restantes == 3


def test_poda_carimba_a_hora_em_que_rodou(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

        retencao.podar_payloads(s, cfg)

        assert get_setting(s, espaco.CHAVE_ULTIMA_PODA)


# --- retencao do acervo -----------------------------------------------------


def test_retencao_apaga_o_inativo_velho_com_toda_a_orbita(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        morto = _com_orbita(s, busca, status="gone", first_seen_at=_velho(200),
                            last_seen_at=_velho(200))
        s.commit()
        alvo = morto.id

        assert retencao.aplicar_retencao(s, cfg) == 1

        assert s.get(Listing, alvo) is None
        assert s.execute(select(PricePoint).where(
            PricePoint.listing_id == alvo)).first() is None
        assert s.execute(select(Analysis).where(
            Analysis.listing_id == alvo)).first() is None
        assert s.execute(select(Notification).where(
            Notification.listing_id == alvo)).first() is None
        assert s.execute(select(ListingSearch).where(
            ListingSearch.listing_id == alvo)).first() is None


def test_retencao_nao_deixa_orfao_no_banco(sf, cfg):
    """A prova e do proprio SQLite, nao do ORM: `pragma foreign_key_check`."""
    with sf() as s:
        busca = make_search(s)
        _com_orbita(s, busca, status="gone", first_seen_at=_velho(200),
                    last_seen_at=_velho(200))
        s.commit()
        retencao.aplicar_retencao(s, cfg)
        s.commit()

    con = sqlite3.connect(cfg.db_path)
    assert con.execute("pragma foreign_key_check").fetchall() == []
    con.close()


def test_toda_tabela_que_aponta_para_listings_esta_na_purga(sf, cfg):
    """O guarda-costas desta tarefa inteira.

    A purga apaga uma lista FIXA de satelites. No dia em que alguem criar uma
    tabela nova com FK para `listings`, ou a purga estoura em producao (FK
    violada) ou, pior, alguem "conserta" pondo CASCADE e alguma coisa passa a
    sumir em silencio. Este teste pergunta ao proprio SQLite quem aponta para
    `listings` e exige que a lista da purga seja exatamente esse conjunto.
    """
    con = sqlite3.connect(cfg.db_path)
    tabelas = [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' "
        "and name not like 'sqlite_%' and name != 'alembic_version'")]
    apontam = {t for t in tabelas
               if any(fk[2] == "listings"
                      for fk in con.execute(f'pragma foreign_key_list("{t}")'))}
    con.close()

    assert apontam == {m.__tablename__ for m in retencao.SATELITES}


def test_retencao_preserva_o_ativo_e_o_recente(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        # velho de sobra, mas ainda a venda: nao e acervo, e mercado
        ativo = make_listing(s, busca, status="active",
                             first_seen_at=_velho(400), last_seen_at=_velho(400))
        # morto, mas visto ontem
        recente = make_listing(s, busca, status="gone",
                               first_seen_at=_velho(400), last_seen_at=_velho(1))
        s.commit()
        ids = (ativo.id, recente.id)

        assert retencao.aplicar_retencao(s, cfg) == 0

        assert s.get(Listing, ids[0]) is not None
        assert s.get(Listing, ids[1]) is not None


def test_retencao_apaga_o_descartado_velho(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        descartado = make_listing(s, busca, discarded=True, status="active",
                                  first_seen_at=_velho(200),
                                  last_seen_at=_velho(200))
        s.commit()
        alvo = descartado.id

        assert retencao.aplicar_retencao(s, cfg) == 1
        assert s.get(Listing, alvo) is None


def test_retencao_nunca_alcanca_a_janela_da_mediana(sf, cfg):
    """O anuncio dentro de `ref_window_days` e comparavel vivo (T1.13).

    Apaga-lo encolheria a base de referencia em silencio. A garantia nao e
    coincidencia: `last_seen_at >= first_seen_at` sempre, e o prazo efetivo
    nunca desce do piso de 90 dias, entao quem cai pelo `last_seen_at` ja
    esta fora da janela pelo `first_seen_at`.
    """
    with sf() as s:
        busca = make_search(s)
        # visto pela ultima vez ha 89 dias: dentro da janela dos 90
        dentro = make_listing(s, busca, status="gone",
                              first_seen_at=_velho(89), last_seen_at=_velho(89))
        s.commit()
        alvo = dentro.id

        # mesmo com o painel pedindo 30 dias de acervo
        curto = replace(cfg, retencao_dias=30)
        assert retencao.aplicar_retencao(s, curto) == 0
        assert s.get(Listing, alvo) is not None

        sobreviventes = s.execute(select(Listing.first_seen_at)).scalars().all()
        corte_da_regua = utcnow() - timedelta(days=cfg.ref_window_days)
        assert all(x > corte_da_regua for x in sobreviventes)


def test_piso_segura_mesmo_com_a_invariante_dos_carimbos_quebrada(sf, cfg):
    """`last_seen_at < first_seen_at` nao acontece hoje, e nao e o banco que
    garante isso: e convencao de app/sweeps.py. Uma importacao que preenchesse
    `first_seen_at` a partir de `posted_at` bastaria para quebrar. Quando
    quebrar, a retencao tem que continuar parando no piso."""
    with sf() as s:
        busca = make_search(s)
        torto = make_listing(s, busca, status="gone", first_seen_at=_velho(10),
                             last_seen_at=_velho(200))
        s.commit()
        alvo = torto.id

        assert retencao.aplicar_retencao(s, cfg) == 0
        assert s.get(Listing, alvo) is not None


def test_piso_trava_retencao_configurada_abaixo_da_janela(cfg):
    curto = replace(cfg, retencao_dias=30)
    assert espaco.prazo_de_retencao(curto) == 90
    assert espaco.piso_de_seguranca(curto) == 90
    # e o piso continua valendo se alguem baixar so o piso no env
    frouxo = replace(cfg, piso_retencao_dias=10)
    assert espaco.piso_de_seguranca(frouxo) == frouxo.ref_window_days


def test_retencao_respeita_o_orcamento_da_rodada(sf, cfg, monkeypatch):
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 2)
    with sf() as s:
        busca = make_search(s)
        for dias in (200, 201, 202, 203, 204):
            make_listing(s, busca, status="gone", first_seen_at=_velho(dias),
                         last_seen_at=_velho(dias))
        s.commit()

        assert retencao.aplicar_retencao(s, cfg, maximo=2) == 2
        assert s.execute(select(Listing)).scalars().all().__len__() == 3


def test_retencao_apaga_do_mais_velho_para_o_mais_novo(sf, cfg, monkeypatch):
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 1)
    with sf() as s:
        busca = make_search(s)
        antigo = make_listing(s, busca, status="gone", first_seen_at=_velho(300),
                              last_seen_at=_velho(300))
        menos_antigo = make_listing(s, busca, status="gone",
                                    first_seen_at=_velho(200),
                                    last_seen_at=_velho(200))
        s.commit()
        ids = (antigo.id, menos_antigo.id)

        retencao.aplicar_retencao(s, cfg, maximo=1)

        assert s.get(Listing, ids[0]) is None
        assert s.get(Listing, ids[1]) is not None


def test_quantos_elegiveis_nao_apaga_nada(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, status="gone", first_seen_at=_velho(200),
                     last_seen_at=_velho(200))
        s.commit()

        assert retencao.quantos_elegiveis(s, cfg) == 1
        assert s.execute(select(Listing)).scalars().all()


# --- medicao de espaco ------------------------------------------------------


def test_tamanho_do_banco_soma_wal_e_shm(sf, cfg):
    from pathlib import Path

    with sf() as s:
        busca = make_search(s)
        for _ in range(50):
            make_listing(s, busca, raw="x" * 2000)
        s.commit()

        medido = espaco.tamanho_do_banco(cfg.db_path)

    principal = Path(cfg.db_path)
    soma = sum(p.stat().st_size for p in (
        principal, Path(f"{cfg.db_path}-wal"), Path(f"{cfg.db_path}-shm"))
        if p.exists())
    assert medido == soma
    # o WAL existe e pesa: medir so o arquivo principal mentiria
    assert Path(f"{cfg.db_path}-wal").exists()
    assert medido > principal.stat().st_size


def test_tamanho_do_banco_ignora_arquivo_que_nao_existe(tmp_path):
    assert espaco.tamanho_do_banco(str(tmp_path / "nao-existe.db")) == 0


def test_faixa_por_limiar(cfg):
    assert espaco.faixa(10 * espaco.MB, cfg) == "ok"
    assert espaco.faixa(4001 * espaco.MB, cfg) == "atencao"
    assert espaco.faixa(5001 * espaco.MB, cfg) == "alerta"


def test_retrato_mostra_o_numero_medido_e_nunca_previsao(sf, cfg):
    with sf() as s:
        r = espaco.retrato(s, cfg)
    assert set(r) == {"medido_em", "banco_bytes", "teto_bytes", "alerta_bytes",
                      "falta_bytes", "faixa", "tabelas", "politica",
                      "ultima_poda", "ultima_retencao",
                      "ultima_passagem_do_teto"}
    assert r["falta_bytes"] == r["teto_bytes"] - r["banco_bytes"]
    assert r["politica"]["piso_dias"] == 90
    assert any(t["tabela"] == "listings" for t in r["tabelas"])


# --- guardiao de teto -------------------------------------------------------


def _tamanho_fixo(monkeypatch, bytes_: int):
    monkeypatch.setattr(espaco, "tamanho_do_banco", lambda _p: bytes_)


def test_guardiao_abaixo_do_teto_nao_apaga_nada(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, status="gone", first_seen_at=_velho(300),
                     last_seen_at=_velho(300))
        s.commit()

        r = retencao.guardiao_de_teto(s, cfg)

        assert r.acima_do_teto is False
        assert r.apagados == 0
        assert s.execute(select(Listing)).scalars().all()


def test_guardiao_acima_do_teto_apaga_e_carimba(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    # 2 MB de banco contra 1 MB de teto, com 4 anuncios: cada um "vale"
    # 512 KB, o excesso e 1 MB, e a meta e ceil(1 MB / 512 KB * 1.2) = 3
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303):
            make_listing(s, busca, status="gone", first_seen_at=_velho(dias),
                         last_seen_at=_velho(dias))
        s.commit()

        r = retencao.guardiao_de_teto(s, pequeno)

        assert r.acima_do_teto is True
        assert r.meta == 3
        assert r.apagados == 3
        assert r.piso_bloqueou is False
        assert get_setting(s, espaco.CHAVE_ULTIMA_PASSAGEM_TETO)
        assert len(s.execute(select(Listing)).scalars().all()) == 1


def test_guardiao_repousa_24h_com_carimbo_no_banco(sf, cfg, monkeypatch):
    """O repouso mora em `settings` e nao em memoria: cada deploy reinicia o
    worker, e um contador em memoria autorizaria uma passagem por deploy."""
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303):
            make_listing(s, busca, status="gone", first_seen_at=_velho(dias),
                         last_seen_at=_velho(dias))
        s.commit()
        retencao.guardiao_de_teto(s, pequeno)
        s.commit()

    # sessao nova = worker reiniciado; o carimbo continua no banco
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
        # dentro do piso de 90 dias, e morto: intocavel mesmo assim
        novo_morto = make_listing(s, busca, status="gone",
                                  first_seen_at=_velho(10),
                                  last_seen_at=_velho(10))
        # velho de sobra, mas ainda a venda: apaga-lo derrubaria o dedup e a
        # varredura seguinte o reavisaria como novidade
        velho_ativo = make_listing(s, busca, status="active",
                                   first_seen_at=_velho(500),
                                   last_seen_at=_velho(1))
        s.commit()
        ids = (novo_morto.id, velho_ativo.id)

        r = retencao.guardiao_de_teto(s, pequeno)

        assert r.apagados == 0
        assert r.piso_bloqueou is True
        assert s.get(Listing, ids[0]) is not None
        assert s.get(Listing, ids[1]) is not None


def test_guardiao_nunca_apaga_mais_que_o_teto_por_passagem(sf, cfg, monkeypatch):
    """Mesmo sob pressao, meta gigante e sinal de conta errada."""
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 5000 * espaco.MB)
    monkeypatch.setattr(retencao, "TETO_MAX_POR_PASSAGEM", 2)
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 1)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303, 304):
            make_listing(s, busca, status="gone", first_seen_at=_velho(dias),
                         last_seen_at=_velho(dias))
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


# --- revisao do dono: o que ele vai comentar nao cai ------------------------


def _alerta_do(session, listing):
    return session.execute(select(Notification).where(
        Notification.listing_id == listing.id)).scalars().one()


def test_retencao_preserva_anuncio_com_alerta_comentado(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        comentado = _com_orbita(s, busca, status="gone",
                                first_seen_at=_velho(200),
                                last_seen_at=_velho(200))
        _alerta_do(s, comentado).comentario = "otimo"
        _alerta_do(s, comentado).sent_at = _velho(100)
        sem = _com_orbita(s, busca, status="gone", first_seen_at=_velho(200),
                          last_seen_at=_velho(200))
        _alerta_do(s, sem).sent_at = _velho(100)
        s.commit()
        a, b = comentado.id, sem.id

        assert retencao.aplicar_retencao(s, cfg) == 1

        assert s.get(Listing, a) is not None
        assert s.get(Listing, b) is None


def test_retencao_preserva_alerta_recente(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        recente = _com_orbita(s, busca, status="gone",
                              first_seen_at=_velho(200),
                              last_seen_at=_velho(200))
        _alerta_do(s, recente).sent_at = _velho(10)
        s.commit()
        alvo = recente.id

        assert retencao.aplicar_retencao(s, cfg) == 0
        assert s.get(Listing, alvo) is not None


def test_retencao_preserva_calado_marcado(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        marcado = make_listing(s, busca, status="gone",
                               first_seen_at=_velho(200),
                               last_seen_at=_velho(200))
        solto = make_listing(s, busca, status="gone",
                             first_seen_at=_velho(200),
                             last_seen_at=_velho(200))
        s.add_all([
            Silencio(listing_id=marcado.id, search_id=busca.id, motivo="x",
                     devia_avisar=True),
            Silencio(listing_id=solto.id, search_id=busca.id, motivo="x")])
        s.commit()
        a, b = marcado.id, solto.id

        assert retencao.aplicar_retencao(s, cfg) == 1

        assert s.get(Listing, a) is not None
        assert s.get(Listing, b) is None
        # o silencio solto caiu junto (satelite), sem estourar a FK
        assert s.query(Silencio).count() == 1


def test_guardiao_respeita_a_revisao(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (300, 301, 302, 303):
            l = make_listing(s, busca, status="gone", first_seen_at=_velho(dias),
                             last_seen_at=_velho(dias))
            if dias == 303:  # o mais velho: o primeiro da fila de apagar
                s.add(Notification(listing_id=l.id, search_id=busca.id,
                                   chat_id="-1", reason="new", text="x",
                                   status="sent", sent_at=_velho(200),
                                   comentario="bom"))
        s.commit()

        retencao.guardiao_de_teto(s, pequeno)

        restantes = s.execute(select(Listing)).scalars().all()
        assert len(restantes) >= 1
        assert any(l.first_seen_at < _velho(302) for l in restantes)


# --- faxina completa do worker ----------------------------------------------


def _ops(session) -> list[str]:
    return [n.text for n in session.execute(select(Notification).where(
        Notification.reason == "ops")).scalars().all()]


def test_virada_de_faixa_avisa_uma_vez_so(sf, cfg, monkeypatch):
    with sf() as s:
        set_setting(s, "error_chat_id", "-100")
        s.commit()

        # primeira medicao: e o comeco da instalacao, nao uma virada
        _tamanho_fixo(monkeypatch, 10 * espaco.MB)
        retencao.faxina_de_espaco(s, cfg)
        assert _ops(s) == []
        assert get_setting(s, espaco.CHAVE_FAIXA_VIGENTE) == "ok"

        # sobe para a faixa amarela: avisa
        _tamanho_fixo(monkeypatch, 4500 * espaco.MB)
        retencao.faxina_de_espaco(s, cfg)
        avisos = _ops(s)
        assert len(avisos) == 1
        assert "🟡" in avisos[0]

        # continua amarela: cala
        retencao.faxina_de_espaco(s, cfg)
        assert len(_ops(s)) == 1

        # volta ao verde: fala de novo, porque funcionar tambem e noticia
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
        make_listing(s, busca, status="gone", first_seen_at=_velho(300),
                     last_seen_at=_velho(300))
        s.commit()

        retencao.faxina_de_espaco(s, cfg)
        assert s.execute(text(
            "select count(*) from listings where raw is not null")).scalar() == 0
        assert len(s.execute(select(Listing)).scalars().all()) == 1

        # segunda rodada no mesmo dia: nao repete nem a poda nem a retencao
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        make_listing(s, busca, status="gone", first_seen_at=_velho(300),
                     last_seen_at=_velho(300))
        s.commit()

        retencao.faxina_de_espaco(s, cfg)
        assert s.execute(text(
            "select count(*) from listings where raw is not null")).scalar() == 1
        assert len(s.execute(select(Listing)).scalars().all()) == 3


def test_faxina_volta_a_agir_depois_de_24h(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()
        retencao.faxina_de_espaco(s, cfg)

        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        set_setting(s, espaco.CHAVE_ULTIMA_PODA,
                    (utcnow() - timedelta(hours=25)).isoformat())
        s.commit()

        retencao.faxina_de_espaco(s, cfg)
        assert s.execute(text(
            "select count(*) from listings where raw is not null")).scalar() == 0


def test_faxina_avisa_quando_o_piso_impede_a_limpeza(sf, cfg, monkeypatch):
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 4 * espaco.MB)
    with sf() as s:
        set_setting(s, "error_chat_id", "-100")
        set_setting(s, espaco.CHAVE_FAIXA_VIGENTE, "alerta")
        busca = make_search(s)
        make_listing(s, busca, status="gone", first_seen_at=_velho(10),
                     last_seen_at=_velho(10))
        s.commit()

        retencao.faxina_de_espaco(s, pequeno)

        avisos = _ops(s)
        assert any("piso" in a for a in avisos)
        assert len(s.execute(select(Listing)).scalars().all()) == 1


def test_faxina_avisa_como_rotina(sf, cfg, monkeypatch):
    """🧹 e o guardiao fazendo o trabalho dele, com nada quebrado — nao e
    alarme. Rotina diaria num canal de alarme e como o alarme deixa de ser
    lido. Mesmo cenario de `test_guardiao_acima_do_teto_apaga_e_carimba`
    (banco acima do teto, com acervo antigo apagavel), mas passando pela
    faxina inteira para chegar na mensagem 🧹 de verdade. Os dias ficam entre
    o piso (90) e o prazo normal de retencao (120): velhos o bastante para o
    guardiao poder apagar, recentes o bastante para `aplicar_retencao` (que
    roda antes, dentro da faxina) nao os apagar primeiro e esvaziar o
    cenario."""
    avisos = []
    monkeypatch.setattr(retencao, "notify_ops",
                        lambda s, t, rotina=False: avisos.append((t, rotina)))
    pequeno = replace(cfg, teto_banco_mb=1)
    _tamanho_fixo(monkeypatch, 2 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        for dias in (100, 101, 102, 103):
            make_listing(s, busca, status="gone", first_seen_at=_velho(dias),
                         last_seen_at=_velho(dias))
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
    from tests.fakes import FakePool, FakeWallapopClient
    from app.worker import Worker

    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        make_listing(s, busca, first_seen_at=_velho(30), raw='{"a": 1}')
        s.commit()

    worker = Worker(sf, cfg, FakeWallapopClient(pages=[[]]), FakePool([]))
    worker.loop_once()

    with sf() as s:
        assert s.execute(text(
            "select count(*) from listings where raw is not null")).scalar() == 0
        assert get_setting(s, espaco.CHAVE_ULTIMA_PODA)


# --- devolucao de paginas ao sistema ----------------------------------------


def test_auto_vacuum_incremental_esta_ligado_no_banco_novo(sf, cfg):
    """A ordem dos PRAGMAs importa: `auto_vacuum` DEPOIS de `journal_mode=WAL`
    e silenciosamente ignorado, e o banco cresce para sempre."""
    with sf() as s:
        assert s.execute(text("pragma auto_vacuum")).scalar() == 2


def test_revisao_010_liga_o_auto_vacuum_em_banco_que_ja_existe(tmp_path):
    """O pragma de `make_engine` so pega em banco novo: o cabecalho de um banco
    que ja tem pagina nao muda sem `VACUUM`. Quem conserta o banco da VPS e a
    revisao 010, e este teste simula exatamente aquele banco."""
    from alembic import command
    from sqlalchemy import create_engine

    from app.db import make_engine
    from app.migrate import _cfg, run_migrations

    db = str(tmp_path / "legado.db")
    # engine CRU, sem os pragmas do projeto: e assim que nasce o banco que ja
    # esta em producao, com o schema da 009 e sem auto_vacuum nenhum. Roda a
    # cadeia de revisoes DE VERDADE ate "009" (e nao `init_db` + `stamp`,
    # que cria o schema de HOJE): a partir da 011 (T1.20) o schema de hoje tem
    # tabelas que a 009 ainda nao tinha, e `stamp` sem migrar de verdade
    # deixaria o `run_migrations` abaixo tentando recriá-las.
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
    """A pagina apagada tem que sair do ARQUIVO, nao so da tabela.

    `freelist_count` e a medida que importa: o `DELETE` sozinho manda a pagina
    para a lista livre e o arquivo continua do mesmo tamanho. Se a lista livre
    sobreviver a purga, o disco nunca volta e o teto continua vendo o banco
    cheio depois de uma limpeza que "funcionou".
    """
    monkeypatch.setattr(retencao, "LOTE_RETENCAO", 50)
    with sf() as s:
        busca = make_search(s)
        for _ in range(300):
            make_listing(s, busca, status="gone", first_seen_at=_velho(300),
                         last_seen_at=_velho(300), raw="x" * 4000,
                         detail_raw="y" * 4000)
        s.commit()
        paginas_antes = s.execute(text("pragma page_count")).scalar()

        retencao.aplicar_retencao(s, cfg)
        s.commit()

        paginas_depois = s.execute(text("pragma page_count")).scalar()
        livres = s.execute(text("pragma freelist_count")).scalar()
        # nada preso na lista livre: tudo que saiu voltou para o sistema
        assert livres == 0
        # e o banco encolheu de verdade, nao por uma pagina de cortesia
        assert paginas_depois < paginas_antes * 0.2


def test_faxina_apaga_silencio_velho_sem_marca(sf, cfg, monkeypatch):
    _tamanho_fixo(monkeypatch, 10 * espaco.MB)
    with sf() as s:
        busca = make_search(s)
        ls = [make_listing(s, busca) for _ in range(3)]
        s.add_all([
            Silencio(listing_id=ls[0].id, search_id=busca.id, motivo="x",
                     atualizado_em=_velho(70)),
            Silencio(listing_id=ls[1].id, search_id=busca.id, motivo="x",
                     atualizado_em=_velho(70), comentario="bom calado"),
            Silencio(listing_id=ls[2].id, search_id=busca.id, motivo="x",
                     atualizado_em=_velho(5))])
        s.commit()

        retencao.faxina_de_espaco(s, cfg)

        restantes = {x.listing_id for x in s.query(Silencio).all()}
        assert restantes == {ls[1].id, ls[2].id}
