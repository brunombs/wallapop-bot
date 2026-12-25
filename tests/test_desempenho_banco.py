"""Database performance regressions.

The query plan tests capture the SQL the app actually sends and ask SQLite
which index it uses.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event, select, text

from app import espaco, fila_vendedores, retencao, revisao
from app.ai.analyze import repontuar_pendentes
from app.ai.score import SCORE_VERSION
from app.api import menu
from app.api.rotas_status import _fora_do_catalogo_e_sem_chave, _recusas
from app.db import utcnow
from app.models import Analysis, Notification
from app.settings_store import set_setting
from app.telegram import TelegramSender
from tests.factories import make_listing, make_search


def _capturar(sf, acao) -> list[tuple[str, tuple]]:
    """Runs `acao` and returns every (sql, parameters) sent to the database."""
    vistos = []

    def _anota(_conn, _cursor, sql, parametros, _context, _many):
        vistos.append((sql, parametros))

    engine = sf.kw["bind"]
    event.listen(engine, "before_cursor_execute", _anota)
    try:
        acao()
    finally:
        event.remove(engine, "before_cursor_execute", _anota)
    return vistos


def _plano(sf, sql, parametros) -> str:
    con = sf.kw["bind"].raw_connection()
    try:
        cursor = con.cursor()
        cursor.execute("EXPLAIN QUERY PLAN " + sql, parametros)
        return " | ".join(linha[3] for linha in cursor.fetchall())
    finally:
        con.close()


def _analise(session, listing_id, **kw) -> int:
    campos = dict(
        listing_id=listing_id, trigger="new", status="done", profile_key="iphone", is_product=True
    )
    campos.update(kw)
    analise = Analysis(**campos)
    session.add(analise)
    session.flush()
    return analise.id


def test_repontuacao_usa_o_indice_proprio_e_nao_o_de_status(sf, cfg):
    vistos = _capturar(sf, lambda: repontuar_pendentes(sf, cfg, enqueue=lambda *a, **k: None))
    consultas = [
        (sql, p)
        for sql, p in vistos
        if sql.startswith("SELECT analyses.id") and "analyses.scored_at" in sql
    ]
    assert consultas
    for sql, parametros in consultas:
        plano = _plano(sf, sql, parametros)
        assert "ix_analyses_repontuacao" in plano, plano


def test_repontuacao_escolhe_so_analises_sem_nota_antigas_ou_em_espera(sf, cfg):
    velho = utcnow() - timedelta(days=1)
    atual = SCORE_VERSION
    with sf() as s:
        listing = make_listing(s, make_search(s, profile_key="iphone"))
        nula = _analise(s, listing.id, score_version=None, ref_kind="median")
        antiga = _analise(
            s, listing.id, score_version=atual - 1, score=80, ref_kind="median", scored_at=utcnow()
        )
        espera = _analise(s, listing.id, score_version=atual, ref_kind="carona", scored_at=velho)
        _analise(s, listing.id, score_version=atual, score=80, ref_kind="median", scored_at=velho)
        _analise(s, listing.id, score_version=atual, ref_kind="none", scored_at=utcnow())
        _analise(s, listing.id, score_version=atual, ref_kind="ambiguous", scored_at=velho)
        _analise(s, listing.id, status="pending", score_version=None)
        s.commit()
    escolhidas = []

    def pontuar(session, cfg_, listing_, analise):
        escolhidas.append(analise.id)

    assert repontuar_pendentes(sf, cfg, pontuar=pontuar, enqueue=lambda *a, **k: None) == 3
    assert sorted(escolhidas) == sorted([nula, antiga, espera])


def test_limite_da_repontuacao_vale_para_a_soma_das_consultas(sf, cfg):
    with sf() as s:
        listing = make_listing(s, make_search(s, profile_key="iphone"))
        for _ in range(2):
            _analise(s, listing.id, score_version=None)
            _analise(s, listing.id, score_version=SCORE_VERSION - 1)
        s.commit()
    assert (
        repontuar_pendentes(
            sf, cfg, limite=3, pontuar=lambda *a: None, enqueue=lambda *a, **k: None
        )
        == 3
    )


def test_backfill_de_vendedor_usa_o_indice_de_data(sf):
    vistos = _capturar(sf, lambda: fila_vendedores.backfill_um_vendedor(sf, None))
    consultas = [(sql, p) for sql, p in vistos if sql.startswith("SELECT listings.seller_id")]
    assert consultas
    plano = _plano(sf, *consultas[-1])
    assert "ix_listings_status_first_seen" in plano, plano


def test_poda_de_payload_usa_os_indices_parciais(sf, cfg):
    def podar():
        with sf() as s:
            retencao.podar_payloads(s, cfg)

    vistos = _capturar(sf, podar)
    updates = [(sql, p) for sql, p in vistos if sql.startswith("UPDATE listings")]
    planos = " ".join(_plano(sf, sql, p) for sql, p in updates)
    assert "ix_listings_raw_pendente" in planos, planos
    assert "ix_listings_detail_raw_pendente" in planos, planos


def test_wal_tem_teto_de_tamanho(sf):
    with sf() as s:
        assert s.execute(text("PRAGMA journal_size_limit")).scalar() == 67108864


def test_json_quebrado_nao_derruba_as_contagens_do_status(sf):
    with sf() as s:
        listing = make_listing(s, make_search(s))
        for bruto in (
            '{"refused_reason": "acessorio"}',
            '{"refused_reason": "acessorio"}',
            '{"refused_reason": ""}',
            "{oops",
            "[1]",
            None,
        ):
            _analise(s, listing.id, is_product=False, extracted=bruto)
        _analise(s, listing.id, extracted='{"unknown": "geracao"}')
        _analise(s, listing.id, extracted="{oops")
        s.commit()
        recusas = _recusas(s)
        fora, sem_chave = _fora_do_catalogo_e_sem_chave(s)
    assert dict(recusas["top"]) == {"acessorio": 2, "sem motivo declarado": 4}
    assert recusas["total"] == 6
    assert fora == {"top": [("geracao", 1)], "total": 1}
    assert sem_chave == [{"perfil": "iphone", "quantos": 2}]


def test_contagens_do_status_agrupam_no_banco_sem_carregar_o_json(sf):
    with sf() as s:
        vistos = _capturar(sf, lambda: (_recusas(s), _fora_do_catalogo_e_sem_chave(s)))
    assert all("GROUP BY" in sql for sql, _ in vistos), vistos


def test_tamanho_por_tabela_e_medido_no_maximo_uma_vez_por_hora(sf, cfg, monkeypatch):
    medicoes = []
    relogio = [1000.0]
    monkeypatch.setattr(
        espaco, "tamanho_por_tabela", lambda _s: medicoes.append(1) or [{"tabela": "x"}]
    )
    monkeypatch.setattr(espaco, "_relogio", lambda: relogio[0])
    with sf() as s:
        assert espaco.retrato(s, cfg)["tabelas"] == [{"tabela": "x"}]
        relogio[0] += 3599
        assert espaco.retrato(s, cfg)["tabelas"] == [{"tabela": "x"}]
        assert len(medicoes) == 1
        relogio[0] += 2
        espaco.retrato(s, cfg)
    assert len(medicoes) == 2


def test_ordem_por_preco_da_lista_de_anuncios_le_o_indice_sem_ordenar(sf):
    from app.api.rotas_anuncios import consulta_de_anuncios

    consulta = consulta_de_anuncios(dias=0, ordem="preco")
    vistos = _capturar(sf, lambda: sf().execute(consulta).all())
    (sql, parametros) = next(v for v in vistos if "FROM listings" in v[0])
    passos = _plano(sf, sql, parametros).split(" | ")
    pagina = passos[: passos.index("SCAN pg")]
    assert "SCAN listings USING INDEX ix_listings_ordem_preco" in pagina, passos
    assert not any("TEMP B-TREE" in p for p in pagina), passos


@pytest.mark.parametrize(
    "filtros",
    [{"comentario": "sem"}, {"comentario": "todos"}, {"comentario": "com", "search_id": 1}],
)
def test_enviados_le_os_avisos_ja_em_ordem(sf, filtros):
    def listar():
        with sf() as s:
            revisao.enviados(s, **filtros)

    (sql, parametros) = _capturar(sf, listar)[0]
    passos = _plano(sf, sql, parametros)
    assert "ix_notifications_status_sent (status=?)" in passos, passos
    assert "TEMP B-TREE" not in passos, passos


def test_contador_sem_revisao_le_so_a_janela_de_dias(sf):
    def contar():
        with sf() as s:
            menu._sem_revisao(s, utcnow())

    passos = _plano(sf, *_capturar(sf, contar)[0])
    assert "ix_notifications_status_sent (status=? AND sent_at>?)" in passos, passos


def test_retencao_procura_o_aviso_recente_pelo_anuncio(sf, cfg):
    def aplicar():
        with sf() as s:
            retencao.aplicar_retencao(s, cfg)

    consultas = [
        (sql, p)
        for sql, p in _capturar(sf, aplicar)
        if sql.startswith("SELECT listings.id") and "notifications" in sql
    ]
    assert len(consultas) == 2
    for sql, parametros in consultas:
        passos = _plano(sf, sql, parametros)
        assert "ix_notifications_status_sent" not in passos, passos
        assert "(listing_id=? AND status=? AND sent_at>?)" in passos, passos


def _ordem_dos_avisos(sf, cfg) -> dict:
    """What the queries that filter by status return, in the order they act on it."""
    fila = TelegramSender(sf, http=object())._proximos_pendentes()[1]
    with sf() as s:
        por_estado = {
            estado: [
                n.id
                for n in s.execute(
                    select(Notification).where(Notification.status == estado)
                ).scalars()
            ]
            for estado in ("waiting_seller", "pending", "sending", "delivery_unknown")
        }
    return {"fila": fila, **por_estado}


def test_indices_novos_nao_mudam_a_ordem_da_fila(sf, cfg):
    quando = utcnow()
    with sf() as s:
        set_setting(s, "telegram_token", "t")
        estados = ("waiting_seller", "pending", "sending", "delivery_unknown", "sent")
        # Full ties on the queue's sort keys, so only the read order decides.
        for i in range(60):
            estado = estados[i % len(estados)]
            s.add(
                Notification(
                    id=(i * 37) % 60 + 1,
                    chat_id="1",
                    reason="new",
                    text="x",
                    status=estado,
                    attempts=(i // 20) % 2,
                    score=70 if i % 3 else None,
                    created_at=quando,
                    sent_at=quando if estado == "sent" else None,
                )
            )
        s.commit()
    novos = _ordem_dos_avisos(sf, cfg)
    with sf() as s:
        s.execute(text("DROP INDEX ix_notifications_status_sent"))
        s.execute(text("DROP INDEX ix_notifications_listing_status"))
        s.execute(text("CREATE INDEX ix_notifications_status ON notifications (status)"))
        s.commit()
    sf.kw["bind"].dispose()
    assert len(novos["fila"]) == 5
    assert _ordem_dos_avisos(sf, cfg) == novos
