"""Uma foto reduzida por alerta, em ARQUIVO ao lado do banco (nunca no banco)."""

import logging
import os
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import select

from app import espaco
from app.db import utcnow
from app.models import Notification

log = logging.getLogger(__name__)

PASTA = "fotos"
HOST_DO_CDN = "cdn.wallapop.com"
MAX_BYTES = 400_000  # W640 medido: 41-214 KB; acima disso e resposta estranha
TIMEOUT_S = 8
JANELA_DE_DOWNLOAD_H = 48  # alerta mais velho que isso nao baixa mais
DIAS_DE_FOTO = 60
POR_VOLTA = 2
CHAVE_ULTIMA_LIMPEZA = "fotos_ultima_limpeza"
TMP_VELHO_S = 3600


def pasta_de_fotos(cfg) -> Path:
    # ao lado do banco: em producao /app/data/fotos
    return Path(cfg.db_path).resolve().parent / PASTA


def caminho_da_foto(cfg, notification_id: int) -> Path:
    return pasta_de_fotos(cfg) / f"{int(notification_id)}.jpg"


def url_permitida(url: str | None) -> bool:
    # So o CDN de imagens do Wallapop: o painel redireciona para ela e o
    # worker baixa dela; qualquer outro host fica de fora.
    if not url:
        return False
    p = urlparse(url)
    return p.scheme == "https" and p.hostname == HOST_DO_CDN


def uso_em_disco(cfg) -> tuple[int, int]:
    # (arquivos, bytes) dos .jpg da pasta; (0, 0) se ela nao existe
    pasta = pasta_de_fotos(cfg)
    if not pasta.is_dir():
        return (0, 0)
    arquivos = list(pasta.glob("*.jpg"))
    return (len(arquivos), sum(a.stat().st_size for a in arquivos))


def cliente_padrao() -> httpx.Client:
    # ponto unico de criacao (o conftest troca por um sem rede)
    return httpx.Client(
        timeout=TIMEOUT_S, follow_redirects=False, headers={"User-Agent": "Mozilla/5.0"}
    )


def _baixar(http, url, destino: Path) -> bool:
    if not url_permitida(url):
        return False
    corpo = bytearray()
    try:
        with http.stream("GET", url) as r:
            tipo = r.headers.get("content-type", "")
            if r.status_code != 200 or not tipo.startswith("image/"):
                return False
            for pedaco in r.iter_bytes():
                corpo += pedaco
                if len(corpo) > MAX_BYTES:
                    return False
    except (httpx.HTTPError, OSError):
        return False
    if not corpo.startswith(b"\xff\xd8\xff"):  # so JPEG
        return False
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_suffix(".tmp")
        tmp.write_bytes(corpo)
        os.replace(tmp, destino)  # escrita atomica
    except OSError:
        return False
    return True


def baixar_pendentes(sf, cfg, http, limite: int = POR_VOLTA, agora=None) -> int:
    """Baixa a foto dos alertas ja ENVIADOS. Nunca segura sessao durante a rede."""
    agora = agora or utcnow()
    with sf() as s:
        linhas = s.execute(
            select(Notification.id, Notification.photo_url)
            .where(
                Notification.status == "sent",
                Notification.reason != "ops",
                Notification.photo_url.is_not(None),
                Notification.foto_status.is_(None),
                Notification.sent_at >= agora - timedelta(hours=JANELA_DE_DOWNLOAD_H),
            )
            .order_by(Notification.sent_at.desc())
            .limit(limite)
        ).all()
    resultados = [(nid, _baixar(http, url, caminho_da_foto(cfg, nid))) for nid, url in linhas]
    if not resultados:
        return 0
    with sf() as s:
        for nid, ok in resultados:
            row = s.get(Notification, nid)
            if row is not None:
                row.foto_status = "ok" if ok else "falhou"
        s.commit()
    return sum(1 for _, ok in resultados if ok)


def limpar_fotos(sf, cfg, agora=None) -> int:
    """Uma vez por dia: foto velha sem comentario, orfas e .tmp esquecido."""
    agora = agora or utcnow()
    with sf() as s:
        if espaco.em_repouso(s, CHAVE_ULTIMA_LIMPEZA, 24):
            return 0
        velhas = (
            s.execute(
                select(Notification).where(
                    Notification.foto_status == "ok",
                    Notification.sent_at < agora - timedelta(days=DIAS_DE_FOTO),
                    Notification.comentario.is_(None),
                )
            )
            .scalars()
            .all()
        )
        total = 0
        for n in velhas:
            try:
                caminho_da_foto(cfg, n.id).unlink(missing_ok=True)
            except OSError:
                continue
            n.foto_status = "apagada"
            total += 1
        s.flush()
        com_foto = set(
            s.execute(select(Notification.id).where(Notification.foto_status == "ok"))
            .scalars()
            .all()
        )
        pasta = pasta_de_fotos(cfg)
        if pasta.is_dir():
            for arq in list(pasta.glob("*.jpg")):
                try:
                    orfao = not arq.stem.isdigit() or int(arq.stem) not in com_foto
                    if orfao:
                        arq.unlink(missing_ok=True)
                        total += 1
                except OSError:
                    pass
            limite = time.time() - TMP_VELHO_S
            for arq in list(pasta.glob("*.tmp")):
                try:
                    if arq.stat().st_mtime < limite:
                        arq.unlink(missing_ok=True)
                        total += 1
                except OSError:
                    pass
        espaco.carimbar(s, CHAVE_ULTIMA_LIMPEZA)
        s.commit()
    return total
