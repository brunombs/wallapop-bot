import json

from app.ai.analyze import (
    MAX_ATTEMPTS,
    build_user_prompt,
    parse_verdict,
    process_pending,
    should_notify,
)
from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.ai.stats import Stats
from app.models import Analysis, Listing, Notification, Search
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, verdict_dict

import pytest

from app.ai.analyze import VerdictParseError


class EnqueueRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, session, listing, analysis, st, reason, search):
        self.calls.append({"listing": listing.id, "score": analysis.score,
                           "confirmed": analysis.confirmed, "reason": reason})


def _pending(sf, **listing_kw):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, **listing_kw)
        s.add(Analysis(listing_id=listing.id, trigger="new", price_at=listing.price))
        s.commit()
        return search.id, listing.id


def test_parse_verdict_valida_score_e_summary():
    verdict = parse_verdict(verdict_dict(score=91))
    assert verdict.score == 91
    assert verdict.model_key == "apple iphone 13 pro"
    with pytest.raises(VerdictParseError):
        parse_verdict({"score": "alto", "summary": "x"})
    with pytest.raises(VerdictParseError):
        parse_verdict(verdict_dict(score=101))
    with pytest.raises(VerdictParseError):
        parse_verdict(verdict_dict(summary=""))


def test_prompt_contem_fatos_do_anuncio(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, title="iPhone 13 Pro 128GB",
                               price=200.0, description="pantalla rota")
    prompt = build_user_prompt(listing, Stats(275.0, 4, 25, 27, None, 0))
    assert "iPhone 13 Pro 128GB" in prompt
    assert "200" in prompt
    assert "mediana dos ativos 275" in prompt
    assert "pantalla rota" in prompt


def test_prompt_declara_envio_em_tres_estados(sf):
    with sf() as s:
        search = make_search(s)
        casos = [(make_listing(s, search, shipping=valor), esperado)
                 for valor, esperado in ((True, "sim"), (False, "nao"),
                                         (None, "desconhecido"))]
    for listing, esperado in casos:
        prompt = build_user_prompt(listing, Stats(None, 0, None, None, None, 0))
        assert f"ENVIO: {esperado}\n" in prompt


def test_score_baixo_nao_confirma_nem_notifica(sf, cfg):
    _search_id, listing_id = _pending(sf)
    pool = FakePool([verdict_dict(score=40)])
    recorder = EnqueueRecorder()
    assert process_pending(sf, pool, cfg, enqueue=recorder) == 1
    assert len(pool.calls) == 1  # so a analise barata
    assert recorder.calls == []
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.score, analysis.confirmed) == ("done", 40, False)


def test_candidato_confirma_e_notifica(sf, cfg):
    _search_id, listing_id = _pending(sf)
    pool = FakePool([verdict_dict(score=75), verdict_dict(score=82)])
    recorder = EnqueueRecorder()
    process_pending(sf, pool, cfg, enqueue=recorder)
    assert len(pool.calls) == 2
    assert pool.calls[1]["chain"] == ["fake-confirm"]
    assert pool.calls[1]["exclude"] == {"fake-analyze"}
    assert recorder.calls == [{"listing": listing_id, "score": 82,
                               "confirmed": True, "reason": "new"}]


def test_confirmacao_esgotada_notifica_sem_confirmar(sf, cfg):
    _sid, listing_id = _pending(sf)
    pool = FakePool([verdict_dict(score=75), AllProvidersExhausted("fim")])
    recorder = EnqueueRecorder()
    process_pending(sf, pool, cfg, enqueue=recorder)
    assert recorder.calls == [{"listing": listing_id, "score": 75,
                               "confirmed": False, "reason": "new"}]


def test_confirmacao_derruba_score_e_silencia(sf, cfg):
    _pending(sf)
    pool = FakePool([verdict_dict(score=75), verdict_dict(score=55)])
    recorder = EnqueueRecorder()
    process_pending(sf, pool, cfg, enqueue=recorder)
    assert recorder.calls == []
    with sf() as s:
        assert s.query(Analysis).one().score == 55


def test_malformed_reenfileira_e_depois_falha(sf, cfg):
    _pending(sf)
    pool = FakePool([MalformedResponse("fake-analyze")] * MAX_ATTEMPTS)
    for _ in range(MAX_ATTEMPTS):
        process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.attempts) == ("failed", MAX_ATTEMPTS)
    # a retentativa exclui o modelo que falhou
    assert pool.calls[1]["exclude"] == {"fake-analyze"}


def test_exaustao_na_analise_preserva_a_fila(sf, cfg):
    _pending(sf)
    pool = FakePool([AllProvidersExhausted("fim")])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 0
    with sf() as s:
        assert s.query(Analysis).one().status == "pending"


def test_reservado_nao_notifica_e_verdict_refina_model_key(sf, cfg):
    _sid, listing_id = _pending(sf, reserved=True, model_key="iphone 13 pro")
    pool = FakePool([verdict_dict(score=90, storage="256gb"),
                     verdict_dict(score=90, storage="256gb")])
    recorder = EnqueueRecorder()
    process_pending(sf, pool, cfg, enqueue=recorder)
    assert recorder.calls == []
    with sf() as s:
        assert s.get(Listing, listing_id).model_key == "apple iphone 13 pro|256gb"


def test_should_notify_dedup_por_preco(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=250.0)
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id="c", reason="new",
                           text="t", price_at=250.0, status="sent"))
        s.flush()
        assert should_notify(s, listing, search, 90) is False
        listing.price = 200.0
        assert should_notify(s, listing, search, 90) is True
        search.chat_id = ""
        assert should_notify(s, listing, search, 90) is False


def test_descartado_fecha_sem_gastar_ia(sf, cfg):
    _pending(sf, discarded=True)
    pool = FakePool([])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert pool.calls == []
    with sf() as s:
        assert s.query(Analysis).one().status == "done"


def test_verdict_invalido_exclui_provedor_na_retentativa(sf, cfg):
    _pending(sf)
    pool = FakePool([verdict_dict(score=999), verdict_dict(score=50)])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert pool.calls[1]["exclude"] == {"fake-analyze"}
    with sf() as s:
        from app.models import Analysis
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.score) == ("done", 50)
        assert analysis.attempts == 1


def test_pulados_contam_no_retorno(sf, cfg):
    _pending(sf, discarded=True)
    assert process_pending(sf, FakePool([]), cfg, enqueue=EnqueueRecorder()) == 1
