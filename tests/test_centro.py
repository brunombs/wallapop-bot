"""Where distances are measured from: the search's city, else the instance's."""

import json

import pytest

from app.centro import centro_efetivo
from app.models import Notification
from app.settings_store import set_setting
from app.telegram import enqueue_alert
from tests.factories import make_listing, make_search, make_unsaved_analysis

BILBAO = ("43.2630", "-2.9350")
PERTO_DE_BILBAO = {"lat": 43.35, "lon": -2.9350}  # about 10 km north


def _instancia(s, nome="Bilbao (Bizkaia)", ponto=BILBAO):
    set_setting(s, "centro_nome", nome)
    set_setting(s, "center_lat", ponto[0])
    set_setting(s, "center_lon", ponto[1])


def test_sem_nada_configurado_vale_madrid_sem_ser_definido(sf):
    with sf() as s:
        centro = centro_efetivo(s, make_search(s))
    assert (centro.nome, centro.lat, centro.lon) == ("Madrid", 40.4168, -3.7038)
    assert centro.definido is False


def test_cidade_da_instancia_mostra_so_o_nome(sf):
    with sf() as s:
        _instancia(s)
        centro = centro_efetivo(s, make_search(s))
    assert (centro.nome, centro.lat, centro.definido) == ("Bilbao", 43.263, True)


def test_coordenadas_sem_nome_continuam_valendo(sf):
    """Installations that only saved latitude and longitude keep their distances."""
    with sf() as s:
        _instancia(s, nome="")
        centro = centro_efetivo(s, make_search(s))
    assert (centro.nome, centro.lat, centro.lon) == ("", 43.263, -2.935)


def test_cidade_da_busca_vence_a_da_instancia(sf):
    with sf() as s:
        _instancia(s)
        busca = make_search(s, centro_nome="Cádiz (Cádiz)", centro_lat=36.53, centro_lon=-6.29)
        centro = centro_efetivo(s, busca)
    assert (centro.nome, centro.lat, centro.lon) == ("Cádiz", 36.53, -6.29)


@pytest.mark.parametrize(
    "nome, trecho", [("Bilbao (Bizkaia)", "10 km de Bilbao"), ("", "10 km do centro")]
)
def test_aviso_das_regras_mede_a_partir_do_centro_configurado(sf, nome, trecho):
    with sf() as s:
        _instancia(s, nome=nome)
        busca = make_search(s, regras="carro_proprio")
        anuncio = make_listing(s, busca, attrs=json.dumps(PERTO_DE_BILBAO))
        enqueue_alert(s, anuncio, make_unsaved_analysis(anuncio), "new", busca)
        s.flush()
        texto = s.query(Notification).one().text
    assert f"{trecho} +15" in texto
