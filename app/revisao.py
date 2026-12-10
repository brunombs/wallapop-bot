"""Revisao dos alertas pelo dono: consultas das telas, relatorio e export.

Sem FastAPI (as rotas moram em `app/api/rotas_revisao.py`). Tambem roda como
`python -m app.revisao --dias 60`, porque a imagem de producao copia so `app/`.

FORMATO DO EXPORT (`exportar`), o mesmo que `apagar_busca` usa para arquivar
comentarios antes de apagar uma busca (chamando `exportar(session, dias=...,
search_id=<id>)`):

    {"gerado_em": iso, "dias": int,
     "buscas": [{id, nome, perfil, teto_eur, margem_pct, min_score,
                 variantes_permitidas, regras}],
     "enviados": [{notification_id, search_id, busca, listing_id, titulo,
                   descricao, preco_no_alerta, preco_atual,
                   status_do_anuncio, score, motivo, texto, web_url,
                   enviado_em, comentario, comentado_em, revisao, tem_foto}],
     "calados_marcados": [{silencio_id, search_id, busca, listing_id, titulo,
                           descricao, preco_gravado, preco_atual,
                           status_do_anuncio, score, motivo, web_url,
                           atualizado_em, comentario, comentado_em,
                           devia_avisar}],
     "calados_resumo": [{busca, motivo, n}]}

`enviados` traz TODOS os alertas da janela. Alerta sem comentario tem
`revisao == "nao revisado"` (nunca "acerto"): so quem o dono comentou foi
revisado. `calados_marcados` so traz os silencios comentados ou marcados
"devia avisar"; os demais entram so na contagem de `calados_resumo`.
Com `search_id`, tudo e restrito a essa busca e a janela `dias` nao corta
os itens comentados (comentario nao pode se perder).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import timedelta

from sqlalchemy import exists, func, or_, select

from app.ai.portao import MOTIVO_FORA_DA_VARIANTE
from app.db import make_engine, make_session_factory, utcnow
from app.models import Listing, Notification, Search, Silencio

POR_PAGINA = 50
ESTADOS_QUE_AVISARAM = ("waiting_seller", "pending", "sending", "sent", "delivery_unknown")
NAO_REVISADO = "nao revisado"


def _avisou_o_par():
    """EXISTS: o par (anuncio, busca) do silencio ja teve alerta em fila ou enviado."""
    return exists().where(
        Notification.listing_id == Silencio.listing_id,
        Notification.search_id == Silencio.search_id,
        Notification.reason != "ops",
        Notification.status.in_(ESTADOS_QUE_AVISARAM),
    )


def enviados(session, *, search_id=None, comentario="todos", pagina=1):
    q = (
        select(Notification, Listing, Search)
        .outerjoin(Listing, Listing.id == Notification.listing_id)
        .outerjoin(Search, Search.id == Notification.search_id)
        .where(Notification.status == "sent", Notification.reason != "ops")
    )
    if search_id:
        q = q.where(Notification.search_id == search_id)
    if comentario == "com":
        q = q.where(Notification.comentario.is_not(None))
    elif comentario == "sem":
        q = q.where(Notification.comentario.is_(None))
    q = (
        q.order_by(Notification.sent_at.desc(), Notification.id.desc())
        .limit(POR_PAGINA)
        .offset((max(pagina, 1) - 1) * POR_PAGINA)
    )
    return [tuple(r) for r in session.execute(q).all()]


def calados(session, *, search_id=None, motivo=None, marca="todos", ver_variante=False, pagina=1):
    q = (
        select(Silencio, Listing, Search)
        .join(Listing, Listing.id == Silencio.listing_id)
        .join(Search, Search.id == Silencio.search_id)
        .where(~_avisou_o_par())
    )
    if search_id:
        q = q.where(Silencio.search_id == search_id)
    if motivo:
        q = q.where(Silencio.motivo == motivo)
    elif not ver_variante:
        q = q.where(Silencio.motivo != MOTIVO_FORA_DA_VARIANTE)
    if marca == "comentados":
        q = q.where(Silencio.comentario.is_not(None))
    elif marca == "sem":
        q = q.where(Silencio.comentario.is_(None), Silencio.devia_avisar.is_(None))
    elif marca == "devia":
        q = q.where(Silencio.devia_avisar.is_(True))
    q = (
        q.order_by(Silencio.atualizado_em.desc(), Silencio.id.desc())
        .limit(POR_PAGINA)
        .offset((max(pagina, 1) - 1) * POR_PAGINA)
    )
    return [tuple(r) for r in session.execute(q).all()]


def contagem_de_calados_por_motivo(session, dias=7) -> list[tuple[str, int]]:
    corte = utcnow() - timedelta(days=dias)
    linhas = session.execute(
        select(Silencio.motivo, func.count())
        .where(Silencio.atualizado_em >= corte, ~_avisou_o_par())
        .group_by(Silencio.motivo)
        .order_by(func.count().desc(), Silencio.motivo)
    ).all()
    return [(m, n) for m, n in linhas]


def resumo_por_busca(session, dias=30) -> list[dict]:
    corte = utcnow() - timedelta(days=dias)
    env = {
        r[0]: (r[1], r[2])
        for r in session.execute(
            select(Notification.search_id, func.count(), func.count(Notification.comentario))
            .where(
                Notification.status == "sent",
                Notification.reason != "ops",
                Notification.search_id.is_not(None),
                Notification.sent_at >= corte,
            )
            .group_by(Notification.search_id)
        ).all()
    }
    cal = {
        r[0]: (r[1], r[2], r[3])
        for r in session.execute(
            select(
                Silencio.search_id,
                func.count(),
                func.count(Silencio.devia_avisar),
                func.count(Silencio.comentario),
            )
            .where(Silencio.atualizado_em >= corte, ~_avisou_o_par())
            .group_by(Silencio.search_id)
        ).all()
    }
    nomes = {b.id: b for b in session.execute(select(Search)).scalars()}
    saida = []
    for sid, busca in nomes.items():
        e, c = env.get(sid, (0, 0)), cal.get(sid, (0, 0, 0))
        # busca arquivada ou parada so aparece se teve movimento na janela
        if (busca.archived or not busca.active) and not (e[0] or c[0]):
            continue
        saida.append(
            {
                "id": sid,
                "nome": busca.name,
                "enviados": e[0],
                "comentados": e[1],
                "calados": c[0],
                "devia_avisar": c[1],
                "calados_comentados": c[2],
            }
        )
    return saida


def resumo_por_motivo(session, dias=30) -> dict:
    corte = utcnow() - timedelta(days=dias)
    env = session.execute(
        select(
            func.coalesce(Notification.motivo, "sem registro"),
            func.count(),
            func.count(Notification.comentario),
        )
        .where(
            Notification.status == "sent",
            Notification.reason != "ops",
            Notification.sent_at >= corte,
        )
        .group_by(func.coalesce(Notification.motivo, "sem registro"))
        .order_by(func.count().desc())
    ).all()
    cal = session.execute(
        select(Silencio.motivo, func.count(), func.count(Silencio.devia_avisar))
        .where(Silencio.atualizado_em >= corte, ~_avisou_o_par())
        .group_by(Silencio.motivo)
        .order_by(func.count().desc())
    ).all()
    return {"enviados": [tuple(r) for r in env], "calados": [tuple(r) for r in cal]}


def totais_do_resumo(session, dias=30) -> dict:
    """Os tres numeros do topo do Resumo (soma do `resumo_por_busca`)."""
    linhas = resumo_por_busca(session, dias=dias)
    return {
        "enviados": sum(b["enviados"] for b in linhas),
        "nao_revisados": sum(b["enviados"] - b["comentados"] for b in linhas),
        "devia_avisar": sum(b["devia_avisar"] for b in linhas),
    }


def texto_limpo(html_text: str | None) -> str:
    # o texto do alerta e HTML do Telegram: tira as tags e desfaz o escape
    return html.unescape(re.sub(r"<[^>]+>", "", html_text or ""))


def _iso(d):
    return d.isoformat() if d else None


def _busca_dict(b: Search) -> dict:
    return {
        "id": b.id,
        "nome": b.name,
        "perfil": b.profile_key,
        "teto_eur": b.teto_eur,
        "margem_pct": b.margem_pct,
        "min_score": b.min_score,
        "variantes_permitidas": b.variantes_permitidas,
        "regras": b.regras,
    }


def exportar(session, dias=60, search_id=None) -> dict:
    corte = utcnow() - timedelta(days=dias)

    qb = select(Search).order_by(Search.id)
    if search_id:
        qb = qb.where(Search.id == search_id)
    buscas = session.execute(qb).scalars().all()

    qe = (
        select(Notification, Listing, Search)
        .outerjoin(Listing, Listing.id == Notification.listing_id)
        .outerjoin(Search, Search.id == Notification.search_id)
        .where(
            Notification.status == "sent",
            Notification.reason != "ops",
            or_(Notification.sent_at >= corte, Notification.comentario.is_not(None)),
        )
        .order_by(Notification.sent_at, Notification.id)
    )
    if search_id:
        qe = qe.where(Notification.search_id == search_id)
    env = []
    for n, lst, b in session.execute(qe).all():
        env.append(
            {
                "notification_id": n.id,
                "search_id": n.search_id,
                "busca": b.name if b else None,
                "listing_id": n.listing_id,
                "titulo": lst.title if lst else None,
                "descricao": lst.description if lst else None,
                "preco_no_alerta": n.price_at,
                "preco_atual": lst.price if lst else None,
                "status_do_anuncio": lst.status if lst else None,
                "score": n.score,
                "motivo": n.motivo,
                "texto": texto_limpo(n.text),
                "web_url": lst.web_url if lst else None,
                "enviado_em": _iso(n.sent_at),
                "comentario": n.comentario,
                "comentado_em": _iso(n.comentado_em),
                "revisao": "comentado" if n.comentario else NAO_REVISADO,
                "tem_foto": n.foto_status == "ok",
            }
        )

    base = (
        select(Silencio, Listing, Search)
        .join(Listing, Listing.id == Silencio.listing_id)
        .join(Search, Search.id == Silencio.search_id)
        .where(~_avisou_o_par())
    )
    if search_id:
        base = base.where(Silencio.search_id == search_id)
    marcado = or_(Silencio.comentario.is_not(None), Silencio.devia_avisar.is_not(None))
    cal = []
    for sl, lst, b in session.execute(
        base.where(
            marcado,
            or_(
                Silencio.atualizado_em >= corte,
                Silencio.comentado_em >= corte,
                Silencio.comentario.is_not(None),
            ),
        ).order_by(Silencio.atualizado_em, Silencio.id)
    ).all():
        cal.append(
            {
                "silencio_id": sl.id,
                "search_id": sl.search_id,
                "busca": b.name,
                "listing_id": sl.listing_id,
                "titulo": lst.title,
                "descricao": lst.description,
                "preco_gravado": sl.price_at,
                "preco_atual": lst.price,
                "status_do_anuncio": lst.status,
                "score": sl.score,
                "motivo": sl.motivo,
                "web_url": lst.web_url,
                "atualizado_em": _iso(sl.atualizado_em),
                "comentario": sl.comentario,
                "comentado_em": _iso(sl.comentado_em),
                "devia_avisar": sl.devia_avisar,
            }
        )

    resumo = session.execute(
        select(Search.name, Silencio.motivo, func.count())
        .join(Search, Search.id == Silencio.search_id)
        .where(
            ~_avisou_o_par(),
            Silencio.atualizado_em >= corte,
            Silencio.comentario.is_(None),
            Silencio.devia_avisar.is_(None),
            *([Silencio.search_id == search_id] if search_id else []),
        )
        .group_by(Search.name, Silencio.motivo)
        .order_by(Search.name, func.count().desc())
    ).all()
    return {
        "gerado_em": utcnow().isoformat(),
        "dias": dias,
        "buscas": [_busca_dict(b) for b in buscas],
        "enviados": env,
        "calados_marcados": cal,
        "calados_resumo": [{"busca": a, "motivo": m, "n": n} for a, m, n in resumo],
    }


def main(argv=None, cfg=None) -> int:
    ap = argparse.ArgumentParser(description="Exporta a revisao dos alertas")
    ap.add_argument("--dias", type=int, default=60)
    args = ap.parse_args(argv)
    if cfg is None:
        from app.config import load_config

        cfg = load_config()
    # NAO roda migracao: so le o banco que o app ja migrou
    sf = make_session_factory(make_engine(cfg.db_path))
    with sf() as s:
        print(json.dumps(exportar(s, dias=args.dias), ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
