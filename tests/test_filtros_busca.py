"""Per-search declarative filters, structured AI fields and natural-language translator."""

from __future__ import annotations

import json

from app.ai.analyze import motivo_do_silencio
from app.ai.portao import (
    MOTIVO_BATERIA_BAIXA,
    MOTIVO_BATERIA_TROCADA,
    MOTIVO_CONTATO_EXTERNO,
    MOTIVO_IDIOMA_ESTRANGEIRO,
    MOTIVO_LIXO,
    MOTIVO_TELA,
    MOTIVO_TRASEIRA_BLOQUEADA,
    explica_alvo,
)
from app.filtros_busca import filtros_efetivos, serializar_filtros, traduzir_texto
from app.models import Analysis, Listing, Search, Seller
from app.silencios import MOTIVO_PROFISSIONAL
from tests.conftest import token_csrf
from tests.factories import make_listing, make_search
from tests.fakes import FakePool


def _cenario(
    *,
    perfil="iphone",
    preco=450.0,
    teto=500,
    descricao="",
    extracted=None,
    filtros=None,
):
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=70,
        teto_eur=teto,
        margem_pct=15,
        profile_key=perfil,
        filtros=serializar_filtros(filtros, perfil) if filtros else "",
    )
    listing = Listing(id="x1", title="iPhone 15 Pro Max", description=descricao, price=preco)
    analysis = Analysis(
        listing_id="x1",
        trigger="new",
        score=85,
        profile_key=perfil,
        variant_key="iphone_15_pro_max_256",
        extracted=json.dumps(extracted or {}),
    )
    return search, listing, analysis


def test_ia_estruturada_barra_tela_danificada_mesmo_sem_regex():
    cenario = _cenario(descricao="Impecavel", extracted={"tela": "danificada"})
    assert explica_alvo(*cenario) == (False, MOTIVO_TELA)


def test_tela_trocada_na_apple_passa_quando_comprovada_no_texto():
    comprovada = _cenario(
        descricao="Pantalla cambiada en Apple Store con factura",
        extracted={"tela": "trocada_apple"},
    )
    assert explica_alvo(*comprovada)[0] is True

    sem_prova = _cenario(descricao="Pantalla cambiada", extracted={"tela": "trocada_apple"})
    assert explica_alvo(*sem_prova) == (False, MOTIVO_TELA)


def test_desligar_filtro_de_tela_na_busca_deixa_passar():
    cenario = _cenario(
        descricao="Pantalla rota",
        extracted={"tela": "danificada"},
        filtros={"bloquear_tela": False},
    )
    assert explica_alvo(*cenario)[0] is True


def test_bloquear_traseira_na_busca_cala_em_vez_de_baixar_teto():
    cenario = _cenario(
        preco=400.0,
        teto=500,
        descricao="Parte trasera rota",
        filtros={"bloquear_traseira": True},
    )
    assert explica_alvo(*cenario) == (False, MOTIVO_TRASEIRA_BLOQUEADA)


def test_bateria_minima_cala_abaixo_e_passa_quando_omitida():
    baixo = _cenario(
        extracted={"battery_health_pct": 79},
        filtros={"bateria_min_pct": 82},
    )
    assert explica_alvo(*baixo) == (False, MOTIVO_BATERIA_BAIXA)

    ok = _cenario(
        extracted={"battery_health_pct": 85},
        filtros={"bateria_min_pct": 82},
    )
    assert explica_alvo(*ok)[0] is True

    omitida = _cenario(extracted={}, filtros={"bateria_min_pct": 82})
    assert explica_alvo(*omitida)[0] is True


def test_bloquear_bateria_trocada_pega_ia_e_texto():
    por_ia = _cenario(
        extracted={"bateria_trocada": True},
        filtros={"bloquear_bateria_trocada": True},
    )
    assert explica_alvo(*por_ia) == (False, MOTIVO_BATERIA_TROCADA)

    por_texto = _cenario(
        descricao="Bateria nueva compatible 100%",
        filtros={"bloquear_bateria_trocada": True},
    )
    assert explica_alvo(*por_texto) == (False, MOTIVO_BATERIA_TROCADA)


def test_solo_esim_nao_e_bloqueado():
    cenario = _cenario(descricao="iPhone 15 Pro Max 256GB SOLO ESIM americano libre")
    assert explica_alvo(*cenario)[0] is True


def test_ia_estruturada_barra_pecas_contato_e_idioma():
    assert explica_alvo(*_cenario(extracted={"para_pecas": True})) == (False, MOTIVO_LIXO)
    assert explica_alvo(*_cenario(extracted={"contato_externo": True})) == (
        False,
        MOTIVO_CONTATO_EXTERNO,
    )
    assert explica_alvo(*_cenario(extracted={"idioma": "it"})) == (
        False,
        MOTIVO_IDIOMA_ESTRANGEIRO,
    )
    # Catalan, Galician and English listings in Spain must not be muted.
    for idioma in ("ca", "gl", "en", "es"):
        assert explica_alvo(*_cenario(extracted={"idioma": idioma}))[0] is True


def test_lixo_nao_marca_contato_nem_idioma_para_nao_sujar_mediana():
    from app.lixo import motivo_do_anuncio

    assert motivo_do_anuncio("iPhone 15", "Escribeme por WhatsApp 612 345 678", "iphone") is None
    assert (
        motivo_do_anuncio(
            "iPhone 15",
            "Condizioni perfette garanzia apple scatola e caricabatterie",
            "iphone",
        )
        is None
    )


def test_bloquear_profissional_cala_loja_no_funil(sf):
    with sf() as s:
        search = make_search(
            s,
            profile_key="iphone",
            filtros=serializar_filtros({"bloquear_profissional": True}, "iphone"),
        )
        listing = make_listing(s, search, price=300.0, seller_id="loja-1")
        s.add(Seller(id="loja-1", situacao="ok", tipo="professional"))
        analysis = Analysis(
            listing_id=listing.id,
            trigger="new",
            status="done",
            profile_key="iphone",
            score=90,
            extracted="{}",
        )
        s.add(analysis)
        s.commit()
        assert motivo_do_silencio(s, listing, search, analysis) == MOTIVO_PROFISSIONAL


def test_traduzir_texto_filtra_somente_chaves_do_perfil():
    pool = FakePool(
        [
            {
                "bloquear_traseira": True,
                "bateria_min_pct": 82,
                "bloquear_profissional": True,
                "bloquear_teclado": True,  # ignored: macbook-only
                "chave_inventada": True,
            }
        ]
    )
    res = traduzir_texto(pool, "iphone", "sem traseira quebrada, bateria >= 82%, sem loja")
    assert res == {
        "bloquear_traseira": True,
        "bateria_min_pct": 82,
        "bloquear_profissional": True,
    }


def test_painel_salva_filtros_e_traduz_com_ia(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s, name="iPhone 15", profile_key="iphone")
        search_id = busca.id
        s.commit()

    csrf = token_csrf(client, "/searches")
    resp = client.post(
        f"/searches/{search_id}/update",
        data={
            "csrf_token": csrf,
            "name": "iPhone 15",
            "chat_id": "",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "iphone",
            "filtros_enviados": "1",
            "filtro_bloquear_tela": "1",
            "filtro_bloquear_traseira": "1",
            "filtro_bloquear_camera_face_id": "1",
            "filtro_bloquear_bloqueio_apple": "1",
            "filtro_bloquear_bateria_trocada": "1",
            "filtro_bateria_min_pct": "85",
            "filtro_bloquear_contato_externo": "1",
            "filtro_bloquear_outro_idioma": "1",
            "filtro_bloquear_profissional": "1",
        },
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    with app.state.sf() as s:
        atualizada = s.get(Search, search_id)
        ef = filtros_efetivos(atualizada)
        assert ef["bloquear_traseira"] is True
        assert ef["bloquear_bateria_trocada"] is True
        assert ef["bateria_min_pct"] == 85
        assert ef["bloquear_profissional"] is True

    app.state.ia_pool_fn = lambda: FakePool([{"bateria_min_pct": 82, "bloquear_traseira": True}])
    tr = client.post(
        "/searches/traduzir-filtros",
        data={
            "csrf_token": csrf,
            "profile_key": "iphone",
            "texto": "bateria minima 82% e sem traseira trincada",
        },
        headers={"Accept": "application/json"},
    )
    assert tr.status_code == 200
    dados = tr.json()
    assert dados["ok"] is True
    assert dados["filtros"] == {"bateria_min_pct": 82, "bloquear_traseira": True}


def test_modelos_por_perfil_casam_variantes_sem_vazar_modelos_vizinhos():
    from app.ai.portao import casa_variante
    from app.filtros_busca import MODELOS_POR_PERFIL

    iphone_padroes = dict(MODELOS_POR_PERFIL["iphone"])
    assert "iphone_15_pro_[0-9]*" in iphone_padroes
    assert "iphone_15_pro_max*" in iphone_padroes
    assert casa_variante("iphone_15_pro_[0-9]*", "iphone_15_pro_256", None) is True
    assert casa_variante("iphone_15_pro_[0-9]*", "iphone_15_pro_max_256", None) is False
    assert casa_variante("iphone_15_pro_max*", "iphone_15_pro_max_256", None) is True
    assert casa_variante("iphone_15_[0-9]*", "iphone_15_256", None) is True
    assert casa_variante("iphone_15_[0-9]*", "iphone_15_pro_256", None) is False
