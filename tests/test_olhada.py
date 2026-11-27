"""Segunda olhada em modo sombra: olha fotos e texto dos candidatos a alerta,
anota o que TERIA vetado e nao muda alerta, juiz nem mensagem."""
import json
from datetime import timedelta

import httpx
import pytest

from app.ai import olhada
from app.ai.providers import (
    AllProvidersExhausted, MalformedResponse, ProviderPool, dia_da_cota,
)
from app.config import Config
from app.db import utcnow
from app.models import (
    AiUso, Analysis, Listing, Notification, ProviderState, SegundaOlhada, Seller,
)
from tests.factories import make_listing, make_search
from tests.fakes import FakePool

FOTO = "https://cdn.wallapop.com/images/x/i{}.jpg?pictureSize=W640"


def _raw(n):
    return json.dumps({"images": [{"urls": {"medium": FOTO.format(i)}}
                                  for i in range(n)]})


def _candidato(sf, *, fotos=3, julgado=True, alertado=False, horas=0, **kw):
    """Uma analise pronta que passou (ou esta passando) por um alerta."""
    quando = utcnow() - timedelta(hours=horas)
    kw.setdefault("detail_raw", _raw(fotos) if fotos else None)
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        listing = make_listing(s, search, **kw)
        analysis = Analysis(listing_id=listing.id, trigger="new", status="done",
                            profile_key="iphone", is_product=True,
                            price_at=listing.price,
                            variant_key="iphone_13_pro_128",
                            deal_confirmed=True if julgado else None,
                            confirmed_at=quando if julgado else None)
        s.add(analysis)
        if alertado:
            s.add(Notification(listing_id=listing.id, search_id=search.id,
                               chat_id="1", reason="new", text="x",
                               status="sent", created_at=quando, sent_at=quando))
        s.commit()
        return listing.id, analysis.id


def _pool(*respostas):
    pool = FakePool(list(respostas))
    pool.chain_olhada = ["fake-olhada"]
    return pool


def _achado(tipo="golpe", gravidade="grave", foto=1, evidencia="pede bizum",
            base="foto"):
    return {"tipo": tipo, "gravidade": gravidade, "foto": foto,
            "evidencia": evidencia, "base": base}


def _linhas(sf):
    with sf() as s:
        return s.query(SegundaOlhada).order_by(SegundaOlhada.id).all()


def test_grava_o_que_teria_vetado_sem_mexer_no_alerta_nem_no_juiz(sf, cfg):
    listing_id, analysis_id = _candidato(sf, alertado=True)
    pool = _pool({"achados": [_achado("golpe"), _achado("defeito", "leve")],
                  "resumo": "pede pagamento fora"})

    assert olhada.olhar_pendentes(sf, pool, cfg) == 1

    (linha,) = _linhas(sf)
    assert (linha.listing_id, linha.analysis_id) == (listing_id, analysis_id)
    assert (linha.status, linha.modelo, linha.fotos) == ("ok", "fake-olhada", 3)
    assert linha.motivos == "olhada_golpe"  # o defeito leve nao veta
    assert len(json.loads(linha.achados)) == 2
    with sf() as s:
        assert s.get(Analysis, analysis_id).deal_confirmed is True
        aviso = s.query(Notification).one()
        assert (aviso.status, aviso.text) == ("sent", "x")


@pytest.mark.parametrize("achados, motivos", [
    ([], ""),
    ([_achado("defeito", "leve")], ""),
    ([_achado("golpe", "grave", evidencia="  ")], ""),  # sem evidencia nao veta
    ([_achado("golpe", "grave", foto=9)], ""),  # foto que nao foi enviada
    ([_achado("incoerencia", "grave", foto=0)], "olhada_incoerencia"),  # texto
    ([_achado("incoerencia"), _achado("defeito"), _achado("defeito")],
     "olhada_defeito,olhada_incoerencia"),
])
def test_motivo_so_nasce_de_achado_grave_com_evidencia(sf, cfg, achados, motivos):
    _candidato(sf)
    olhada.olhar_pendentes(sf, _pool({"achados": achados}), cfg)
    assert _linhas(sf)[0].motivos == motivos


@pytest.mark.parametrize("base, motivos", [
    ("foto", "olhada_golpe"),
    ("texto", "olhada_golpe"),
    # sinal nao e prova: preco, conta, "cara de replica" e versao de sistema
    # ficam anotados, mas nao viram veto
    ("preco", ""),
    ("vendedor", ""),
    ("aparencia_do_modelo", ""),
    ("versao_de_sistema", ""),
])
def test_so_prova_na_foto_ou_no_texto_vira_motivo(sf, cfg, base, motivos):
    _candidato(sf)
    olhada.olhar_pendentes(
        sf, _pool({"achados": [_achado(base=base)]}), cfg)
    (linha,) = _linhas(sf)
    assert linha.motivos == motivos
    assert json.loads(linha.achados)[0]["base"] == base


@pytest.mark.parametrize("desconto, dias, vendas, motivos", [
    (0.40, 10, 3, "olhada_perfil"),    # barato demais e conta nova
    (0.30, 400, 0, "olhada_perfil"),   # barato demais e nunca vendeu
    (0.29, 10, 0, ""),                 # preco normal para um alerta
    (0.40, 400, 5, ""),                # conta com historico
    (0.40, 400, None, ""),             # NULL e "nao perguntei", nao e zero
    (None, 10, 0, ""),                 # sem mediana nao ha "muito barato"
])
def test_perfil_e_preco_muito_baixo_com_conta_fraca(sf, cfg, desconto, dias,
                                                    vendas, motivos):
    with sf() as s:
        s.add(Seller(id="v1", registrado_em=utcnow() - timedelta(days=dias),
                     vendas=vendas))
        s.commit()
    _listing, analysis_id = _candidato(sf, seller_id="v1")
    with sf() as s:
        s.get(Analysis, analysis_id).discount_pct = desconto
        s.commit()
    olhada.olhar_pendentes(sf, _pool({"achados": []}), cfg)
    assert _linhas(sf)[0].motivos == motivos


def test_linha_nova_leva_a_versao_da_pergunta(sf, cfg):
    _candidato(sf)
    olhada.olhar_pendentes(sf, _pool({"achados": []}), cfg)
    assert _linhas(sf)[0].versao == olhada.VERSAO


def test_prompt_leva_descricao_inteira_vendedor_e_no_maximo_seis_fotos(sf, cfg):
    descricao = "a" * 1500 + " FIMDOTEXTO"
    with sf() as s:
        s.add(Seller(id="v1", registrado_em=utcnow() - timedelta(days=10),
                     vendas=0, avaliacoes=2))
        s.commit()
    _candidato(sf, fotos=9, description=descricao, seller_id="v1")
    pool = _pool({"achados": []})

    olhada.olhar_pendentes(sf, pool, cfg)

    chamada = pool.calls[0]
    assert chamada["imagens"] == [FOTO.format(i) for i in range(6)]
    assert "FIMDOTEXTO" in chamada["user"]
    assert "10 dias" in chamada["user"] and "vendas: 0" in chamada["user"]
    assert chamada["reserva"] == olhada.RESERVA_DA_COTA


@pytest.mark.parametrize("listing, esperado", [
    (dict(detail_raw=None, raw=_raw(2)), [FOTO.format(0), FOTO.format(1)]),
    (dict(detail_raw=None, raw=None, image_url=FOTO.format(7)), [FOTO.format(7)]),
    (dict(detail_raw="{quebrado", raw=None,
          image_url="https://outro.exemplo/x.jpg"), []),
])
def test_fotos_vem_do_detalhe_da_busca_ou_da_capa(sf, cfg, listing, esperado):
    _candidato(sf, **listing)
    pool = _pool({"achados": []})
    olhada.olhar_pendentes(sf, pool, cfg)
    assert pool.calls[0]["imagens"] == esperado


def test_candidato_e_quem_o_juiz_leu_ou_quem_foi_alertado_nas_ultimas_horas(sf, cfg):
    julgado, _ = _candidato(sf, julgado=True)
    sem_juiz, _ = _candidato(sf, julgado=False, alertado=True)
    _candidato(sf, julgado=False)                      # nunca foi candidato
    _candidato(sf, julgado=True, horas=olhada.JANELA_H + 1)  # velho demais
    pool = _pool({"achados": []}, {"achados": []}, {"achados": []})

    assert olhada.olhar_pendentes(sf, pool, cfg, limite=10) == 2

    assert {x.listing_id for x in _linhas(sf)} == {julgado, sem_juiz}
    # uma vez por analise: a volta seguinte nao chama nada
    assert olhada.olhar_pendentes(sf, pool, cfg, limite=10) == 0


def test_so_a_analise_mais_nova_do_anuncio_e_olhada(sf, cfg):
    listing_id, antiga = _candidato(sf, alertado=True)
    with sf() as s:
        nova = Analysis(listing_id=listing_id, trigger="price_drop",
                        status="done", profile_key="iphone")
        s.add(nova)
        s.commit()
        nova_id = nova.id
    olhada.olhar_pendentes(sf, _pool({"achados": []}), cfg, limite=10)
    assert [x.analysis_id for x in _linhas(sf)] == [nova_id]


def test_limite_por_volta(sf, cfg):
    for _ in range(5):
        _candidato(sf)
    pool = _pool(*[{"achados": []}] * 5)
    assert olhada.olhar_pendentes(sf, pool, cfg) == olhada.POR_VOLTA


def test_teto_diario_conta_as_requisicoes_ja_gastas(sf, cfg):
    _candidato(sf)
    with sf() as s:
        s.add(AiUso(dia=dia_da_cota("gemini"), modelo="m", cadeia="olhada",
                    resultado="http_503", n=olhada.TETO_DIARIO))
        s.commit()
    pool = _pool()
    assert olhada.olhar_pendentes(sf, pool, cfg) == 0
    assert pool.calls == []


def test_resposta_malformada_conta_tentativa_e_desiste_na_terceira(sf, cfg):
    _candidato(sf)
    pool = _pool(*[MalformedResponse("m", "torta")] * 3)
    for _ in range(5):
        olhada.olhar_pendentes(sf, pool, cfg)
    (linha,) = _linhas(sf)
    assert (linha.status, linha.tentativas) == ("falhou", 3)
    assert len(pool.calls) == 3


def test_sem_cota_ou_em_recuo_nao_gasta_tentativa(sf, cfg):
    _candidato(sf)
    pool = _pool(AllProvidersExhausted(motivos={
        "a": ("cota", "cota do dia esgotada"),
        "b": ("provedor", "em recuo por erro recente")}))
    assert olhada.olhar_pendentes(sf, pool, cfg) == 0
    assert _linhas(sf) == []


def test_erro_do_provedor_gasta_tentativa_e_para_a_volta(sf, cfg):
    _candidato(sf)
    _candidato(sf)
    pool = _pool(AllProvidersExhausted(motivos={"a": ("provedor", "HTTP 503")}))
    assert olhada.olhar_pendentes(sf, pool, cfg) == 0
    (linha,) = _linhas(sf)
    assert (linha.status, linha.tentativas) == ("falhou", 1)
    assert len(pool.calls) == 1


def test_sem_cadeia_nao_faz_nada(sf, cfg):
    _candidato(sf)
    pool = FakePool([])
    assert olhada.olhar_pendentes(sf, pool, cfg) == 0
    assert pool.calls == []


# --- o provedor ------------------------------------------------------------


def _http(corpos):
    def responder(request):
        corpos.append((str(request.url), json.loads(request.content),
                       request.extensions["timeout"]))
        return httpx.Response(200, json={"candidates": [{
            "content": {"parts": [{"text": '{"achados": []}'}]},
            "finishReason": "STOP"}]})
    return httpx.Client(transport=httpx.MockTransport(responder), timeout=90)


def _cfg_olhada(cfg):
    from dataclasses import replace
    return replace(cfg, gemini_api_key="k",
                   gemini_olhada_models="o1:10:0:low,o2:10:0:low")


def test_pool_manda_as_fotos_por_link_em_resolucao_media(sf, cfg):
    corpos = []
    pool = ProviderPool(_cfg_olhada(cfg), sf, http=_http(corpos))

    pool.complete_json(pool.chain_olhada, "s", "u", imagens=[FOTO.format(0)])

    _url, corpo, tempo = corpos[0]
    partes = corpo["contents"][0]["parts"]
    assert partes[0] == {"file_data": {"mime_type": "image/jpeg",
                                       "file_uri": FOTO.format(0)}}
    assert partes[-1] == {"text": "u"}
    assert corpo["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_MEDIUM"
    assert tempo["read"] == 45.0


def test_pool_sem_fotos_nao_muda_o_corpo(sf, cfg):
    corpos = []
    pool = ProviderPool(_cfg_olhada(cfg), sf, http=_http(corpos))
    pool.complete_json(pool.chain_olhada, "s", "u")
    _url, corpo, _t = corpos[0]
    assert corpo["contents"][0]["parts"] == [{"text": "u"}]
    assert "mediaResolution" not in corpo["generationConfig"]


def test_reserva_deixa_a_cota_final_para_a_extracao(sf, cfg):
    corpos = []
    pool = ProviderPool(_cfg_olhada(cfg), sf, http=_http(corpos))
    with sf() as s:
        s.add(ProviderState(model="o1", day=dia_da_cota("gemini"), used=6))
        s.commit()

    _dados, modelo = pool.complete_json(pool.chain_olhada, "s", "u", reserva=4)
    assert modelo == "o2"

    with sf() as s:
        s.get(ProviderState, "o2").used = 6
        s.commit()
    with pytest.raises(AllProvidersExhausted) as erro:
        pool.complete_json(pool.chain_olhada, "s", "u", reserva=4)
    assert {c for c, _d in erro.value.motivos.values()} == {"cota"}


def test_cadeia_padrao_da_olhada_comeca_no_modelo_que_sobra():
    nomes = [m.split(":")[0] for m in Config.gemini_olhada_models.split(",")]
    assert nomes == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]


# --- a medida --------------------------------------------------------------


def _olhado(sf, motivos, *, dias=5, sumiu_apos_h=None, reservado=False,
            versao=olhada.VERSAO):
    listing_id, analysis_id = _candidato(sf, alertado=True, horas=dias * 24,
                                         reserved=reservado)
    enviado = utcnow() - timedelta(days=dias)
    with sf() as s:
        listing = s.get(Listing, listing_id)
        if sumiu_apos_h is not None:
            listing.status = "gone"
            listing.last_seen_at = enviado + timedelta(hours=sumiu_apos_h)
        s.add(SegundaOlhada(listing_id=listing_id, analysis_id=analysis_id,
                            status="ok", tentativas=1, motivos=motivos,
                            versao=versao))
        s.commit()


def test_resumo_compara_teria_vetado_com_passou_pelo_sumico_em_72h(sf):
    _olhado(sf, "olhada_golpe", sumiu_apos_h=100)  # sumiu tarde
    _olhado(sf, "olhada_golpe,olhada_defeito", reservado=True)
    _olhado(sf, "", sumiu_apos_h=10)
    _olhado(sf, "", sumiu_apos_h=70)
    _olhado(sf, "", dias=1, sumiu_apos_h=1)  # ainda sem prazo: fora da medida

    with sf() as s:
        resumo = olhada.resumo(s)

    assert (resumo["ok"], resumo["falhou"]) == (5, 0)
    grupos = {g["grupo"]: g for g in resumo["grupos"]}
    assert (grupos["passou"]["olhados"], grupos["passou"]["medidos"],
            grupos["passou"]["sumiu_pct"]) == (3, 2, 100)
    golpe = grupos["olhada_golpe"]
    assert (golpe["olhados"], golpe["medidos"], golpe["sumiu_pct"],
            golpe["reservado_pct"]) == (2, 2, 0, 50)
    assert grupos["olhada_defeito"]["medidos"] == 1
    assert grupos["olhada_incoerencia"]["sumiu_pct"] is None


# --- ligacao com o laco de IA e o painel -----------------------------------


def test_o_laco_de_ia_roda_a_olhada_depois_da_fila(sf, cfg, monkeypatch):
    import app.worker as worker_mod
    from tests.test_worker import _worker
    ordem = []
    monkeypatch.setattr(worker_mod, "process_pending",
                        lambda *a, **k: ordem.append("fila"))
    monkeypatch.setattr(worker_mod, "olhar_pendentes",
                        lambda *a, **k: ordem.append("olhada"))
    worker, _t = _worker(sf, cfg)

    worker.volta_de_ia(lambda: None)

    assert ordem == ["fila", "olhada"]


def test_status_mostra_a_segunda_olhada(web):
    client, app = web
    _olhado(app.state.sf, "olhada_golpe", sumiu_apos_h=10)

    pagina = client.get("/status")

    assert pagina.status_code == 200
    assert "Segunda olhada" in pagina.text
    assert "olhada_golpe" in pagina.text


def test_resumo_conta_perfil_a_parte(sf):
    _olhado(sf, "olhada_perfil")
    _olhado(sf, "olhada_golpe,olhada_perfil")
    _olhado(sf, "")
    with sf() as s:
        grupos = {g["grupo"]: g["olhados"] for g in olhada.resumo(s)["grupos"]}
    assert grupos["passou"] == 1
    assert grupos["teria vetado"] == 1  # so quem tem motivo com prova
    assert grupos["olhada_perfil"] == 2


def test_resumo_ignora_respostas_da_pergunta_antiga(sf):
    _olhado(sf, "olhada_golpe", versao=olhada.VERSAO - 1)
    _olhado(sf, "")
    with sf() as s:
        resumo = olhada.resumo(s)
    assert (resumo["ok"], resumo["antigas"]) == (1, 1)
    assert sum(g["olhados"] for g in resumo["grupos"]
               if g["grupo"] == "olhada_golpe") == 0
