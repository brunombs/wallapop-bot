"""Malformed LLM response: nothing breaks the batch or blocks the queue."""

import json

import pytest

from app.ai import extract
from app.ai.extract import (
    _condicao_do_vocabulario,
    _normalizar_tipos,
    _para_bool,
    _para_inteiro,
    _para_numero,
    extract_batch,
    payload,
)
from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.products import get_profile
from tests.fakes import FakePool
from tests.test_extract import _analise, _anuncios, _deriva, _extraido, _pendentes


def _roda(sf, cfg, ids, *respostas, **kw):
    return extract_batch(sf, FakePool(list(respostas)), cfg, _anuncios(sf, ids), **kw)


# --- response shape -----------------------------------------------------------


def test_objeto_solto_no_lugar_da_lista_vale_para_o_lote_de_um(sf, cfg):
    ids = _pendentes(sf, "iphone")
    assert _roda(sf, cfg, ids, _extraido(ids[0])) == 1
    assert _analise(sf, ids[0]).status == "done"


@pytest.mark.parametrize(
    "resposta",
    [
        None,
        [],
        "nao e json",
        ["texto", 7, None],
        [[{"id": "x"}]],
        [{"is_target": True}],
        [{"id": None, "is_target": True}],
    ],
)
def test_resposta_sem_item_aproveitavel_conta_tentativa(sf, cfg, resposta):
    ids = _pendentes(sf, "iphone")
    assert _roda(sf, cfg, ids, resposta) == 0
    analise = _analise(sf, ids[0])
    assert (analise.status, analise.attempts) == ("pending", 1)
    assert analise.error == "omitido pelo modelo no lote"


def test_omitido_tres_vezes_sai_da_fila_como_failed(sf, cfg):
    ids = _pendentes(sf, "iphone")
    for _ in range(extract.MAX_ATTEMPTS):
        _roda(sf, cfg, ids, [])
    assert _analise(sf, ids[0]).status == "failed"


def test_derivacao_que_quebra_nao_derruba_o_resto_do_lote(sf, cfg, monkeypatch):
    ids = _pendentes(sf, "iphone", quantos=2)
    original = extract.derive

    def derive_quebrada(listing, analysis, profile):
        if listing.id == ids[0]:
            raise AttributeError("'list' object has no attribute 'lower'")
        original(listing, analysis, profile)

    monkeypatch.setattr(extract, "derive", derive_quebrada)
    assert _roda(sf, cfg, ids, [_extraido(i) for i in ids]) == 1

    quebrada = _analise(sf, ids[0])
    assert (quebrada.status, quebrada.attempts) == ("pending", 1)
    assert quebrada.error == "derivacao quebrou"
    # nothing half-done: the payload stored before the failure was discarded
    assert payload(quebrada) == {} and quebrada.analyzed_at is None
    assert _analise(sf, ids[1]).status == "done"


def test_segunda_metade_sem_provedor_mantem_a_primeira_paga(sf, cfg):
    ids = _pendentes(sf, "iphone", quantos=4)
    feitos = _roda(
        sf,
        cfg,
        ids,
        MalformedResponse("m1", "json truncado"),
        [_extraido(i) for i in ids[:2]],
        AllProvidersExhausted("fim"),
    )
    assert feitos == 2
    assert [_analise(sf, i).status for i in ids] == ["done", "done", "pending", "pending"]
    assert [_analise(sf, i).attempts for i in ids[2:]] == [0, 0]


def test_heartbeat_bate_durante_o_lote_e_na_resposta_malformada(sf, cfg):
    ids = _pendentes(sf, "iphone", quantos=2)
    batidas = []
    _roda(sf, cfg, ids, [_extraido(i) for i in ids], heartbeat=lambda: batidas.append(1))
    assert len(batidas) == 2

    ids = _pendentes(sf, "iphone")
    batidas.clear()
    _roda(sf, cfg, ids, MalformedResponse("m1", "sem json"), heartbeat=lambda: batidas.append(1))
    assert batidas


# --- field types --------------------------------------------------------------


@pytest.mark.parametrize(
    "bruto,esperado",
    [
        (True, True),
        (0, False),
        (1.0, True),
        (" SIM ", True),
        ("não", False),
        (2, None),
        ("N/A", None),
        ("", None),
        (None, None),
        ([True], None),
        ({}, None),
    ],
)
def test_valor_solto_vira_booleano_ou_nada(bruto, esperado):
    assert _para_bool(bruto) is esperado


@pytest.mark.parametrize(
    "bruto,esperado",
    [
        (3, 3),
        (" 0,75 ", 0.75),
        ("1e3", 1000.0),
        (True, None),
        ("N/A", None),
        ("", None),
        (None, None),
        ([1], None),
    ],
)
def test_valor_solto_vira_numero_ou_nada(bruto, esperado):
    assert _para_numero(bruto) == esperado


def test_para_inteiro_trunca_e_descarta_texto():
    assert _para_inteiro("128.9") == 128
    assert _para_inteiro("muitos") is None


@pytest.mark.parametrize(
    "campo,bruto,esperado",
    [
        ("model", ["iphone 13"], "iphone 13"),
        ("model", ["13", "14"], None),
        ("model", [["13"]], None),
        ("model", {"nome": "13"}, None),
        ("storage_gb", ["128"], 128),
        ("storage_gb", "N/A", None),
        ("is_target", ["no"], False),
        ("defects", "pantalla rota", ["pantalla rota"]),
        ("inconsistencies", 5, [5]),
    ],
)
def test_campo_com_tipo_errado_e_normalizado(campo, bruto, esperado):
    assert _normalizar_tipos({campo: bruto}, get_profile("iphone"))[campo] == esperado


@pytest.mark.parametrize("bruto", [None, [], "texto", 7])
def test_payload_que_nao_e_objeto_vira_vazio(bruto):
    assert _normalizar_tipos(bruto, get_profile("iphone")) == {}


@pytest.mark.parametrize("extraido_torto", ["", "{quebrado", "[1]", "7", None])
def test_coluna_extracted_torta_vira_dicionario_vazio(extraido_torto):
    class Linha:
        extracted = extraido_torto

    assert payload(Linha()) == {}


@pytest.mark.parametrize(
    "bruto,esperado",
    [
        (" Excelente ", "excelente"),
        ("Usado - Excelente", "unknown"),
        ("com defeito", "unknown"),
        (None, "unknown"),
        (["bom"], "unknown"),
    ],
)
def test_condicao_fora_do_vocabulario(bruto, esperado):
    assert _condicao_do_vocabulario(bruto) == esperado


@pytest.mark.parametrize(
    "confianca,esperado",
    [
        ("alta", 0.0),
        (None, 0.0),
        ({"v": 1}, 0.0),
        (7, 1.0),
        (-3, 0.0),
        ("0,5", 0.5),
    ],
)
def test_confianca_torta_fica_entre_zero_e_um(sf, confianca, esperado):
    analise = _deriva(sf, "generico", {"confidence": confianca})
    assert analise.confidence == esperado
    assert json.loads(analise.extracted)["flags"] == []
