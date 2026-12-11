import base64
import json
from pathlib import Path

from app.wallapop import cursor


def _token(payload: dict) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=")
    corpo = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=")
    return f"{header.decode()}.{corpo.decode()}.assinatura-falsa"


def test_decode_extrai_payload_sem_validar_assinatura():
    tok = _token({"params": {"nextPageParams": {"page_number": 3}}})
    assert cursor.decode(tok)["params"]["nextPageParams"]["page_number"] == 3


def test_remaining_documents_no_envelope_do_search_section():
    tok = _token(
        {"params": {"nextPageParams": {"pointers": {"ORGANIC": {"remaining_documents": 6512}}}}}
    )
    assert cursor.remaining_documents(tok) == 6512


def test_remaining_documents_no_ponteiro_organic_keywords():
    tok = _token(
        {
            "params": {
                "nextPageParams": {"pointers": {"ORGANIC_KEYWORDS": {"remaining_documents": 715}}}
            }
        }
    )
    assert cursor.remaining_documents(tok) == 715


def test_remaining_documents_ausente_vira_none_nunca_zero():
    tok = _token({"params": {"nextPageParams": {"offset": 0}}})
    assert cursor.remaining_documents(tok) is None


def test_token_lixo_vira_none_sem_excecao():
    assert cursor.decode("nao-e-um-jwt") is None
    assert cursor.remaining_documents("nao-e-um-jwt") is None


def test_cursor_da_fixture_real_decodifica():
    raw = json.loads(Path("tests/fixtures/search_page_full.json").read_text())
    tok = raw["meta"]["next_page"]
    assert cursor.decode(tok) is not None
