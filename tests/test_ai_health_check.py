from dataclasses import replace

import httpx
import pytest

from app.ai.health_check import GeminiModelCheckError, check_gemini_models


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None):
        self.calls.append({"url": url, "params": params or {}})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _listed_model(name):
    return {
        "name": f"models/{name}",
        "version": "001",
        "displayName": name,
        "description": "Modelo disponivel para testes.",
        "inputTokenLimit": 1_048_576,
        "outputTokenLimit": 8_192,
        "supportedGenerationMethods": ["generateContent"],
    }


def test_modelos_configurados_listados_nao_geram_alerta(cfg):
    config = replace(
        cfg,
        gemini_api_key="chave-de-teste",
        gemini_analyze_models="gemini-ok:500:4",
        gemini_confirm_models="gemini-confirm:20:12",
    )
    http = _FakeHttp([
        _Response(200, {
            "models": [_listed_model("gemini-ok")],
            "nextPageToken": "pagina-2",
        }),
        _Response(200, {
            "models": [_listed_model("gemini-confirm")],
        }),
    ])

    report = check_gemini_models(config, http=http)

    assert report.stale_models == ()
    assert report.configured_models == ("gemini-ok", "gemini-confirm")
    assert report.account_models == ("gemini-confirm", "gemini-ok")
    assert report.quota_limits is None
    assert http.calls == [
        {
            "url": "https://generativelanguage.googleapis.com/v1beta/models",
            "params": {"key": "chave-de-teste"},
        },
        {
            "url": "https://generativelanguage.googleapis.com/v1beta/models",
            "params": {"key": "chave-de-teste", "pageToken": "pagina-2"},
        },
    ]


def test_modelo_configurado_ausente_aparece_como_defasado(cfg):
    config = replace(
        cfg,
        gemini_api_key="chave-de-teste",
        gemini_analyze_models="gemini-ok:500:4,gemini-antigo:500:4",
        gemini_confirm_models="gemini-ok:20:12",
    )
    http = _FakeHttp([_Response(200, {
        "models": [_listed_model("gemini-ok")],
    })])

    report = check_gemini_models(config, http=http)

    assert report.stale_models == ("gemini-antigo",)


def test_erro_http_da_listagem_e_explicito(cfg):
    config = replace(
        cfg,
        gemini_api_key="chave-de-teste",
        gemini_analyze_models="gemini-ok:500:4",
        gemini_confirm_models="",
    )
    http = _FakeHttp([_Response(403, {
        "error": {"code": 403, "message": "API key not valid"},
    })])

    with pytest.raises(GeminiModelCheckError, match="HTTP 403"):
        check_gemini_models(config, http=http)


def test_erro_de_rede_nao_expoe_a_chave(cfg):
    config = replace(
        cfg,
        gemini_api_key="segredo-nao-pode-vazar",
        gemini_analyze_models="gemini-ok:500:4",
        gemini_confirm_models="",
    )
    http = _FakeHttp([
        httpx.ConnectError("falhou ?key=segredo-nao-pode-vazar"),
    ])

    with pytest.raises(GeminiModelCheckError) as exc:
        check_gemini_models(config, http=http)

    assert "segredo-nao-pode-vazar" not in str(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is True


def test_resposta_sem_nome_de_modelo_falha_em_vez_de_gerar_alerta_falso(cfg):
    config = replace(
        cfg,
        gemini_api_key="chave-de-teste",
        gemini_analyze_models="gemini-ok:500:4",
        gemini_confirm_models="",
    )
    http = _FakeHttp([_Response(200, {
        "models": [{"displayName": "sem nome canonico"}],
    })])

    with pytest.raises(GeminiModelCheckError, match="resposta invalida"):
        check_gemini_models(config, http=http)


def test_token_de_paginacao_repetido_falha_sem_entrar_em_loop(cfg):
    config = replace(
        cfg,
        gemini_api_key="chave-de-teste",
        gemini_analyze_models="gemini-ok:500:4",
        gemini_confirm_models="",
    )
    http = _FakeHttp([
        _Response(200, {"models": [], "nextPageToken": "repetido"}),
        _Response(200, {"models": [], "nextPageToken": "repetido"}),
    ])

    with pytest.raises(GeminiModelCheckError, match="paginacao invalida"):
        check_gemini_models(config, http=http)
