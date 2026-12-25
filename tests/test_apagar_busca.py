"""Deleting a search for good: what is only its own goes, what another search uses stays."""

import json
from pathlib import Path

import pytest
from sqlalchemy import delete, event, select

from app import apagar_busca as modulo
from app.apagar_busca import apagar_busca
from app.api import rotas_arquivo
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
    Seller,
    Silencio,
)
from app.settings_store import set_setting
from tests.factories import make_listing, make_search


def _cenario(s):
    """PS5 with a local version; iPhone sharing a listing with the PS5."""
    ps5 = make_search(s, name="PS5 Slim", telegram_topic_id=7)
    local = make_search(s, name="PS5 Slim · Madrid", origem_id=ps5.id, telegram_topic_id=7)
    iphone = make_search(s, name="iPhone")
    s.add_all([Seller(id="v_ps5"), Seller(id="v_compartilhado")])
    so_ps5 = make_listing(s, ps5, title="PS5", seller_id="v_ps5")
    so_local = make_listing(s, local, title="PS5 local", seller_id="v_compartilhado")
    dividido = make_listing(s, ps5, title="anuncio nas duas")
    s.add(ListingSearch(listing_id=dividido.id, search_id=iphone.id))
    do_iphone = make_listing(s, iphone, seller_id="v_compartilhado")
    for anuncio in (so_ps5, so_local, dividido, do_iphone):
        s.add(Analysis(listing_id=anuncio.id, trigger="new"))
        s.add(PricePoint(listing_id=anuncio.id, price=100.0))
    s.flush()
    s.add_all(
        [
            Notification(
                listing_id=so_ps5.id, search_id=ps5.id, chat_id="-1", reason="new", text="x"
            ),
            Notification(
                listing_id=dividido.id, search_id=ps5.id, chat_id="-1", reason="new", text="x"
            ),
            Notification(
                listing_id=dividido.id, search_id=iphone.id, chat_id="-1", reason="new", text="x"
            ),
        ]
    )
    s.commit()
    return ps5.id, iphone.id, dividido.id, do_iphone.id


def test_apaga_busca_familia_e_o_que_e_so_dela(sf):
    with sf() as s:
        ps5, iphone, dividido, do_iphone = _cenario(s)
        r = apagar_busca(s, ps5)

        assert (r.buscas, r.anuncios, r.vendedores) == (2, 2, 1)
        assert [b.id for b in s.query(Search).all()] == [iphone]
        # the shared listing stays and only loses its link to the PS5
        assert {a.id for a in s.query(Listing).all()} == {dividido, do_iphone}
        assert {(v.listing_id, v.search_id) for v in s.query(ListingSearch).all()} == {
            (dividido, iphone),
            (do_iphone, iphone),
        }
        assert {a.listing_id for a in s.query(Analysis).all()} == {dividido, do_iphone}
        assert s.query(PricePoint).count() == 2
        # only the iPhone notice is left
        assert [(n.listing_id, n.search_id) for n in s.query(Notification).all()] == [
            (dividido, iphone)
        ]
        # a seller with a listing from another search stays
        assert [v.id for v in s.query(Seller).all()] == ["v_compartilhado"]


def test_busca_inexistente_devolve_none(sf):
    with sf() as s:
        assert apagar_busca(s, 999) is None


def test_rota_apaga_e_encerra_o_topico(web, monkeypatch):
    client, app = web
    chamadas = []
    monkeypatch.setattr(
        rotas_arquivo, "fechar_topico", lambda *a, **k: chamadas.append((a, k)) or True
    )
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "tok")
        set_setting(s, "telegram_chat_id", "-100999")
        ps5, iphone, _, _ = _cenario(s)
        s.query(Search).filter(Search.id != iphone).update({"chat_id": ""})
        s.commit()

    resp = client.post(f"/searches/{ps5}/apagar", follow_redirects=False)

    assert resp.status_code == 303
    assert "apagada" in resp.headers["location"]
    # a sibling in the same topic does not hold the closing; it closes once
    assert chamadas == [(("tok", "-100999", 7), {"apagar": True})]
    with app.state.sf() as s:
        assert [b.id for b in s.query(Search).all()] == [iphone]


def test_pagina_mostra_o_botao_apagar(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s, name="PS5 Slim")
        s.commit()
    assert f"/searches/{busca.id}/apagar" in client.get("/searches").text


def test_apagar_busca_leva_os_silencios(sf):
    with sf() as s:
        ps5, iphone, dividido, do_iphone = _cenario(s)
        exclusivo = s.query(ListingSearch).filter_by(search_id=ps5).first()
        s.add_all(
            [
                Silencio(listing_id=dividido, search_id=ps5, motivo="x"),
                Silencio(listing_id=do_iphone, search_id=iphone, motivo="x"),
                Silencio(listing_id=exclusivo.listing_id, search_id=ps5, motivo="x"),
            ]
        )
        s.commit()

        assert apagar_busca(s, ps5) is not None

        # only the remaining search's silence is left
        assert [(x.listing_id, x.search_id) for x in s.query(Silencio).all()] == [
            (do_iphone, iphone)
        ]


def test_apagar_busca_arquiva_comentarios_antes_de_apagar(sf, cfg):
    with sf() as s:
        ps5, iphone, dividido, do_iphone = _cenario(s)
        alerta = s.query(Notification).filter_by(listing_id=dividido, search_id=ps5).one()
        alerta.status = "sent"
        alerta.comentario = "alerta certeiro"
        s.add(
            Silencio(
                listing_id=dividido,
                search_id=ps5,
                motivo="tela",
                devia_avisar=True,
                comentario="devia ter avisado",
            )
        )
        # no comment or mark: no need to archive
        s.add(Silencio(listing_id=do_iphone, search_id=ps5, motivo="outro"))
        s.commit()

        r = apagar_busca(s, ps5)

    arquivos = list(
        (Path(cfg.db_path).parent / "comentarios-arquivados").glob(f"busca-{ps5}-*.json")
    )
    assert len(arquivos) == 1 and r.arquivo == str(arquivos[0])
    dados = json.loads(arquivos[0].read_text())
    assert [a["comentario"] for a in dados["enviados"]] == ["alerta certeiro"]
    assert [c["comentario"] for c in dados["calados_marcados"]] == ["devia ter avisado"]
    assert dados["calados_marcados"][0]["devia_avisar"] is True
    assert dados["buscas"][0]["id"] == ps5


def test_apagar_busca_sem_comentarios_nao_cria_arquivo(sf, cfg):
    with sf() as s:
        ps5, *_ = _cenario(s)
        r = apagar_busca(s, ps5)
    assert r.arquivo is None
    assert not (Path(cfg.db_path).parent / "comentarios-arquivados").exists()


def _apagar_por_lote(session, vendedores):
    """The previous implementation: one `listings` read per batch of sellers."""
    orfaos = []
    for lote in modulo._em_lotes(vendedores):
        ainda_usados = set(
            session.execute(select(Listing.seller_id).where(Listing.seller_id.in_(lote)))
            .scalars()
            .all()
        )
        orfaos.extend(v for v in lote if v not in ainda_usados)
    apagados = 0
    for lote in modulo._em_lotes(orfaos):
        apagados += session.execute(delete(Seller).where(Seller.id.in_(lote))).rowcount
    return apagados


def _ids_de_vendedores(session) -> set:
    return set(session.scalars(select(Seller.id)).all())


def test_vendedores_apagados_sao_os_mesmos_da_leitura_por_lote(sf, monkeypatch):
    so_da_busca = {f"so{i:04d}" for i in range(1200)}
    mantidos = {"compartilhado", "do_anuncio_dividido", "so_da_outra", "orfao_de_antes"}
    resultados = {}
    novo = modulo._apagar_vendedores_orfaos

    def comparar(session, vendedores):
        antes = _ids_de_vendedores(session)
        ensaio = session.begin_nested()
        resultados["antigo"] = (
            _apagar_por_lote(session, vendedores),
            _ids_de_vendedores(session),
        )
        ensaio.rollback()
        assert _ids_de_vendedores(session) == antes
        resultados["novo"] = (novo(session, vendedores), _ids_de_vendedores(session))
        return resultados["novo"][0]

    monkeypatch.setattr(modulo, "_apagar_vendedores_orfaos", comparar)
    with sf() as s:
        busca = make_search(s, name="apagada")
        outra = make_search(s, name="fica")
        s.add_all(Seller(id=v) for v in so_da_busca | mantidos)
        for v in sorted(so_da_busca):
            make_listing(s, busca, seller_id=v)
        make_listing(s, busca, seller_id="compartilhado")
        make_listing(s, busca, seller_id=None)
        make_listing(s, outra, seller_id="compartilhado")
        make_listing(s, outra, seller_id="so_da_outra")
        make_listing(s, outra, seller_id=None)
        dividido = make_listing(s, busca, seller_id="do_anuncio_dividido")
        s.add(ListingSearch(listing_id=dividido.id, search_id=outra.id))
        s.commit()

        r = apagar_busca(s, busca.id)

        assert resultados["novo"] == resultados["antigo"] == (len(so_da_busca), mantidos)
        assert r.vendedores == len(so_da_busca)
        assert _ids_de_vendedores(s) == mantidos


@pytest.mark.parametrize("quantos", [0, 10, 1200])
def test_limpeza_de_vendedores_le_os_anuncios_uma_vez_so(sf, quantos):
    vendedores = [f"v{i:04d}" for i in range(quantos)]
    consultas = []

    def anotar(conn, cursor, sql, *resto):
        if sql.startswith("SELECT"):
            consultas.append(sql)

    with sf() as s:
        s.add_all(Seller(id=v) for v in vendedores)
        s.commit()
        event.listen(s.get_bind(), "before_cursor_execute", anotar)

        assert modulo._apagar_vendedores_orfaos(s, vendedores) == quantos

    assert len(consultas) == (1 if quantos else 0)


def test_falha_no_meio_nao_apaga_nada(sf, monkeypatch):
    def tudo(s):
        modelos = (Search, Listing, Seller, Analysis, PricePoint, Notification)
        linhas = {m.__name__: {x.id for x in s.query(m).all()} for m in modelos}
        linhas["vinculos"] = {(v.listing_id, v.search_id) for v in s.query(ListingSearch).all()}
        return linhas

    limpar = modulo._apagar_vendedores_orfaos

    def falhar_depois(session, vendedores):
        assert limpar(session, vendedores) == 1
        raise RuntimeError("falha no meio")

    monkeypatch.setattr(modulo, "_apagar_vendedores_orfaos", falhar_depois)
    with sf() as s:
        ps5, *_ = _cenario(s)
        antes = tudo(s)
    with sf() as s, pytest.raises(RuntimeError):
        apagar_busca(s, ps5)
    with sf() as s:
        assert tudo(s) == antes
