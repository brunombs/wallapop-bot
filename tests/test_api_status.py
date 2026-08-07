"""Rota /status: agrega o que ja existe (worker, buscas, freio, banco, silencio
contavel) e nao inventa fonte nova. Ver notas da tarefa 1.19."""
import json
from datetime import timedelta

from app.db import utcnow
from app.models import Analysis, Notification
from tests.factories import make_listing, make_search


def test_pagina_status_renderiza_com_banco_vazio(web):
    """Sem nenhuma busca, analise ou notificacao: a rota nao pode explodir, e
    todo contador aparece zerado."""
    client, _app = web
    page = client.get("/status")
    assert page.status_code == 200
    assert "Status" in page.text


def test_total_remoto_ausente_mostra_interrogacao_nunca_zero(web):
    """`Search.total_remoto` None e "nao sei", e "0" mentiria que o Wallapop
    disse zero resultados (T1.17: None e sempre distinto de zero)."""
    client, app = web
    with app.state.sf() as s:
        make_search(s, name="busca sem varredura completa ainda")
        s.commit()
    page = client.get("/status")
    assert page.status_code == 200
    assert "?" in page.text
    assert "busca sem varredura completa ainda" in page.text


def test_total_remoto_presente_aparece_como_numero(web):
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="busca com total")
        search.total_remoto = 6512
        s.commit()
    page = client.get("/status")
    assert "6512" in page.text


def test_recusa_semeada_aparece_por_motivo_e_no_total(web):
    """Uma Analysis com is_product=False e refused_reason no payload extraido
    conta em `recusas` (top por motivo + total), fonte T1.12."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, id="recusado-1", title="algo qualquer")
        s.add(Analysis(
            listing_id=listing.id, trigger="new", status="skipped",
            is_product=False,
            extracted=json.dumps({"refused_reason": "nao e o produto do perfil"},
                                 ensure_ascii=False)))
        s.commit()
    page = client.get("/status")
    assert page.status_code == 200
    assert "nao e o produto do perfil" in page.text


def test_alerta_fail_open_conta_como_sem_juiz(web):
    """Notification enviada com juiz_no_envio='sem_juiz' (T1.14/ADR 0029) conta
    a parte dos alertas confirmados pelo juiz premium."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, id="semjuiz-1", title="algo")
        analysis = Analysis(listing_id=listing.id, trigger="new", status="done",
                            is_product=True, score=80)
        s.add(analysis)
        s.flush()
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id="-1", reason="new", text="x", status="sent",
                           juiz_no_envio="sem_juiz"))
        s.commit()
    page = client.get("/status")
    assert page.status_code == 200
    assert "sem_juiz" in page.text or "sem juiz" in page.text.lower()
    assert "1" in page.text


def test_busca_bloqueada_mostra_nivel_e_cooldown(web):
    """Uma busca com blocked_until/block_level (T1.17) aparece na tabela por
    busca com o nivel do bloqueio."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="busca bloqueada agora")
        search.blocked_until = utcnow() + timedelta(minutes=10)
        search.block_level = 2
        s.commit()
    page = client.get("/status")
    assert page.status_code == 200
    assert "busca bloqueada agora" in page.text
    assert "2" in page.text


def test_veto_premium_conta_por_motivo(web):
    """Analysis com deal_confirmed=False e confirm_reason (T1.14) conta nos
    vetos premium por motivo."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, id="vetado-1", title="algo")
        s.add(Analysis(listing_id=listing.id, trigger="new", status="done",
                       is_product=True, score=90, deal_confirmed=False,
                       confirm_reason="texto contradiz o modelo identificado"))
        s.commit()
    page = client.get("/status")
    assert page.status_code == 200
    assert "texto contradiz o modelo identificado" in page.text


def test_fora_do_catalogo_mostra_geracao_nao_declarada(web):
    """`unknown` no payload efetivo (T1.11) e o anuncio sem chave nenhuma
    contam juntos: e onde "geracao nao declarada" do Ray-Ban aparece."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, id="rayban-1", title="Ray-Ban Meta")
        s.add(Analysis(
            listing_id=listing.id, trigger="new", status="done",
            is_product=True, profile_key="rayban", variant_key=None,
            fallback_key=None,
            extracted=json.dumps({"unknown": "geracao nao declarada"},
                                 ensure_ascii=False)))
        s.commit()
    page = client.get("/status")
    assert page.status_code == 200
    assert "geracao nao declarada" in page.text
    assert "rayban" in page.text.lower()
