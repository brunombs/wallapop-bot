from sqlalchemy import text

from app.db import today_madrid, utcnow
from app.models import Listing, ListingSearch, Search, Setting
from app.settings_store import get_setting, set_setting


def test_banco_abre_em_modo_wal(sf):
    with sf() as s:
        mode = s.execute(text("PRAGMA journal_mode")).scalar()
    assert mode == "wal"


def test_busca_anuncio_e_vinculo_gravados_voltam_com_os_padroes(sf):
    with sf() as s:
        search = Search(
            name="iphone 13 pro",
            url="https://es.wallapop.com/search?keywords=x",
            api_params='{"keywords": "x"}',
            chat_id="-100123",
        )
        s.add(search)
        s.flush()
        s.add(
            Listing(
                id="abc123",
                title="iPhone 13 Pro",
                price=250.0,
                web_url="https://es.wallapop.com/item/slug",
            )
        )
        s.flush()
        s.add(ListingSearch(listing_id="abc123", search_id=search.id))
        s.commit()
        sid = search.id
    with sf() as s:
        lst = s.get(Listing, "abc123")
        vinculo = s.get(ListingSearch, ("abc123", sid))
        assert vinculo is not None
        assert vinculo.first_seen_at is not None
        assert lst.status == "active"
        assert lst.reserved is False
        assert lst.first_seen_at is not None


def test_gravar_a_mesma_setting_duas_vezes_atualiza_a_linha(sf):
    with sf() as s:
        assert get_setting(s, "telegram_token") == ""
        set_setting(s, "telegram_token", "111:aaa")
        set_setting(s, "telegram_token", "222:bbb")
        s.commit()
    with sf() as s:
        assert get_setting(s, "telegram_token") == "222:bbb"
        assert s.query(Setting).count() == 1


def test_utcnow_nao_tem_fuso_e_today_madrid_devolve_data_iso():
    assert utcnow().tzinfo is None
    assert len(today_madrid()) == 10
