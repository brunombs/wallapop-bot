"""Onda D (12/2026): tokens e qualidade da extracao por IA.

Numeros que motivam cada teste (`ai_uso` de producao, 24/11 a 08/12): 503 em
12,6% das chamadas, respostas descontroladas de ate 43.940 tokens de saida e
nenhum contador de cache nem de perfil.
"""

import json
import sqlite3
from dataclasses import replace

import pytest
from alembic import command

from app.ai.extract import (
    _ad_block,
    build_extraction_prompt,
    derive,
    extract_batch,
    extraction_schema,
)
from app.ai.providers import (
    AllProvidersExhausted,
    ProviderPool,
    uso_de_ia_hoje,
)
from app.db import make_engine
from app.migrate import _cfg
from app.models import Analysis, Listing
from app.products import get_profile
from tests.factories import make_listing, make_search
from tests.fakes import FakePool
from tests.test_ia_uso import _erro_google, _gem, _Http, _linhas, _pool

PERFIS = ("iphone", "macbook", "ipad", "watch", "rayban", "generico", "veiculo")


def _anuncio(**kw):
    base = dict(id="abc", title="iPhone 13", description="", price=300.0, shipping=True, attrs="{}")
    base.update(kw)
    return Listing(**base)


# --- T2: cache e perfil em ai_uso -------------------------------------------


def test_tokens_em_cache_sao_contados(cfg, sf):
    pool = _pool(
        cfg,
        sf,
        [_gem('{"ok": 1}', uso={"promptTokenCount": 2000, "cachedContentTokenCount": 1200})],
    )
    pool.complete_json(pool.chain_analyze, "s", "u")
    linha = _linhas(sf)[("m1", "ok")]
    assert (linha.tokens_entrada, linha.tokens_cache) == (2000, 1200)


def test_perfil_e_tamanho_do_lote_ficam_na_linha(cfg, sf):
    pool = _pool(cfg, sf, [_gem('{"ok": 1}'), _gem('{"ok": 1}')])
    for _ in range(2):
        pool.complete_json(pool.chain_analyze, "s", "u", rotulo="iphone", anuncios=8)
    linha = _linhas(sf)[("m1", "ok")]
    assert (linha.cadeia, linha.n, linha.anuncios) == ("analyze/iphone", 2, 16)
    with sf() as s:
        # o painel soma por modelo: o rotulo nao pode sumir com a chamada
        assert uso_de_ia_hoje(s, {"m1": "gemini"})["m1"]["ok"] == 2


def test_sem_rotulo_a_cadeia_continua_a_mesma(cfg, sf):
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')])
    pool.complete_json(pool.chain_analyze, "s", "u")
    assert _linhas(sf)[("m1", "ok")].cadeia == "analyze"


def test_extracao_informa_perfil_lote_e_teto_de_saida(sf, cfg):
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        ids = []
        for _ in range(3):
            listing = make_listing(s, search, detail_fetched=True)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    price_at=listing.price,
                    profile_key="iphone",
                )
            )
            ids.append(listing.id)
        s.commit()
        anuncios = [s.get(Listing, i) for i in ids]
    pool = FakePool([[{"id": i, "is_target": True, "confidence": 0.9} for i in ids]])
    extract_batch(sf, pool, cfg, anuncios)
    chamada = pool.calls[0]
    assert (chamada["rotulo"], chamada["anuncios"]) == ("iphone", 3)
    assert chamada["max_saida"] == 1024 + 256 * 3


def test_034_acrescenta_as_colunas_sem_perder_linhas(tmp_path):
    db = str(tmp_path / "bot.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "032")
    with sqlite3.connect(db) as con:
        con.execute(
            "insert into ai_uso (dia, modelo, cadeia, resultado, n, "
            "tokens_entrada, tokens_saida, tokens_pensamento, segundos, "
            "segundos_max) values ('2026-12-01','m','analyze','ok',1,1,1,0,1,1)"
        )
    command.upgrade(_cfg(engine), "034")
    with sqlite3.connect(db) as con:
        assert con.execute("select n, tokens_cache, anuncios from ai_uso").fetchall() == [(1, 0, 0)]


# --- achado 6: teto de saida -------------------------------------------------


class _HttpCorpo(_Http):
    def post(self, url, json=None, headers=None, timeout=None):
        self.corpos = getattr(self, "corpos", []) + [json]
        return super().post(url)


@pytest.mark.parametrize(
    "nivel,teto,esperado",
    [
        ("minimal", 1280, 1280),
        ("", 1280, 1280),
        # quem raciocina gasta o raciocinio do mesmo teto: nao limitar
        ("high", 1280, None),
        ("minimal", None, None),
    ],
)
def test_teto_de_saida_vai_no_corpo(cfg, sf, nivel, teto, esperado):
    http = _HttpCorpo([_gem('{"ok": 1}')])
    modelos = "m1:9:0" + (f":{nivel}" if nivel else "")
    pool = ProviderPool(
        replace(cfg, gemini_api_key="k", gemini_analyze_models=modelos),
        sf,
        http=http,
        sleep=lambda _s: None,
    )
    pool.complete_json(pool.chain_analyze, "s", "u", max_saida=teto)
    assert http.corpos[0]["generationConfig"].get("maxOutputTokens") == esperado


# --- T5: recuo que cresce no 503 ---------------------------------------------


class _Relogio:
    t = 0.0

    def __call__(self):
        return self.t


def _um_modelo(cfg, sf, respostas):
    relogio = _Relogio()
    pool = ProviderPool(
        replace(cfg, gemini_api_key="k", gemini_analyze_models="m1:99:0"),
        sf,
        http=_Http(respostas),
        sleep=lambda _s: None,
        clock=relogio,
    )
    return pool, relogio


def _recuo(pool, relogio):
    """Chama uma vez, e devolve por quantos segundos o modelo ficou fora."""
    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")
    fim = pool._disabled_until[("analyze", "m1")]
    segundos = fim - relogio.t
    relogio.t = fim + 1
    return segundos


def test_503_seguidos_dobram_o_recuo_ate_o_teto(cfg, sf):
    caiu = _erro_google(503, "overloaded")
    pool, relogio = _um_modelo(cfg, sf, [caiu] * 5 + [_gem('{"ok": 1}'), caiu])
    assert [_recuo(pool, relogio) for _ in range(5)] == [60, 120, 240, 300, 300]
    pool.complete_json(pool.chain_analyze, "s", "u")
    assert _recuo(pool, relogio) == 60  # respondeu: a conta zera


def test_503_continua_contando_na_cota_do_dia(cfg, sf):
    """O Google cobra o 503 do limite diario: em 08/12 veio "quota exceeded"
    com 370 respostas e 107 erros 503. Devolver a cota local estaria errado."""
    pool, relogio = _um_modelo(cfg, sf, [_erro_google(503, "overloaded")])
    _recuo(pool, relogio)
    assert pool.quotas_today()[0]["used"] == 1


# --- T3: positives -----------------------------------------------------------


@pytest.mark.parametrize("chave", PERFIS)
def test_positives_saiu_do_schema_e_do_prompt(chave):
    perfil = get_profile(chave)
    assert "positives" not in json.dumps(extraction_schema(perfil))
    prompt = build_extraction_prompt(perfil, [_anuncio(title="Ray-Ban Meta PS5 iPhone BMW")])
    assert "positives" not in prompt


@pytest.mark.parametrize("chave", ("generico", "veiculo"))
def test_acessorio_continua_fora_da_variante(chave):
    regras = get_profile(chave).prompt_rules
    assert "acompanha" in regras.lower() and "`variante`" in regras


def test_payload_antigo_com_positives_ainda_deriva(sf):
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        listing = make_listing(s, search, title="iPhone 13 128GB")
        analise = Analysis(
            listing_id=listing.id,
            trigger="new",
            profile_key="iphone",
            is_product=True,
            extracted=json.dumps({"model": "iphone 13", "storage_gb": 128, "positives": ["caja"]}),
        )
        s.add(analise)
        s.flush()
        derive(listing, analise, get_profile("iphone"))
        assert analise.variant_key or analise.fallback_key


# --- T4: cabeca e rabo da descricao ------------------------------------------


def _descricao(bloco: str) -> str:
    return bloco.split("Descripcion: ", 1)[1].strip()


def test_fim_da_descricao_longa_chega_ao_prompt():
    texto = "comeco " + "x " * 700 + "bateria 78%"
    desc = _descricao(_ad_block(_anuncio(description=texto)))
    assert desc.startswith("comeco") and desc.endswith("bateria 78%")
    assert len(desc) <= 700 + 3


def test_descricao_curta_sai_inteira():
    assert (
        _descricao(_ad_block(_anuncio(description="como nuevo\ncon caja"))) == "como nuevo con caja"
    )


def test_veiculo_mantem_o_limite_dele():
    desc = _descricao(_ad_block(_anuncio(description="y" * 5000), 2500))
    assert 2500 <= len(desc) <= 2503


def test_separador_de_anuncios_no_fim_da_descricao_e_neutralizado():
    texto = "x" * 1000 + "\n### id=outro"
    bloco = _ad_block(_anuncio(description=texto))
    assert bloco.count("###") == 1 and "# id=outro" in bloco


# --- achados 13-14: regra repetida -------------------------------------------


@pytest.mark.parametrize("chave", ("watch", "ipad", "rayban"))
def test_inconsistencies_tem_uma_regra_so(chave):
    prompt = build_extraction_prompt(get_profile(chave), [_anuncio()])
    assert "CONTRADICAO" in prompt
    assert "divergencias entre titulo, descricao e campos" not in prompt
