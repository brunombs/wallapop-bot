"""Apagar uma busca DE VEZ, com tudo o que so existe por causa dela.

Arquivar (`/searches/{id}/archive`) esconde a busca e guarda o historico.
Apagar e para quando o dono desistiu do produto e quer o banco limpo.

O que sai:
- a busca e as versoes locais dela (`Search.origem_id`), que sao a mesma
  familia e nao tem sentido sem a mae;
- os vinculos anuncio-busca (`listing_searches`), os avisos e os silencios
  (calados) delas;
- os anuncios que NENHUMA outra busca cobre, com historico de preco,
  analises, avisos e segunda olhada;
- os vendedores que so apareciam nesses anuncios (cache do vendedor).

O que fica: anuncio que outra busca tambem cobre (ele e global; so perde o
vinculo com a busca apagada) e vendedor que ainda tem anuncio no banco.

ANTES de apagar, os alertas comentados e os calados marcados da familia vao
para `<pasta do banco>/comentarios-arquivados/busca-<id>-<data>.json` (mesmo
formato do export da revisao): apagar a busca nao pode perder o que o dono
escreveu. Sem comentario nem marca, nao ha arquivo. Se a gravacao falhar, nada
e apagado.

Tudo numa transacao so: ou sai tudo, ou nada.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, or_, select

from app.db import utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
    SegundaOlhada,
    Seller,
    Silencio,
)

# SQLite limita o numero de parametros por consulta; lotes evitam o teto.
_LOTE = 500


@dataclass
class Apagado:
    buscas: int = 0
    anuncios: int = 0
    vinculos: int = 0
    analises: int = 0
    avisos: int = 0
    precos: int = 0
    vendedores: int = 0
    silencios: int = 0
    arquivo: str | None = None


def ids_da_familia(session, search_id: int) -> list[int]:
    """A busca e as versoes locais dela (mae primeiro)."""
    filhas = session.execute(select(Search.id).where(Search.origem_id == search_id)).scalars().all()
    return [search_id, *filhas]


def _em_lotes(ids: list):
    for i in range(0, len(ids), _LOTE):
        yield ids[i : i + _LOTE]


def _texto_limpo(texto: str | None) -> str:
    """O texto do alerta e HTML do Telegram; o arquivo guarda so o texto."""
    return html.unescape(re.sub(r"<[^>]+>", "", texto or ""))


def _item(listing: Listing | None, search: Search | None, **extra) -> dict:
    return {
        "search_id": search.id if search else None,
        "busca": search.name if search else None,
        "listing_id": listing.id if listing else None,
        "titulo": listing.title if listing else None,
        "descricao": listing.description if listing else None,
        "preco_atual": listing.price if listing else None,
        "status_do_anuncio": listing.status if listing else None,
        "web_url": listing.web_url if listing else None,
        **extra,
    }


def arquivar_comentarios(session, familia: list[int]) -> str | None:
    """Grava em JSON os alertas comentados e os calados marcados da familia.

    Devolve o caminho do arquivo, ou None se nao havia nada a guardar. Roda
    ANTES de qualquer delete; se falhar, a excecao sobe e nada e apagado.
    """
    alertas = session.execute(
        select(Notification, Listing, Search)
        .outerjoin(Listing, Listing.id == Notification.listing_id)
        .outerjoin(Search, Search.id == Notification.search_id)
        .where(Notification.search_id.in_(familia), Notification.comentario.is_not(None))
        .order_by(Notification.id)
    ).all()
    calados = session.execute(
        select(Silencio, Listing, Search)
        .join(Listing, Listing.id == Silencio.listing_id)
        .join(Search, Search.id == Silencio.search_id)
        .where(
            Silencio.search_id.in_(familia),
            or_(Silencio.comentario.is_not(None), Silencio.devia_avisar.is_not(None)),
        )
        .order_by(Silencio.id)
    ).all()
    if not alertas and not calados:
        return None
    agora = utcnow()
    buscas = session.execute(select(Search).where(Search.id.in_(familia))).scalars().all()
    dados = {
        "gerado_em": agora.isoformat(),
        "motivo": "busca apagada",
        "buscas": [
            {
                "id": b.id,
                "nome": b.name,
                "perfil": b.profile_key,
                "teto_eur": b.teto_eur,
                "margem_pct": b.margem_pct,
                "min_score": b.min_score,
                "variantes_permitidas": b.variantes_permitidas,
                "regras": b.regras,
            }
            for b in buscas
        ],
        "enviados": [
            _item(
                lst,
                srch,
                notification_id=n.id,
                preco_no_alerta=n.price_at,
                score=n.score,
                motivo=n.motivo,
                texto=_texto_limpo(n.text),
                enviado_em=n.sent_at,
                comentario=n.comentario,
                comentado_em=n.comentado_em,
                tem_foto=n.foto_status == "ok",
            )
            for n, lst, srch in alertas
        ],
        "calados_marcados": [
            _item(
                lst,
                srch,
                silencio_id=x.id,
                preco_no_alerta=x.price_at,
                score=x.score,
                motivo=x.motivo,
                devia_avisar=x.devia_avisar,
                comentario=x.comentario,
                comentado_em=x.comentado_em,
            )
            for x, lst, srch in calados
        ],
    }
    pasta = Path(session.get_bind().url.database).parent / "comentarios-arquivados"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"busca-{familia[0]}-{agora:%Y%m%d-%H%M%S}.json"
    destino.write_text(
        json.dumps(dados, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    return str(destino)


def apagar_busca(session, search_id: int) -> Apagado | None:
    """Apaga a busca e o que e so dela. Devolve as contagens, ou None se
    a busca nao existe. Faz o commit."""
    if session.get(Search, search_id) is None:
        return None
    familia = ids_da_familia(session, search_id)
    r = Apagado(buscas=len(familia))
    # Antes de qualquer delete: o que o dono escreveu nao pode se perder.
    r.arquivo = arquivar_comentarios(session, familia)

    # Anuncios da familia que nenhuma busca de FORA cobre.
    da_familia = set(
        session.execute(
            select(ListingSearch.listing_id).where(ListingSearch.search_id.in_(familia))
        )
        .scalars()
        .all()
    )
    de_fora = set(
        session.execute(
            select(ListingSearch.listing_id).where(ListingSearch.search_id.not_in(familia))
        )
        .scalars()
        .all()
    )
    exclusivos = sorted(da_familia - de_fora)

    vendedores = set()
    for lote in _em_lotes(exclusivos):
        vendedores.update(
            session.execute(
                select(Listing.seller_id).where(
                    Listing.id.in_(lote), Listing.seller_id.is_not(None)
                )
            )
            .scalars()
            .all()
        )

    # Avisos: os da familia (mesmo de anuncio que fica) e os dos anuncios
    # que saem (podem ter search_id NULL ou de busca ja apagada).
    r.avisos += session.execute(
        delete(Notification).where(Notification.search_id.in_(familia))
    ).rowcount
    # Silencios tem FK para listing e search: saem antes de ambos.
    r.silencios += session.execute(delete(Silencio).where(Silencio.search_id.in_(familia))).rowcount
    for lote in _em_lotes(exclusivos):
        r.avisos += session.execute(
            delete(Notification).where(Notification.listing_id.in_(lote))
        ).rowcount
        r.silencios += session.execute(
            delete(Silencio).where(Silencio.listing_id.in_(lote))
        ).rowcount
        session.execute(delete(SegundaOlhada).where(SegundaOlhada.listing_id.in_(lote)))
        r.analises += session.execute(
            delete(Analysis).where(Analysis.listing_id.in_(lote))
        ).rowcount
        r.precos += session.execute(
            delete(PricePoint).where(PricePoint.listing_id.in_(lote))
        ).rowcount

    r.vinculos = session.execute(
        delete(ListingSearch).where(ListingSearch.search_id.in_(familia))
    ).rowcount
    for lote in _em_lotes(exclusivos):
        r.anuncios += session.execute(delete(Listing).where(Listing.id.in_(lote))).rowcount

    # Vendedor so sai se nao sobrou anuncio nenhum dele no banco.
    orfaos = []
    for lote in _em_lotes(sorted(vendedores)):
        ainda_usados = set(
            session.execute(select(Listing.seller_id).where(Listing.seller_id.in_(lote)))
            .scalars()
            .all()
        )
        orfaos.extend(v for v in lote if v not in ainda_usados)
    for lote in _em_lotes(orfaos):
        r.vendedores += session.execute(delete(Seller).where(Seller.id.in_(lote))).rowcount

    # Filhas antes da mae (nao ha FK em origem_id, mas a ordem e a natural).
    session.execute(delete(Search).where(Search.id.in_(familia[1:])))
    session.execute(delete(Search).where(Search.id == search_id))
    session.commit()
    return r
