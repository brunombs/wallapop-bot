"""Closing a full sweep: the set-based update must match the listing-by-listing one."""

import random
from datetime import datetime, timedelta

from sqlalchemy import event, select

from app.models import Listing, ListingSearch, Search
from app.sweeps import _marca_sumidos
from tests.factories import make_listing, make_search

BASE = datetime(2030, 1, 1, 12, 0, 0)


def _coberto_antigo(session, listing_id):
    linhas = session.execute(
        select(ListingSearch.last_seen_at, Search.last_full_sweep_at)
        .join(Search, Search.id == ListingSearch.search_id)
        .where(
            ListingSearch.listing_id == listing_id,
            Search.active.is_(True),
            Search.archived.is_(False),
        )
    ).all()
    return any(varredura is None or varredura <= visto for visto, varredura in linhas)


def _marca_sumidos_antigo(session, search_id, vistos):
    vinculados = set(
        session.execute(
            select(ListingSearch.listing_id)
            .join(Listing, Listing.id == ListingSearch.listing_id)
            .where(ListingSearch.search_id == search_id, Listing.status == "active")
        ).scalars()
    )
    sumidos = 0
    for listing_id in vinculados - vistos:
        if _coberto_antigo(session, listing_id):
            continue
        session.get(Listing, listing_id).status = "gone"
        sumidos += 1
    return sumidos


def _banco_sorteado(sf, semente=7, anuncios=300):
    sorteio = random.Random(semente)
    # Few distinct times, so ties between sweep and sighting are frequent.
    horas = [BASE + timedelta(hours=h) for h in range(4)]
    horas.append(BASE + timedelta(hours=1, microseconds=1))
    with sf() as s:
        buscas = [
            make_search(
                s,
                active=i % 4 != 1,
                archived=i % 5 == 2,
                last_full_sweep_at=None if i % 6 == 3 else sorteio.choice(horas),
            ).id
            for i in range(12)
        ]
        for n in range(anuncios):
            listing = make_listing(s, id=f"a{n}", status=sorteio.choice(["active"] * 4 + ["gone"]))
            for search_id in sorteio.sample(buscas, sorteio.randint(1, 3)):
                s.add(
                    ListingSearch(
                        listing_id=listing.id,
                        search_id=search_id,
                        last_seen_at=sorteio.choice(horas),
                    )
                )
        s.commit()
    vistos = set(sorteio.sample([f"a{n}" for n in range(anuncios)], anuncios // 5))
    return buscas, vistos | {"nunca-gravado"}


def _fecha(sf, marca, search_id, vistos, carimbo):
    """Run one implementation inside a transaction that is rolled back."""
    with sf() as s:
        # Left unflushed on purpose, as in `_fecha_varredura_completa`.
        s.get(Search, search_id).last_full_sweep_at = carimbo
        total = marca(s, search_id, vistos)
        status = dict(s.execute(select(Listing.id, Listing.status)).all())
        s.rollback()
    return total, status


def test_marca_os_mesmos_sumidos_que_o_jeito_antigo(sf):
    buscas, vistos = _banco_sorteado(sf)
    marcados = 0
    for search_id in buscas:
        for carimbo in (None, BASE, BASE + timedelta(hours=2), BASE + timedelta(hours=9)):
            for ja_vistos in (set(), vistos):
                antigo = _fecha(sf, _marca_sumidos_antigo, search_id, ja_vistos, carimbo)
                assert _fecha(sf, _marca_sumidos, search_id, ja_vistos, carimbo) == antigo
                marcados += antigo[0]
    assert marcados > 100


def test_visto_agora_nao_some_com_a_busca_pausada_no_meio(sf):
    with sf() as s:
        busca = make_search(s, active=False)
        make_listing(s, busca, id="visto")
        make_listing(s, busca, id="sumido")
        assert _marca_sumidos(s, busca.id, {"visto"}) == 1
        assert s.get(Listing, "visto").status == "active"
        assert s.get(Listing, "sumido").status == "gone"


def test_objeto_ja_carregado_na_sessao_fica_em_dia(sf):
    with sf() as s:
        busca = make_search(s, last_full_sweep_at=BASE + timedelta(days=3650))
        anuncio = make_listing(s, busca, id="x")
        assert _marca_sumidos(s, busca.id, set()) == 1
        assert anuncio.status == "gone"


def test_vistos_maior_que_o_limite_de_parametros_do_sqlite(sf):
    with sf() as s:
        busca = make_search(s, active=False)
        make_listing(s, busca, id="v0")
        make_listing(s, busca, id="fora")
        assert _marca_sumidos(s, busca.id, {f"v{n}" for n in range(300_000)}) == 1
        assert s.get(Listing, "v0").status == "active"


def test_consultas_nao_crescem_com_os_anuncios(sf):
    def comandos(anuncios):
        with sf() as s:
            busca = make_search(s, last_full_sweep_at=BASE + timedelta(days=3650))
            for _ in range(anuncios):
                make_listing(s, busca)
            s.commit()
            feitos = []
            engine = s.get_bind()

            def conta(*a):
                feitos.append(a[2])

            event.listen(engine, "before_cursor_execute", conta)
            assert _marca_sumidos(s, busca.id, set()) == anuncios
            s.commit()
            event.remove(engine, "before_cursor_execute", conta)
        return len(feitos)

    assert comandos(3) == comandos(60)
