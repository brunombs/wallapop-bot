"""Configuracoes editaveis em runtime (dashboard): token do Telegram, chat de erros, offsets."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Setting


def get_setting(session: Session, key: str, default: str = "") -> str:
    row = session.get(Setting, key)
    return row.value if row is not None else default


def set_setting(session: Session, key: str, value: str) -> None:
    """Grava uma chave SEM commit: quem chama decide quando fechar a transacao."""
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value


def set_settings(session: Session, valores: dict[str, str | None]) -> None:
    """Grava varias chaves num COMMIT so.

    O formulario de configuracao manda mais de dez campos de uma vez, e um
    commit por campo deixaria uma queda de banco no meio com metade do
    formulario salvo (a chave do Gemini gravada e a cadeia de modelos nao),
    sem rollback e sem aviso.

    Valor vazio ou None vira string vazia, que `valores_no_banco` ja trata como
    "nao definido": apagar o campo no painel devolve a procedencia ao `.env`.
    """
    for key, value in valores.items():
        set_setting(session, key, (value or "").strip())
    session.commit()
