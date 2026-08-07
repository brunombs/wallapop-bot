"""Orquestrador da fila de IA: quem entra no lote, em que ordem, e o que sai."""
from datetime import timedelta

from app.ai.analyze import (
    ESPERA_POR_DETALHE_MIN,
    fila_por_perfil,
    notificar_vinculo_novo,
    process_pending,
    should_notify,
)
from app.ai.confirm import AVISO_SEM_JUIZ
from app.ai.extract import MAX_ATTEMPTS, payload
from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.db import utcnow
from app.models import Analysis, Listing, Notification
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, nota_fixa


class EnqueueRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, session, listing, analysis, reason, search):
        self.calls.append({"listing": listing.id, "score": analysis.score,
                           "reason": reason})


def _extraido(listing_id, **kw) -> dict:
    base = {"id": listing_id, "is_target": True, "confidence": 0.9,
            "model": "iphone 13 pro", "storage": 128}
    base.update(kw)
    return base


def _pendente(sf, profile_key="iphone", **listing_kw):
    listing_kw.setdefault("detail_fetched", True)
    with sf() as s:
        search = make_search(s, profile_key=profile_key)
        listing = make_listing(s, search, **listing_kw)
        s.add(Analysis(listing_id=listing.id, trigger="new",
                       price_at=listing.price, profile_key=profile_key))
        s.commit()
        return search.id, listing.id


def test_lote_extrai_e_a_analise_fica_pronta(sf, cfg):
    _sid, listing_id = _pendente(sf)
    pool = FakePool([[_extraido(listing_id, condition="excelente")]])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1
    assert len(pool.calls) == 1  # um lote, uma requisicao
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.is_product) == ("done", True)
        assert analysis.variant_key == "iphone_13_pro_128"
        assert payload(analysis)["evidence"]


def test_sem_nota_ninguem_e_notificado(sf, cfg):
    """A extracao nao produz nota neste desenho: ela vem da estatistica (T1.13)."""
    _pendente(sf)
    recorder = EnqueueRecorder()
    with sf() as s:
        listing_id = s.query(Listing).one().id
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder)
    assert recorder.calls == []
    with sf() as s:
        assert s.query(Analysis).one().score is None


def test_com_nota_acima_do_corte_a_busca_vinculada_e_avisada(sf, cfg):
    _sid, listing_id = _pendente(sf)
    recorder = EnqueueRecorder()
    # 2a resposta: a confirmacao premium (T1.14), que roda antes do
    # enfileiramento para quem vai ser notificado. Cota esgotada e fail-open:
    # nao muda o score nem impede o aviso.
    pool = FakePool([[_extraido(listing_id)], AllProvidersExhausted("cota")])
    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(88))
    assert recorder.calls == [{"listing": listing_id, "score": 88,
                               "reason": "new"}]


def test_reservado_nao_notifica(sf, cfg):
    _sid, listing_id = _pendente(sf, reserved=True)
    recorder = EnqueueRecorder()
    process_pending(sf, FakePool([[_extraido(listing_id)]]), cfg,
                    enqueue=recorder, pontuar=nota_fixa(95))
    assert recorder.calls == []


def test_nota_abaixo_do_corte_da_busca_silencia(sf, cfg):
    _sid, listing_id = _pendente(sf)
    recorder = EnqueueRecorder()
    process_pending(sf, FakePool([[_extraido(listing_id)]]), cfg,
                    enqueue=recorder, pontuar=nota_fixa(40))
    assert recorder.calls == []


def test_exaustao_na_analise_preserva_a_fila(sf, cfg):
    _pendente(sf)
    pool = FakePool([AllProvidersExhausted("fim")])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 0
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.attempts) == ("pending", 0)


def test_malformada_reenfileira_com_exclude_e_depois_falha(sf, cfg):
    _pendente(sf)
    for _ in range(MAX_ATTEMPTS):
        pool = FakePool([MalformedResponse("fake-analyze", "sem json")])
        process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
        # a retentativa nao volta ao modelo que acabou de falhar
        assert pool.calls[0]["exclude"] in (set(), {"fake-analyze"})
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.attempts) == ("failed", MAX_ATTEMPTS)


def test_retentativa_exclui_o_provedor_que_falhou(sf, cfg):
    _pendente(sf)
    process_pending(sf, FakePool([MalformedResponse("fake-analyze", "x")]), cfg,
                    enqueue=EnqueueRecorder())
    pool = FakePool([MalformedResponse("fake-analyze", "x")])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert pool.calls[0]["exclude"] == {"fake-analyze"}


def test_descartado_fecha_sem_gastar_ia(sf, cfg):
    _pendente(sf, discarded=True)
    pool = FakePool([])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1
    assert pool.calls == []
    with sf() as s:
        assert s.query(Analysis).one().status == "skipped"


def test_anuncio_sem_detalhe_espera_e_depois_entra_no_lote(sf, cfg):
    """O detalhe melhora a extracao, mas esperar por ele para sempre e pior."""
    _sid, listing_id = _pendente(sf, detail_fetched=False)
    assert process_pending(sf, FakePool([]), cfg, enqueue=EnqueueRecorder()) == 0
    with sf() as s:
        analysis = s.query(Analysis).one()
        analysis.created_at = utcnow() - timedelta(
            minutes=ESPERA_POR_DETALHE_MIN + 1)
        s.commit()
    pool = FakePool([[_extraido(listing_id)]])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1


def test_lote_nao_passa_do_tamanho_configurado(sf, cfg):
    from dataclasses import replace

    ids = []
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        for _ in range(5):
            listing = make_listing(s, search, detail_fetched=True)
            s.add(Analysis(listing_id=listing.id, trigger="new",
                           profile_key="iphone", price_at=listing.price))
            ids.append(listing.id)
        s.commit()
    pool = FakePool([[_extraido(i) for i in ids[:2]],
                     [_extraido(i) for i in ids[2:4]],
                     [_extraido(i) for i in ids[4:]]])
    process_pending(sf, pool, replace(cfg, ai_batch_size=2), limit=10,
                    enqueue=EnqueueRecorder())
    assert [len(c["ids"]) for c in pool.calls] == [2, 2, 1]


def test_um_lote_nunca_mistura_perfis(sf, cfg):
    with sf() as s:
        for chave, titulo in (("iphone", "iPhone 13 Pro"),
                              ("rayban", "Ray-Ban Meta gen 2")):
            search = make_search(s, profile_key=chave)
            listing = make_listing(s, search, title=titulo, detail_fetched=True)
            s.add(Analysis(listing_id=listing.id, trigger="new",
                           profile_key=chave, price_at=listing.price))
        s.commit()
    pool = FakePool([[], []])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert [len(c["ids"]) for c in pool.calls] == [1, 1]
    assert pool.calls[0]["schema"] != pool.calls[1]["schema"]


def test_fila_justa_divide_o_ciclo_entre_os_perfis_com_trabalho(sf, cfg):
    from app.ai.analyze import _fila_pendente

    with sf() as s:
        for chave, quantos in (("iphone", 6), ("rayban", 2)):
            search = make_search(s, profile_key=chave)
            for _ in range(quantos):
                listing = make_listing(s, search, detail_fetched=True)
                s.add(Analysis(listing_id=listing.id, trigger="new",
                               profile_key=chave, price_at=listing.price))
        s.commit()
    with sf() as s:
        escolhidas = fila_por_perfil(
            s, _fila_pendente(), [Analysis.created_at, Analysis.id], 4)
        perfis = [a.profile_key for a in escolhidas]
    assert len(escolhidas) == 4
    # a busca grande nao monopoliza: a pequena leva a cota dela
    assert perfis.count("rayban") == 2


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


def test_vinculo_novo_alerta_sem_gastar_ia(sf):
    recorder = EnqueueRecorder()
    with sf() as s:
        primeira = make_search(s, profile_key="iphone")
        listing = make_listing(s, primeira)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       score=90, profile_key="iphone"))
        segunda = make_search(s, profile_key="iphone")
        s.flush()
        assert notificar_vinculo_novo(s, listing, segunda,
                                      enqueue=recorder) is True
    assert recorder.calls[0]["score"] == 90


def test_vinculo_novo_respeita_veto_do_juiz(sf):
    """A confirmacao premium veta o ENVIO (T1.14): o veto vale para toda busca
    que vincular o anuncio depois, nao so para a primeira."""
    recorder = EnqueueRecorder()
    with sf() as s:
        primeira = make_search(s, profile_key="iphone")
        listing = make_listing(s, primeira)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       score=90, profile_key="iphone", deal_confirmed=False))
        segunda = make_search(s, profile_key="iphone")
        s.flush()
        assert notificar_vinculo_novo(s, listing, segunda,
                                      enqueue=recorder) is False
    assert recorder.calls == []


# --- sensor vs alerta (T1.15): o gate mora so no enfileiramento ------------

def test_sensor_alimenta_a_mediana_sem_notificar_na_descoberta(sf, cfg):
    with sf() as s:
        search = make_search(s, profile_key="iphone", notify_enabled=False)
        listing = make_listing(s, search, detail_fetched=True)
        s.add(Analysis(listing_id=listing.id, trigger="new",
                       price_at=listing.price, profile_key="iphone"))
        s.commit()
        listing_id = listing.id
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(95))
    assert recorder.calls == []
    with sf() as s:
        # o sensor varre, persiste e repontua normalmente: so o envio calou.
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.score) == ("done", 95)


def test_sensor_nunca_notifica_na_queda_de_preco(sf, cfg):
    with sf() as s:
        search = make_search(s, profile_key="iphone", notify_enabled=False)
        listing = make_listing(s, search, detail_fetched=True)
        s.add(Analysis(listing_id=listing.id, trigger="price_drop",
                       price_at=listing.price, profile_key="iphone"))
        s.commit()
        listing_id = listing.id
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(95))
    assert recorder.calls == []


def test_notify_backlog_silencia_o_acervo_da_baseline_e_libera_depois(sf):
    with sf() as s:
        search = make_search(s, baseline_done=False, notify_backlog=False)
        listing = make_listing(s, search, price=250.0)
        s.flush()
        # busca ainda na propria baseline, sem pedido de acervo: fica calada.
        assert should_notify(s, listing, search, 90) is False
        search.notify_backlog = True
        assert should_notify(s, listing, search, 90) is True
        search.notify_backlog = False
        search.baseline_done = True
        # baseline concluida: o que vem dai em diante alerta, mesmo sem
        # notify_backlog (ele so cobre o acervo ANTERIOR ao fim da baseline).
        assert should_notify(s, listing, search, 90) is True


# --- confirmacao premium (T1.14): o portao antes de enfileirar --------------

def test_juiz_veta_e_tira_o_anuncio_da_fila(sf, cfg):
    _sid, listing_id = _pendente(sf)
    pool = FakePool([[_extraido(listing_id)],
                     [{"id": listing_id, "confirmado": False,
                       "motivo": "texto diz M1, identificado M4"}]])
    process_pending(sf, pool, cfg, pontuar=nota_fixa(90))
    with sf() as s:
        assert s.query(Notification).count() == 0
        analysis = s.query(Analysis).one()
        assert analysis.deal_confirmed is False
        assert analysis.confirm_reason == "texto diz M1, identificado M4"
        assert analysis.score == 90  # o veto nunca muda o numero


def test_juiz_confirma_e_a_mensagem_leva_o_verdict(sf, cfg):
    _sid, listing_id = _pendente(sf)
    pool = FakePool([[_extraido(listing_id)],
                     [{"id": listing_id, "confirmado": True,
                       "verdict": "estado impecavel, sem defeitos"}]])
    process_pending(sf, pool, cfg, pontuar=nota_fixa(90))
    with sf() as s:
        n = s.query(Notification).one()
        assert n.juiz_no_envio == "premium"
        assert "estado impecavel" in n.text
        assert AVISO_SEM_JUIZ not in n.text


def test_cota_esgotada_envia_com_aviso_e_carimbo_sem_juiz(sf, cfg):
    _sid, listing_id = _pendente(sf)
    pool = FakePool([[_extraido(listing_id)], AllProvidersExhausted("cota")])
    process_pending(sf, pool, cfg, pontuar=nota_fixa(90))
    with sf() as s:
        n = s.query(Notification).one()
        assert n.juiz_no_envio == "sem_juiz"
        assert AVISO_SEM_JUIZ in n.text
        assert s.query(Analysis).one().score == 90  # fail-open nunca muda o numero
