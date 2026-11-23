"""Orquestrador da fila de IA: quem entra no lote, em que ordem, e o que sai."""
import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

import pytest

from app.ai.analyze import (
    ESPERA_POR_DETALHE_MIN,
    fila_por_perfil,
    notificar_vinculo_novo,
    process_pending,
    repontuar_pendentes,
    should_notify,
)
from app.ai.confirm import AVISO_SEM_JUIZ
from app.ai.extract import MAX_ATTEMPTS, payload
from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.ai.score import SCORE_VERSION
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, Notification, Search
from tests.factories import make_comparaveis, make_listing, make_search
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


# O payload de um anuncio JA extraido, para quem precisa de uma analise pronta
# sem passar pelo lote. O repontuador re-DERIVA as chaves a partir daqui, entao
# `extracted` vazio (o atalho tentador) provaria o contrario do que se quer.
# `storage_gb` (o nome que o perfil le de verdade) e confianca cheia para o
# resultado cair no MESMO ponto de curva que test_score.py ja confere: mediana
# 400 EUR, anuncio a 320, desconto de 20%, nota 84.
PAYLOAD_IPHONE = json.dumps({"is_target": True, "confidence": 1.0,
                             "model": "iphone 13 pro", "storage_gb": 128})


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


def test_process_pending_respeita_ids_selecionados_sem_reabrir_irma_done(sf, cfg):
    # a fila entrega o mais recente primeiro: o criado por ultimo e o escolhido
    _sid, fora_do_limite = _pendente(sf)
    _sid, listing_id = _pendente(sf)
    with sf() as s:
        pendente = s.query(Analysis).filter_by(listing_id=listing_id).one()
        # pendente ao lado de uma irma `done` so existe como reabertura
        # marcada; sem a marca, a fila a fecharia como repeticao
        from app.products.base import VEREDITO_TITULO_NOVO
        pendente.verdict = VEREDITO_TITULO_NOVO
        selecionada = pendente.id
        irma = Analysis(listing_id=listing_id, trigger="new", status="done",
                       profile_key="iphone", score=30, score_version=SCORE_VERSION,
                       scored_at=utcnow(), deal_confirmed=True)
        s.add(irma)
        s.commit()
        irma_id = irma.id
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)],
                     [{"id": listing_id, "confirmado": True}]])

    assert process_pending(sf, pool, cfg, limit=1, enqueue=recorder,
                           pontuar=nota_fixa(90)) == 1

    with sf() as s:
        assert s.get(Analysis, selecionada).score == 90
        assert s.get(Analysis, irma_id).score == 30
        pendente = s.query(Analysis).filter_by(listing_id=fora_do_limite).one()
        assert (pendente.status, pendente.score) == ("pending", None)
    assert [(c["listing"], c["score"]) for c in recorder.calls] == [(listing_id, 90)]


def test_fila_fecha_sem_ia_a_repeticao_de_quem_ja_tem_veredito(sf, cfg):
    """3.213 pendentes assim na producao em 23/11/2026: anuncios que a IA ja
    tinha recusado, reenfileirados antes do conserto das varreduras."""
    from app.ai.analyze import MOTIVO_REPETICAO
    from app.products.base import VEREDITO_TITULO_NOVO
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        repetido, reaberto, sem_decisao = (
            make_listing(s, search, detail_fetched=True) for _ in range(3))
        s.add_all([
            Analysis(listing_id=repetido.id, trigger="new", profile_key="iphone",
                     status="skipped", is_product=False),
            Analysis(listing_id=reaberto.id, trigger="new", profile_key="iphone",
                     status="skipped", is_product=False),
            Analysis(listing_id=sem_decisao.id, trigger="new", profile_key="iphone",
                     status="skipped", verdict="pulado: anuncio descartado ou fora do ar"),
        ])
        s.flush()
        for listing, verdict in ((repetido, ""), (reaberto, VEREDITO_TITULO_NOVO),
                                 (sem_decisao, "")):
            s.add(Analysis(listing_id=listing.id, trigger="new", profile_key="iphone",
                           price_at=listing.price, verdict=verdict))
        s.commit()
        ids = (repetido.id, reaberto.id, sem_decisao.id)
    pool = FakePool([[_extraido(ids[1]), _extraido(ids[2])]])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert sorted(pool.calls[0]["ids"]) == sorted(ids[1:])
    with sf() as s:
        ultima = s.query(Analysis).filter_by(listing_id=ids[0]).order_by(
            Analysis.id.desc()).first()
        assert (ultima.status, ultima.verdict) == ("skipped", MOTIVO_REPETICAO)


def test_cota_do_juiz_apertada_nao_manda_alerta_sem_juiz(sf, cfg):
    """Com a cota do juiz apertada, `_esperar_para_juntar` mandava "esperar",
    a confirmacao voltava sem chamar ninguem e `_resolver` enfileirava o
    alerta do mesmo jeito, SEM juiz e sem nada que o segurasse para depois.
    A espera nunca segurou nada: so tirou o juiz de quem tinha cota para ele.
    """
    _sid, listing_id = _pendente(sf)
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)],
                     [{"id": listing_id, "confirmado": True}]],
                    quotas=[{"model": "fake-confirm", "used": 75, "rpd": 100}])

    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(90))

    assert [c["chain"] for c in pool.calls][-1] == ["fake-confirm"]
    with sf() as s:
        assert s.query(Analysis).one().deal_confirmed is True
    assert [c["listing"] for c in recorder.calls] == [listing_id]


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


def test_process_pending_enfileira_abaixo_do_teto_sem_mediana(sf):
    """Fim da linha: o segundo passo de `_resolver` também pulava score None,
    então mesmo com tudo acima corrigido nada era enfileirado."""
    search_id, listing_id = _pendente(sf, profile_key="iphone")
    with sf() as s:
        busca = s.get(Search, search_id)
        busca.teto_eur = 300          # o anúncio da factory custa 250
        busca.min_score = 70
        s.commit()
    rec = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, Config(), enqueue=rec, pontuar=nota_fixa(None))
    assert [c["listing"] for c in rec.calls] == [listing_id]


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


@pytest.mark.parametrize(
    "declaracao",
    [
        "Se mojo por dentro.",
        "Se mojó en la piscina.",
        "Se mojaron durante la lluvia.",
        "Está mojado y oxidado.",
        "Se cayo al agua.",
        "Se cayó al agua.",
        "Se cayeron al agua.",
        "Tiene dano por agua.",
        "Tiene daño por agua.",
    ],
)
def test_prod_001_dano_por_agua_e_defeito_grave_e_nunca_alerta(
        sf, cfg, declaracao):
    """Veredito PROD-001 no fluxo real: dano por agua sempre zera a nota."""
    with sf() as s:
        search = make_search(s, profile_key="iphone", min_score=70)
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        listing = make_listing(
            s, search, price=200.0, detail_fetched=True,
            description=f"iPhone funcionando. {declaracao}")
        listing_id = listing.id
        s.add(Analysis(listing_id=listing_id, trigger="new",
                       price_at=listing.price, profile_key="iphone"))
        s.commit()

    # A IA omite o defeito: a protecao precisa vir do texto do vendedor.
    extraido = _extraido(
        listing_id, condition="excelente", defects=[], confidence=1.0)
    recorder = EnqueueRecorder()
    process_pending(sf, FakePool([[extraido]]), cfg, enqueue=recorder)

    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id=listing_id).one()
        assert analysis.condition == "defeito_grave"
        assert analysis.score == 0
        assert s.query(Notification).count() == 0
    assert recorder.calls == []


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


def test_anuncio_recem_chegado_passa_na_frente_da_fila(sf, cfg):
    """Em dia de fila, o anuncio novo de verdade nao espera os antigos.

    A fila era por ordem de chegada: em 22/11/2026, 1.910 reanalises
    antigas ficaram na frente de todo anuncio novo ate a cota renovar. Oferta
    boa no Wallapop some em minutos; o acumulado escoa quando a fila esvazia.
    """
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        antigo = make_listing(s, search, detail_fetched=True)
        novo = make_listing(s, search, detail_fetched=True)
        s.add(Analysis(listing_id=antigo.id, trigger="new", profile_key="iphone",
                       price_at=antigo.price,
                       created_at=utcnow() - timedelta(hours=3)))
        s.add(Analysis(listing_id=novo.id, trigger="new", profile_key="iphone",
                       price_at=novo.price))
        s.commit()
        novo_id = novo.id
    pool = FakePool([[_extraido(novo_id)]])
    process_pending(sf, pool, replace(cfg, ai_batch_size=1), limit=1,
                    enqueue=EnqueueRecorder())
    assert pool.calls[0]["ids"] == [novo_id]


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


def test_em_dia_de_fila_cada_chamada_sai_cheia(sf, cfg):
    """O teto do ciclo era dividido entre os perfis: 10 anuncios por 3 perfis
    davam lotes de 3, e em 22/11/2026 a fila andou a 3,5 por chamada com o
    lote configurado em 8. A cota e por REQUISICAO: lote pela metade custa o
    dobro."""
    with sf() as s:
        for chave, titulo in (("iphone", "iPhone 13 Pro"),
                              ("watch", "Apple Watch Series 10"),
                              ("macbook", "MacBook Air M1")):
            search = make_search(s, profile_key=chave)
            for _ in range(10):
                listing = make_listing(s, search, title=titulo, detail_fetched=True)
                s.add(Analysis(listing_id=listing.id, trigger="new",
                               profile_key=chave, price_at=listing.price))
        s.commit()
    pool = FakePool([[], []])
    process_pending(sf, pool, replace(cfg, ai_batch_size=8), limit=10,
                    enqueue=EnqueueRecorder())
    assert [len(c["ids"]) for c in pool.calls] == [8, 8]


def test_fila_pendente_so_entrega_anuncio_com_envio_true(sf):
    from app.ai.analyze import _fila_pendente

    with sf() as s:
        search = make_search(s, profile_key="iphone")
        for shipping in (True, False, None):
            listing = make_listing(
                s, search, shipping=shipping, detail_fetched=True)
            s.add(Analysis(listing_id=listing.id, trigger="new",
                           profile_key="iphone", price_at=listing.price))
        s.commit()
    with sf() as s:
        escolhidas = s.execute(_fila_pendente()).scalars().all()
        envios = [s.get(Listing, a.listing_id).shipping for a in escolhidas]
        assert envios == [True]


def test_should_notify_dedup_por_preco(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=250.0)
        analysis = Analysis(listing_id=listing.id, trigger="new", score=90,
                            variant_key="iphone_13_pro_128")
        s.add(analysis)
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id="c", reason="new",
                           text="t", price_at=250.0, status="sent"))
        s.flush()
        assert should_notify(s, listing, search, analysis) is False
        listing.price = 200.0
        assert should_notify(s, listing, search, analysis) is True
        search.chat_id = ""
        assert should_notify(s, listing, search, analysis) is False


def test_should_notify_exige_envio_true(sf):
    with sf() as s:
        search = make_search(s)
        for shipping in (False, None):
            listing = make_listing(s, search, shipping=shipping)
            analysis = Analysis(listing_id=listing.id, trigger="new", score=90,
                                variant_key="iphone_13_pro_128")
            s.add(analysis)
            assert should_notify(s, listing, search, analysis) is False
        elegivel = make_listing(s, search, shipping=True)
        analysis = Analysis(listing_id=elegivel.id, trigger="new", score=90,
                            variant_key="iphone_13_pro_128")
        s.add(analysis)
        assert should_notify(s, elegivel, search, analysis) is True


def test_should_notify_fala_abaixo_do_teto_mesmo_sem_mediana(sf):
    """O anúncio abaixo do teto alerta no dia 1, sem os 5 comparáveis.

    Hoje `should_notify` compara `score < search.min_score` com um score que é
    None, e um alvo novo fica estruturalmente mudo a qualquer preço.
    """
    with sf() as s:
        search = make_search(s, teto_eur=120, min_score=70)
        listing = make_listing(s, search, price=100.0)
        analysis = Analysis(listing_id=listing.id, trigger="new",
                            status="done", score=None,
                            variant_key="iphone_12_pro_128")
        s.add(analysis)
        s.commit()
        assert should_notify(s, listing, search, analysis) is True


def test_should_notify_cala_variante_fora_da_lista(sf):
    """Os 296 alertas errados da busca `iphone 15 pro` morrem aqui."""
    with sf() as s:
        search = make_search(s, variantes_permitidas="iphone_15_pro*")
        listing = make_listing(s, search, price=800.0)
        analysis = Analysis(listing_id=listing.id, trigger="new",
                            status="done", score=95,
                            variant_key="iphone_17_pro_max_256")
        s.add(analysis)
        s.commit()
        assert should_notify(s, listing, search, analysis) is False


def test_should_notify_sem_teto_e_sem_lista_nao_mudou_nada(sf):
    """A garantia da migração: busca já criada se comporta como antes."""
    with sf() as s:
        search = make_search(s, min_score=70)
        listing = make_listing(s, search, price=250.0)
        alto = Analysis(listing_id=listing.id, trigger="new", status="done",
                        score=85, variant_key="iphone_13_pro_128")
        s.add(alto)
        s.commit()
        assert should_notify(s, listing, search, alto) is True
        alto.score = 69
        assert should_notify(s, listing, search, alto) is False


def test_vinculo_novo_alerta_sem_gastar_ia(sf):
    recorder = EnqueueRecorder()
    with sf() as s:
        primeira = make_search(s, profile_key="iphone")
        listing = make_listing(s, primeira)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       score=90, profile_key="iphone", deal_confirmed=True))
        segunda = make_search(s, profile_key="iphone")
        s.flush()
        s.commit()
        assert notificar_vinculo_novo(sf, listing.id, segunda.id,
                                      enqueue=recorder) is True
    assert recorder.calls[0]["score"] == 90


def test_vinculo_novo_alerta_abaixo_do_teto_sem_mediana(sf):
    """A busca nova encontra um anúncio já extraído e sem mediana. Hoje o
    filtro `Analysis.score.is_not(None)` não acha análise nenhuma e a função
    devolve False antes do portão."""
    with sf() as s:
        search = make_search(s, teto_eur=120, min_score=70)
        listing = make_listing(s, search, price=100.0)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       score=None, variant_key="iphone_12_pro_128",
                       deal_confirmed=True))
        s.commit()
        assert notificar_vinculo_novo(sf, listing.id, search.id,
                                      enqueue=EnqueueRecorder()) is True


def test_vinculo_novo_sem_decisao_passa_pelo_juiz_antes_de_alertar(sf, cfg):
    recorder = EnqueueRecorder()
    with sf() as s:
        primeira = make_search(s, profile_key="iphone")
        listing = make_listing(s, primeira)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       score=90, profile_key="iphone", deal_confirmed=None,
                       extracted="{}"))
        segunda = make_search(s, profile_key="iphone")
        s.flush()
        pool = FakePool([[{"id": listing.id, "confirmado": False,
                          "motivo": "retrato inconsistente"}]])

        s.commit()
        assert notificar_vinculo_novo(
            sf, listing.id, segunda.id, enqueue=recorder, pool=pool, cfg=cfg) is False
        saved = s.query(Analysis).filter_by(listing_id=listing.id).one()
        assert saved.deal_confirmed is False

    assert recorder.calls == []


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
        s.commit()
        assert notificar_vinculo_novo(sf, listing.id, segunda.id,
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
        analysis = Analysis(listing_id=listing.id, trigger="new", score=90,
                            variant_key="iphone_13_pro_128")
        s.add(analysis)
        s.flush()
        # busca ainda na propria baseline, sem pedido de acervo: fica calada.
        assert should_notify(s, listing, search, analysis) is False
        search.notify_backlog = True
        assert should_notify(s, listing, search, analysis) is True
        search.notify_backlog = False
        search.baseline_done = True
        # baseline concluida: o que vem dai em diante alerta, mesmo sem
        # notify_backlog (ele so cobre o acervo ANTERIOR ao fim da baseline).
        assert should_notify(s, listing, search, analysis) is True


# --- confirmacao premium (T1.14): o portao antes de enfileirar --------------

def test_candidato_a_confirmar_inclui_quem_alerta_pelo_teto(sf):
    """O anúncio abaixo do teto VAI sair; então ele tem de passar pelo juiz
    como qualquer outro candidato. Hoje `score is None` o exclui da lista, e
    ele sairia sem nunca ter sido oferecido à segunda leitura."""
    from app.ai.analyze import _candidatos_a_confirmar
    with sf() as s:
        search = make_search(s, teto_eur=120, min_score=70)
        listing = make_listing(s, search, price=100.0)
        analysis = Analysis(listing_id=listing.id, trigger="new",
                            status="done", score=None,
                            variant_key="iphone_12_pro_128")
        s.add(analysis)
        s.commit()
        assert _candidatos_a_confirmar(s, [analysis]) == [(listing, analysis)]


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


# --- repontuador da espera por comparaveis (T1.22, achado F7) ---------------

def _em_espera(sf, cfg, price=320.0):
    """Um anuncio extraido de verdade que nasceu SEM comparaveis.

    Passa pelo `process_pending` real de proposito: o repontuador re-deriva as
    chaves a partir do payload gravado, e um `Analysis` montado na mao com
    `extracted` vazio nao provaria nada.
    """
    with sf() as s:
        search = make_search(s, profile_key="iphone", min_score=70)
        search_id = search.id
        listing = make_listing(s, search, price=price, detail_fetched=True)
        listing_id = listing.id
        s.add(Analysis(listing_id=listing_id, trigger="new",
                       price_at=listing.price, profile_key="iphone"))
        s.commit()
    extraido = _extraido(listing_id, storage_gb=128, confidence=1.0)
    process_pending(sf, FakePool([[extraido]]), cfg, enqueue=EnqueueRecorder())
    return search_id, listing_id


def test_analise_sem_comparaveis_nasce_esperando(sf, cfg):
    """O estado inicial do achado: nota nenhuma e o contador da espera."""
    _sid, listing_id = _em_espera(sf, cfg)
    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id=listing_id).one()
        assert analysis.status == "done"
        assert analysis.score is None
        assert analysis.ref_kind in ("none", "carona")


def _repontuavel(sf, *, scored_at=None, ref_kind="none", version=SCORE_VERSION,
                 score=None, listing_id=None):
    with sf() as s:
        if listing_id is None:
            search = make_search(s, profile_key="iphone")
            listing_id = make_listing(s, search).id
        analysis = Analysis(
            listing_id=listing_id, trigger="new", status="done",
            profile_key="iphone", is_product=True, score=score,
            ref_kind=ref_kind, score_version=version, scored_at=scored_at,
            extracted=PAYLOAD_IPHONE)
        s.add(analysis)
        s.commit()
        return analysis.id, listing_id


@pytest.mark.parametrize("ref_kind", ["none", "carona"])
@pytest.mark.parametrize("idade,esperado", [
    (timedelta(hours=5, minutes=59), 0),
    (timedelta(hours=6), 0),
    (timedelta(hours=6, microseconds=1), 1),
    (timedelta(hours=6, minutes=1), 1),
    (None, 1),
])
def test_repontuacao_respeita_seis_horas(sf, cfg, ref_kind, idade, esperado, monkeypatch):
    agora = utcnow()
    monkeypatch.setattr("app.ai.analyze.utcnow", lambda: agora)
    analysis_id, _ = _repontuavel(
        sf, ref_kind=ref_kind, scored_at=agora - idade if idade else None)

    assert repontuar_pendentes(
        sf, FakePool([]), cfg, pontuar=nota_fixa(30)) == esperado

    with sf() as s:
        assert s.get(Analysis, analysis_id).score == (30 if esperado else None)


@pytest.mark.parametrize("score", [None, 30])
def test_repontuacao_versao_nova_nao_espera_cooldown(sf, cfg, score):
    analysis_id, _ = _repontuavel(
        sf, scored_at=utcnow(), ref_kind="ambiguous",
        version=SCORE_VERSION - 1, score=score)

    assert repontuar_pendentes(sf, FakePool([]), cfg) == 1
    with sf() as s:
        assert s.get(Analysis, analysis_id).score_version == SCORE_VERSION


def test_repontuacao_versao_nula_trata_analise_legada_como_antiga(sf, cfg):
    """Trocar a comparacao por SQL simples volta a deixar o acervo legado mudo."""
    analysis_id, _ = _repontuavel(
        sf, scored_at=utcnow(), ref_kind="ambiguous", version=None, score=30)

    assert repontuar_pendentes(
        sf, FakePool([]), cfg, pontuar=nota_fixa(55)) == 1

    with sf() as s:
        analysis = s.get(Analysis, analysis_id)
        assert analysis.score == 55


def test_repontuacao_so_processa_analise_selecionada_do_anuncio(sf, cfg):
    antigo, listing_id = _repontuavel(sf, scored_at=utcnow() - timedelta(days=1))
    recente, _ = _repontuavel(sf, listing_id=listing_id, scored_at=utcnow())

    assert repontuar_pendentes(sf, FakePool([]), cfg, limite=1,
                               pontuar=nota_fixa(30)) == 1
    with sf() as s:
        assert s.get(Analysis, antigo).score == 30
        assert s.get(Analysis, recente).score is None


def test_repontuacao_commit_por_analise_antes_da_proxima(sf, cfg):
    ids = [_repontuavel(sf)[0] for _ in range(3)]
    pontuadas = []
    # Inicializa as conexoes antes de escrever, pois os PRAGMAs de abertura
    # tambem podem disputar o lock e nao sao o comportamento deste teste.
    with sf() as primeira, sf() as segunda:
        primeira.connection()
        segunda.connection()

    def pontuar(session, config, listing, analysis):
        # Outra conexao precisa enxergar os resultados ja concluidos.
        with sf() as leitura:
            assert [leitura.get(Analysis, i).score for i in pontuadas] == [30] * len(pontuadas)
        analysis.score = 30
        pontuadas.append(analysis.id)

    assert repontuar_pendentes(sf, FakePool([]), cfg, pontuar=pontuar) == 3
    assert pontuadas == ids


def test_resolver_fecha_sessao_antes_de_confirmar_e_enfileira_lotes_curtos(sf, cfg, monkeypatch):
    from app.ai.analyze import _resolver

    criadas = [_repontuavel(sf) for _ in range(3)]
    ids = [analysis_id for analysis_id, _listing_id in criadas]
    cfg = replace(cfg, ai_batch_size=2)
    with sf() as primeira, sf() as segunda:
        primeira.connection()
        segunda.connection()
    abertas = []
    sessoes_de_envio = []
    confirmacoes = []
    pulsos = []

    @contextmanager
    def acompanhada():
        with sf() as session:
            abertas.append(session)
            try:
                yield session
            finally:
                abertas.remove(session)

    def confirmar(factory, pool, config, candidatos):
        assert not abertas
        confirmacoes.extend(analysis_id for _listing_id, analysis_id in candidatos)
        with factory() as session:
            for _listing_id, analysis_id in candidatos:
                session.get(Analysis, analysis_id).deal_confirmed = True
            session.commit()

    def enfileirar(session, listing, analysis, reason, search):
        assert analysis.deal_confirmed is True
        sessoes_de_envio.append(session)
        # O lote anterior ja esta visivel antes de iniciar o proximo.
        if analysis.id == ids[-1]:
            with sf() as leitura:
                assert leitura.get(Analysis, ids[0]).verdict == "enfileirado"
        analysis.verdict = "enfileirado"

    monkeypatch.setattr("app.ai.analyze.confirm_batch", confirmar)
    _resolver(acompanhada, FakePool([]), cfg, list(reversed(ids)),
              enfileirar, nota_fixa(90), heartbeat=lambda: pulsos.append(1))

    assert confirmacoes == ids
    assert len(pulsos) == 6
    assert len(sessoes_de_envio) == 3
    assert sessoes_de_envio[0] is sessoes_de_envio[1]
    assert sessoes_de_envio[1] is not sessoes_de_envio[2]
    assert not abertas
    with sf() as s:
        assert all(s.get(Analysis, i).verdict == "enfileirado" for i in ids)


def test_repontuacao_acorda_analise_ambigua_quando_a_versao_do_score_sobe(sf):
    """Abrir o escopo do catálogo não adianta se o acervo nunca é re-derivado.

    O anúncio de iPhone 12 Pro já extraído ficou `ambiguous` porque o catálogo
    da época não o conhecia. Ele é comparável do alvo novo — e a repontuação
    tem de alcançá-lo pelo menos uma vez, quando a versão do score sobe.
    """
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        listing = make_listing(s, search, price=150.0)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       profile_key="iphone", is_product=True, score=None,
                       ref_kind="ambiguous", score_version=SCORE_VERSION - 1,
                       extracted=PAYLOAD_IPHONE))
        s.commit()
    assert repontuar_pendentes(sf, FakePool([]), Config()) == 1


def test_repontuador_resolve_a_espera_quando_a_base_cresce(sf, cfg):
    """A espera por comparaveis nunca terminava (T1.22, F7).

    `compute_reference` promete que a notificacao ESPERA ("eles estao vindo"),
    mas `rescore` nao tinha chamador e `score_analysis` so rodava na extracao e
    na queda de preco: os primeiros anuncios de TODA variante nova, e o acervo
    inteiro das primeiras semanas, ficavam sem nota para sempre.
    """
    search_id, listing_id = _em_espera(sf, cfg)
    with sf() as s:
        make_comparaveis(s, s.get(Search, search_id),
                         [380.0, 400.0, 400.0, 420.0, 400.0])
        s.query(Analysis).filter_by(listing_id=listing_id).one().scored_at = (
            utcnow() - timedelta(hours=6, minutes=1))
        s.commit()

    recorder = EnqueueRecorder()
    pool = FakePool([[{"id": listing_id, "confirmado": True,
                       "verdict": "estado impecavel"}]])
    assert repontuar_pendentes(sf, pool, cfg, enqueue=recorder) == 1

    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id=listing_id).one()
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.score == 84  # mediana 400, anuncio a 320: 20% off
        assert analysis.deal_confirmed is True  # passou pelo portao premium
    assert [(c["listing"], c["score"]) for c in recorder.calls] == [
        (listing_id, 84)]


def test_repontuador_nao_toca_em_quem_ja_tem_nota(sf, cfg):
    """A base do repontuador e so a espera: `score` nulo com ref_kind none ou
    carona. Quem ja foi julgado nao volta para a fila de graca."""
    _sid, listing_id = _pendente(sf)
    process_pending(sf, FakePool([[_extraido(listing_id)]]), cfg,
                    enqueue=EnqueueRecorder(), pontuar=nota_fixa(90))
    recorder = EnqueueRecorder()
    assert repontuar_pendentes(sf, FakePool([]), cfg, enqueue=recorder) == 0
    assert recorder.calls == []


def test_repontuador_tem_teto_por_ciclo_e_comeca_pelos_mais_antigos(sf, cfg):
    """Teto por ciclo para o repontuador nunca virar a varredura do acervo
    inteiro num loop de 5 s; os mais antigos primeiro, e como `scored_at` e
    reescrito a cada passagem, o rodizio cobre todo o backlog."""
    with sf() as s:
        search = make_search(s, profile_key="iphone", min_score=70)
        for i in range(4):
            listing = make_listing(s, search, price=300.0 + i)
            s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                           profile_key="iphone", is_product=True, score=None,
                           ref_kind="none", extracted=PAYLOAD_IPHONE,
                           variant_key="iphone_13_pro_128", confidence=0.9,
                           scored_at=utcnow() - timedelta(days=10 - i)))
        s.commit()
    with sf() as s:
        antigos = {a.listing_id for a in s.query(Analysis)
                   .order_by(Analysis.scored_at).limit(2)}

    assert repontuar_pendentes(sf, FakePool([]), cfg, limite=2,
                               enqueue=EnqueueRecorder()) == 2

    with sf() as s:
        # os dois mais antigos foram os repontuados, e por isso agora sao os
        # dois carimbos mais NOVOS: o rodizio cobre o backlog inteiro
        novos = {a.listing_id for a in s.query(Analysis)
                 .order_by(Analysis.scored_at.desc()).limit(2)}
        assert novos == antigos
        # e continuam na espera (3 comparaveis entre si, abaixo dos 5)
        assert all(a.score is None and a.ref_kind in ("none", "carona")
                   for a in s.query(Analysis).all())


# --- a causa real da falta do juiz (o aviso do Telegram nao a inventa) --------

def test_aviso_de_fail_open_nao_afirma_causa_nenhuma():
    """A frase que vai ao Telegram nao pode nomear "cota".

    O mesmo caminho de fail-open atende cota esgotada, provedor fora do ar,
    chave recusada, resposta malformada e omissao na resposta. Enquanto a
    frase dizia "(cota esgotada)" para todos eles, ela mandava o dono
    investigar cota quando o problema era outro — e foi o que aconteceu em
    producao, com a cadeia de confirmacao caindo por 404 e por castigo de
    provedor enquanto a mensagem falava de cota.
    """
    from app.ai.confirm import AVISO_SEM_JUIZ

    assert "cota" not in AVISO_SEM_JUIZ.lower()
    assert "sem confirmação premium" in AVISO_SEM_JUIZ


def test_log_de_fail_open_nomeia_o_motivo_de_cada_modelo():
    """O que o aviso nao diz, o log diz — com causa POR MODELO.

    `AllProvidersExhausted.motivos` ja separa "cota" de "provedor" justamente
    para o dono saber se espera amanha ou se vai mexer na configuracao agora.
    Antes desta linha o `except` jogava a excecao fora e logava so a contagem
    de candidatos, entao a distincao existia no codigo e nunca chegava a
    ninguem.
    """
    from app.ai.analyze import _porque_faltou_o_juiz

    exc = AllProvidersExhausted(motivos={
        "gemini-3.5-flash": ("cota", "cota do dia esgotada"),
        "gemini-2.5-flash": ("provedor", "HTTP 404"),
    })
    texto = _porque_faltou_o_juiz(exc)
    assert "gemini-3.5-flash: cota (cota do dia esgotada)" in texto
    assert "gemini-2.5-flash: provedor (HTTP 404)" in texto


def test_causa_de_erro_que_nao_e_da_cadeia_tambem_aparece():
    """Falha fora do pool (bug, timeout, banco) nao pode virar log mudo."""
    from app.ai.analyze import _porque_faltou_o_juiz

    assert _porque_faltou_o_juiz(ValueError("json torto")) == "ValueError: json torto"


# --- a trava do envio no FUNIL INTEIRO, nao so no enfileiramento -------------

class TestExigeEnvioNoFunil:
    """A migracao 018 tinha de valer nos TRES pontos, e nao so no primeiro.

    Medido em producao em 02/09/2026, depois de corrigir so
    `sweeps.enfileirar_analise`: 1321 anuncios de BMW entraram na fila e
    ficaram nela com `attempts=0`, sem erro e sem log — enfileirados por uma
    trava e barrados pela outra. A fila (`_fila_pendente`) e o
    `should_notify` tinham a mesma exigencia de `shipping is True`.
    """

    def test_fila_aceita_carro_de_busca_que_dispensa_envio(self, sf):
        from app.ai.analyze import _fila_pendente

        with sf() as s:
            busca = make_search(s, profile_key="generico")
            busca.exige_envio = False
            listing = make_listing(s, busca, title="BMW Serie 1 118d 2017",
                                   shipping=False, detail_fetched=True)
            s.add(Analysis(listing_id=listing.id, trigger="new",
                           status="pending", profile_key="generico"))
            s.commit()
            assert len(s.execute(_fila_pendente()).scalars().all()) == 1

    def test_fila_continua_barrando_quem_exige_envio(self, sf):
        from app.ai.analyze import _fila_pendente

        with sf() as s:
            busca = make_search(s)  # exige_envio=True
            listing = make_listing(s, busca, title="iPhone 13 mini",
                                   shipping=False, detail_fetched=True)
            s.add(Analysis(listing_id=listing.id, trigger="new",
                           status="pending", profile_key="iphone"))
            s.commit()
            assert s.execute(_fila_pendente()).scalars().all() == []

    def test_should_notify_alerta_carro_sem_envio(self, sf):
        from app.ai.analyze import should_notify

        with sf() as s:
            busca = make_search(s, profile_key="generico", min_score=70,
                                teto_eur=11000, margem_pct=0)
            busca.exige_envio = False
            listing = make_listing(s, busca, title="BMW Serie 1 118d 2017",
                                   shipping=False, price=9000.0)
            analysis = Analysis(listing_id=listing.id, trigger="new",
                                status="done", is_product=True, score=55,
                                profile_key="generico", variant_key="bmw_serie_1")
            s.add(analysis)
            s.commit()
            assert should_notify(s, listing, busca, analysis) is True

    def test_should_notify_cala_sem_envio_quando_a_busca_exige(self, sf):
        from app.ai.analyze import should_notify

        with sf() as s:
            busca = make_search(s, min_score=70)
            listing = make_listing(s, busca, title="iPhone 13 mini",
                                   shipping=False, price=100.0)
            analysis = Analysis(listing_id=listing.id, trigger="new",
                                status="done", is_product=True, score=90,
                                profile_key="iphone", variant_key="iphone_13_mini_128")
            s.add(analysis)
            s.commit()
            assert should_notify(s, listing, busca, analysis) is False
