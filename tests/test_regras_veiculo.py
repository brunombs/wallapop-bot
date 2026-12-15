"""Vehicle search rules: listing facts, points, vetoes and alerts.

Phrases are real, including false positives a naive regex would catch.
"""

import json
import sqlite3

import pytest
from alembic import command

from app import veiculo_fatos as f
from app.ai.analyze import process_pending
from app.ai.extract import build_extraction_prompt
from app.ai.portao import MOTIVO_DESCARTADO, explica_alvo
from app.centro import Centro
from app.db import make_engine
from app.migrate import _cfg, run_migrations
from app.models import Analysis, Listing, Search
from app.preferencias import avaliar, distancia_km
from app.products import get_profile
from app.sweeps import apply_detail, upsert_listing
from app.telegram import render_alert
from app.wallapop.client import atributos_de_veiculo, normalize_detail, normalize_search_item
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, item

MADRI = (40.4168, -3.7038)
CENTRO = Centro("Madrid", *MADRI)
PERTO = (MADRI[0] - 0.09, MADRI[1])  # 10 km south
SEVILHA = (37.3891, -5.9845)  # about 390 km away
LAS_PALMAS = (28.1235, -15.4363)
CORUNHA = (43.3623, -8.4115)


@pytest.mark.parametrize(
    "texto, fato",
    [
        ("coche importado de belgica se vende con papeles", f.IMPORTADO),
        ("vehiculo de importacion proveniente de Belgica", f.IMPORTADO),
        ("Coche inglés, matriculado en españa", f.VOLANTE_DIREITA),
        ("BMW con volante a la derecha", f.VOLANTE_DIREITA),
        ("version RHD en perfecto estado", f.VOLANTE_DIREITA),
        ("pendiente de matricular", f.SEM_MATRICULA),
        ("matrícula extranjera, el coche esta en mal estado", f.SEM_MATRICULA),
        ("se vende, el motor roto de ahi el precio", f.MOTOR_QUEBRADO),
        ("el coche no arranca", f.MOTOR_QUEBRADO),
        ("vendo para reparar motor", f.MOTOR_QUEBRADO),
        # "bloqueado" engine
        ("Motor bloqueado especialmente para mecanico", f.MOTOR_QUEBRADO),
        ("se vende con el motor gripado", f.MOTOR_QUEBRADO),
        ("motor reventado, el resto bien", f.MOTOR_QUEBRADO),
        ("tiene el motor clavado", f.MOTOR_QUEBRADO),
        (
            "Motor bloqueado especialmente para mecanico o persona que lo quiera arreglar.",
            f.PARA_CONSERTO,
        ),
        ("ideal para mecanicos, tiene un ruido", f.PARA_CONSERTO),
        ("para quien lo quiera reparar", f.PARA_CONSERTO),
        ("el coche tiene matrícula neerlandesa", f.SEM_MATRICULA),
        ("embrague nuevo con factura original", f.EMBREAGEM),
        ("embrague + bimasa recien hechos", f.EMBREAGEM),
        ("recien cambiado embrague", f.EMBREAGEM),
        ("kit embrague y bimasa recien hecho", f.EMBREAGEM),
        ("cadena de distribucion hecha", f.CORRENTE),
        ("cadena cambiada 150.000km", f.CORRENTE),
        ("distribucion y filtro recien cambiado", f.CORRENTE),
        ("sustitucion de la cadena de distribucion", f.CORRENTE),
        ("todo demostrable con facturas", f.FACTURA),
        ("los cuatro neumaticos son nuevos", f.PNEUS),
        ("4 ruedas nuevas michelin", f.PNEUS),
        ("ruedas recien puestas de cuatro estaciones", f.PNEUS),
        ("itv recien pasada (hace un mes)", f.ITV_RECENTE),
        ("itv en vigor hasta 08/27", f.ITV_EM_VIGOR),
        ("itv hasta diciembre del 2027", f.ITV_EM_VIGOR),
        ("itv pendiente", f.ITV_PENDENTE),
        ("falta pasar la itv", f.ITV_PENDENTE),
        ("se vende sin itv", f.ITV_PENDENTE),
        ("bmw 116d 3 puertas", f.TRES_PORTAS),
        ("bmw m140i 3p manual", f.TRES_PORTAS),
    ],
)
def test_frase_real_vira_fato(texto, fato):
    assert fato in f.fatos("BMW Serie 1", texto)


@pytest.mark.parametrize(
    "texto, fato",
    [
        ("vehiculo nacional (no importado)", f.IMPORTADO),
        ("venta e importacion de vehiculos en Vila-seca", f.IMPORTADO),
        ("hablamos español, ingles y frances", f.VOLANTE_DIREITA),
        ("lexus, infiniti,nissan,gtr,350z,370z,rhd", f.VOLANTE_DIREITA),
        ("se cambio el motor, lo compre con motor roto", f.MOTOR_QUEBRADO),
        ("motor con cadena de distribucion", f.CORRENTE),
        ("solucionado problemas de cadena de generaciones anteriores", f.CORRENTE),
        ("distribucion por cadena (sin mantenimiento)", f.CORRENTE),
        ("motor y embrague funcionando perfectamente", f.EMBREAGEM),
        ("embrague en buen estado, neumaticos nuevos", f.EMBREAGEM),
        ("necesita cambiar el embrague", f.EMBREAGEM),
        ("precio sin factura", f.FACTURA),
        ("neumaticos al 80%", f.PNEUS),
        ("ruedas seminuevas", f.PNEUS),
        ("neumaticos practicamente nuevos", f.PNEUS),
        ("sin necesidad de mantenimiento ni pasar la itv proximamente", f.ITV_PENDENTE),
        ("bmw 5 puertas", f.TRES_PORTAS),
        ("revisado por mi mecanico de confianza", f.PARA_CONSERTO),
        ("mantenimiento siempre en mecanico oficial", f.PARA_CONSERTO),
        ("puede verlo su mecanico antes de comprar", f.PARA_CONSERTO),
        ("no es para mecanicos, esta perfecto", f.PARA_CONSERTO),
        ("cierre centralizado y bloqueo de motor con llave", f.MOTOR_QUEBRADO),
    ],
)
def test_frase_parecida_nao_vira_fato(texto, fato):
    assert fato not in f.fatos("BMW Serie 1", texto)


def test_silencio_nao_afirma_nada():
    assert f.fatos("BMW Serie 1 2013", "Coche muy cuidado.") == set()


@pytest.mark.parametrize(
    "texto, portas, tres",
    [
        ("BMW Serie 1", 3, True),
        ("BMW Serie 1", 5, False),
        ("BMW Serie 1", None, False),
        # field and text disagree: when in doubt, keep it
        ("BMW 3 puertas", 5, False),
        ("BMW 5 puertas", 3, False),
    ],
)
def test_tres_portas_so_sem_contradicao(texto, portas, tres):
    assert (f.TRES_PORTAS in f.fatos(texto, "", portas=portas)) is tres


def test_trecho_da_ia_so_vale_se_existe_no_texto_e_fala_do_assunto():
    texto = "Le acabo de poner el embrague, va perfecto. Hablo ingles."
    assert f.EMBREAGEM not in f.fatos("BMW", texto)
    aceito = {"trecho_embreagem_trocada": "acabo de poner el embrague"}
    assert f.EMBREAGEM in f.fatos("BMW", texto, aceito)
    inventado = {"trecho_embreagem_trocada": "embrague nuevo de fabrica"}
    assert f.EMBREAGEM not in f.fatos("BMW", texto, inventado)
    fora_do_assunto = {"trecho_volante_direita": "Hablo ingles"}
    assert f.VOLANTE_DIREITA not in f.fatos("BMW", texto, fora_do_assunto)


def test_trecho_da_ia_negado_nao_vale():
    dados = {"trecho_importado": "importado"}
    assert f.IMPORTADO not in f.fatos("BMW", "coche no importado", dados)


def test_itv_tem_um_estado_so_e_o_pior_vence():
    achados = f.fatos("BMW", "itv pasada en 2024, ahora itv caducada")
    assert f.ITV_PENDENTE in achados
    assert f.ITV_EM_VIGOR not in achados


def _carro(texto="", attrs=None, regras="carro_proprio", **busca):
    search = Search(
        regras=regras, min_score=70, margem_pct=9, teto_eur=6000, variantes_permitidas=""
    )
    for chave, valor in busca.items():
        setattr(search, chave, valor)
    listing = Listing(
        id="x",
        title="BMW Serie 1 2013",
        description=texto,
        price=5900.0,
        attrs=json.dumps(attrs or {}),
    )
    analysis = Analysis(score=60, extracted="{}", discount_pct=0.2)
    return search, listing, analysis


def _em(lugar, **extra):
    return {"lat": lugar[0], "lon": lugar[1], **extra}


def test_bonus_somam_ate_o_teto_e_o_km_desconta_por_fora():
    texto = (
        "embrague nuevo. cadena de distribucion cambiada. factura. "
        "itv recien pasada. neumaticos nuevos"
    )
    av = avaliar(*_carro(texto, {"km": 260_000}))
    # 8 + 8 + 5 + 6 + 4 = 31, capped at 20; minus 10 for mileage
    assert av.ajuste == 10
    assert av.nota(60) == 70


@pytest.mark.parametrize(
    "km, ajuste",
    [
        (200_000, 0),
        (200_001, -5),
        (250_000, -5),
        (250_001, -10),
        (None, 0),
    ],
)
def test_km_alto_desconta_pontos_por_faixa(km, ajuste):
    assert avaliar(*_carro(attrs={"km": km})).ajuste == ajuste


@pytest.mark.parametrize(
    "lugar, ajuste",
    [
        (PERTO, 15),
        (SEVILHA, 0),
        (LAS_PALMAS, -12),
    ],
)
def test_distancia_ate_a_origem_muda_a_nota(lugar, ajuste):
    assert avaliar(*_carro(attrs=_em(lugar)), CENTRO).ajuste == ajuste


def test_haversine_confere_com_distancia_conhecida():
    assert 500 < distancia_km(MADRI, CORUNHA) < 520


def test_sem_nota_ou_sucata_o_ajuste_nao_inventa_nota():
    av = avaliar(*_carro(attrs=_em(PERTO)), CENTRO)
    assert av.nota(None) is None
    assert av.nota(0) == 0
    assert av.nota(95) == 100


def test_busca_sem_regras_nao_muda_nada():
    search, listing, analysis = _carro("coche ingles, 3 puertas", regras="")
    assert avaliar(search, listing, analysis) is None
    assert explica_alvo(search, listing, analysis)[0] is True


def test_veto_cala_mesmo_abaixo_do_teto():
    search, listing, analysis = _carro("Coche inglés, matriculado en España")
    assert explica_alvo(search, listing, analysis) == (False, MOTIVO_DESCARTADO)


def test_bmw_de_motor_bloqueado_nao_alerta():
    """A seized engine must not alert, even with no score."""
    search, listing, analysis = _carro(
        "Leer antes!!! Bmw serie 1 el 120d \nEsta bastante bien cuidado y "
        "mantenido\nMotor bloqueado especialmente para mecanico o persona que "
        "lo quiera arreglar."
    )
    listing.price, analysis.score = 4000.0, None
    assert explica_alvo(search, listing, analysis) == (False, MOTIVO_DESCARTADO)
    assert avaliar(search, listing, analysis).vetos == (
        "motor não funciona",
        "vendido para mecânico ou conserto",
    )


def test_longe_e_abaixo_do_teto_ainda_alerta():
    assert explica_alvo(*_carro(attrs=_em(LAS_PALMAS, km=300_000)), CENTRO)[0] is True


def test_na_banda_a_nota_da_busca_decide():
    search, listing, analysis = _carro(attrs=_em(PERTO))
    listing.price, analysis.discount_pct = 6500.0, -0.05
    assert explica_alvo(search, listing, analysis, CENTRO)[0] is True  # 60 + 15
    listing.attrs = "{}"
    assert explica_alvo(search, listing, analysis, CENTRO)[0] is False


def test_alerta_mostra_a_conta_da_nota_km_e_distancia():
    search, listing, analysis = _carro("embrague nuevo", _em(PERTO, km=210_000))
    analysis.condition, analysis.verdict = "bom", ""
    listing.views, listing.favorites = 0, 0
    listing.web_url = "https://es.wallapop.com/item/x"
    texto = render_alert(listing, analysis, "new", search, centro=CENTRO)
    assert "<b>78/100</b>" in texto
    assert "preço 60 · suas regras +18" in texto
    assert "embreagem trocada +8" in texto
    assert "10 km de Madrid +15" in texto
    assert "210.000 km rodados · a 10 km de você" in texto


def test_fila_de_ia_alerta_o_bom_e_cala_o_descartado(sf, cfg):
    avisados = []
    with sf() as s:
        busca = make_search(
            s, profile_key="veiculo", exige_envio=False, regras="carro_proprio", teto_eur=6000
        )
        for ident, texto in (
            ("bom", "BMW 118d, embrague nuevo"),
            ("ingles", "BMW 118d, coche inglés"),
        ):
            carro = make_listing(
                s,
                busca,
                id=ident,
                title="BMW Serie 1 2013",
                description=texto,
                price=5500.0,
                shipping=False,
                detail_fetched=True,
            )
            s.add(
                Analysis(
                    listing_id=carro.id, trigger="new", price_at=carro.price, profile_key="veiculo"
                )
            )
        s.commit()
    resposta = [
        {
            "id": i,
            "is_target": True,
            "confidence": 0.9,
            "condition": "bom",
            "marca": "bmw",
            "modelo": "serie 1",
        }
        for i in ("bom", "ingles")
    ]

    process_pending(
        sf, FakePool([resposta]), cfg, enqueue=lambda s, lst, *a, **k: avisados.append(lst.id)
    )

    assert avisados == ["bom"]


def test_perfil_de_codigo_le_descricao_longa_e_pede_os_fatos():
    perfil = get_profile("veiculo")
    longo = Listing(
        id="a",
        title="BMW",
        price=5000.0,
        description="x" * 1500 + " embrague nuevo",
        attrs=json.dumps({"km": 1, "lat": 40.4, "lon": -3.7}),
    )
    prompt = build_extraction_prompt(perfil, [longo])
    assert "embrague nuevo" in prompt
    assert "trecho_embreagem_trocada" in prompt
    assert "km=1" in prompt
    assert "lat=" not in prompt and "lon=" not in prompt


def test_garantia_nao_da_ponto_e_defeito_pequeno_nao_condena_carro():
    perfil = get_profile("veiculo")
    assert perfil.text_flags("garantia 12 meses y factura") == []
    assert perfil.score_penalty({"flags": ["precintado_o_garantia"]}) == 0
    assert not perfil.grave_defect_rx.search("no funciona el aire")
    assert perfil.grave_defect_rx.search("motor roto")
    assert perfil.grave_defect_rx.search("motor bloqueado")


def _bruto(**tipo):
    return {
        "id": "v1",
        "title": "BMW",
        "price": {"amount": 5000},
        "location": {"city": "Madrid", "latitude": 40.4, "longitude": -3.7},
        "type_attributes": tipo,
    }


def test_busca_e_detalhe_guardam_os_atributos_do_veiculo():
    busca = normalize_search_item(_bruto(year=2013, km=150000))
    assert busca["veiculo"] == {"ano": 2013, "km": 150000, "lat": 40.4, "lon": -3.7}
    detalhe = normalize_detail(
        {"id": "v1", "type_attributes": {"year": {"value": "2013"}, "doors": {"value": "5"}}}
    )
    assert detalhe["attrs"] == {"ano": 2013, "portas": 5}


def test_produto_que_nao_e_veiculo_nao_ganha_coordenada():
    assert atributos_de_veiculo(_bruto(brand="Apple")) == {}


def test_atributos_sobrevivem_a_nova_varredura_e_ao_detalhe(sf):
    with sf() as s:
        busca = make_search(s, profile_key="veiculo", exige_envio=False)
        item = normalize_search_item(_bruto(year=2013, km=150000))
        listing = upsert_listing(s, busca, item)[0]
        apply_detail(
            listing,
            normalize_detail(
                {
                    "id": "v1",
                    "type_attributes": {"year": {"value": "2013"}, "doors": {"value": "3"}},
                }
            ),
        )
        upsert_listing(s, busca, item)
        assert json.loads(listing.attrs) == {
            "ano": 2013,
            "km": 150000,
            "portas": 3,
            "lat": 40.4,
            "lon": -3.7,
        }


def test_migracao_cria_regras_e_tira_o_perfil_do_banco(tmp_path):
    caminho = str(tmp_path / "m.db")
    engine = make_engine(caminho)
    command.upgrade(_cfg(engine), "026")
    with sqlite3.connect(caminho) as con:
        colunas = {
            c[1]: c[2]
            for c in con.execute("pragma table_info(custom_profiles)")
            if c[3] and c[4] is None
        }
        valores = [
            "veiculo"
            if nome == "key"
            else 1
            if tipo.upper() in ("INTEGER", "BOOLEAN")
            else "2026-09-03 00:00:00"
            for nome, tipo in colunas.items()
        ]
        con.execute(
            f"insert into custom_profiles ({','.join(colunas)}) "
            f"values ({','.join('?' * len(colunas))})",
            valores,
        )

    command.upgrade(_cfg(engine), "027")
    with sqlite3.connect(caminho) as con:
        assert con.execute("select count(*) from custom_profiles").fetchone() == (0,)
        assert "regras" in [c[1] for c in con.execute("pragma table_info(searches)")]

    run_migrations(engine, str(tmp_path / "backups"))

    with sqlite3.connect(caminho) as con:
        tabelas = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        assert "custom_profiles" not in tabelas
        assert "regras" in [c[1] for c in con.execute("pragma table_info(searches)")]


@pytest.mark.parametrize(
    "regras, gravado",
    [
        ("carro_proprio", ["carro_proprio"]),
        ("inventado", []),
    ],
)
def test_formulario_grava_so_regras_conhecidas(web, regras, gravado):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])
    client.post(
        "/searches",
        follow_redirects=False,
        data={
            "name": "bmw",
            "chat_id": "-100555",
            "profile_key": "veiculo",
            "url": "https://es.wallapop.com/search?category_id=100&brand=BMW",
            "regras": regras,
        },
    )
    with app.state.sf() as s:
        assert [b.regras for b in s.query(Search)] == gravado
    if gravado:
        assert "Carro para uso próprio" in client.get("/searches").text
