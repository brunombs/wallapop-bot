"""Per-profile health (`app/products/saude.py`), shown in the Status tab."""

from app.models import Analysis
from app.products.saude import LIMIAR_PERFIL_MUDO, saude
from tests.factories import make_listing, make_search


def _analise(s, listing, **kw):
    defaults = dict(listing_id=listing.id, trigger="new", status="done")
    defaults.update(kw)
    a = Analysis(**defaults)
    s.add(a)
    return a


def test_saude_conta_coletados_analisados_com_chave_e_referencia(sf):
    with sf() as s:
        busca = make_search(s, profile_key="iphone")
        l1 = make_listing(s, search=busca)
        l2 = make_listing(s, search=busca)
        l3 = make_listing(s, search=busca)
        _analise(
            s,
            l1,
            profile_key="iphone",
            status="done",
            variant_key="iphone_13_pro_128",
            ref_price=500.0,
        )
        _analise(s, l2, profile_key="iphone", status="done", fallback_key="iphone_13")
        _analise(s, l3, profile_key="iphone", status="pending")
        s.commit()
        item = saude(s)["iphone"]

    assert item["coletados"] == 3
    assert item["analisados"] == 2  # only "done" counts
    assert item["com_chave"] == 2
    assert item["com_referencia"] == 1
    assert item["mudo"] is False


def test_saude_conta_os_cortados_pelo_titulo(sf):
    from app.products.base import VEREDITO_SEM_PALAVRA

    with sf() as s:
        busca = make_search(s, profile_key="iphone")
        _analise(
            s,
            make_listing(s, search=busca),
            profile_key="iphone",
            status="skipped",
            verdict=VEREDITO_SEM_PALAVRA,
        )
        _analise(s, make_listing(s, search=busca), profile_key="iphone", status="done")
        s.commit()
        assert saude(s)["iphone"]["sem_palavra"] == 1


def test_saude_perfil_sem_nada_ainda_nao_aparece(sf):
    with sf() as s:
        assert saude(s) == {}


def test_perfil_mudo_dispara_o_selo(sf):
    with sf() as s:
        busca = make_search(s, profile_key="rayban")
        for _ in range(LIMIAR_PERFIL_MUDO):
            listing = make_listing(s, search=busca)
            _analise(s, listing, profile_key="rayban", status="done")
        s.commit()
        item = saude(s)["rayban"]

    assert item["analisados"] == LIMIAR_PERFIL_MUDO
    assert item["com_chave"] == 0
    assert item["mudo"] is True


def test_perfil_com_uma_chave_nao_dispara_o_selo_mesmo_com_volume(sf):
    with sf() as s:
        busca = make_search(s, profile_key="rayban")
        for i in range(LIMIAR_PERFIL_MUDO):
            listing = make_listing(s, search=busca)
            chave = "rayban_meta" if i == 0 else None
            _analise(s, listing, profile_key="rayban", status="done", variant_key=chave)
        s.commit()
        item = saude(s)["rayban"]

    assert item["analisados"] == LIMIAR_PERFIL_MUDO
    assert item["com_chave"] == 1
    assert item["mudo"] is False


def test_perfil_abaixo_do_limiar_nao_dispara_o_selo(sf):
    with sf() as s:
        busca = make_search(s, profile_key="rayban")
        for _ in range(LIMIAR_PERFIL_MUDO - 1):
            listing = make_listing(s, search=busca)
            _analise(s, listing, profile_key="rayban", status="done")
        s.commit()
        item = saude(s)["rayban"]

    assert item["mudo"] is False
