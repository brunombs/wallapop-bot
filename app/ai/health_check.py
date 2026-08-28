"""Verificacao manual dos modelos configurados para a API Gemini."""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.ai.providers import parse_chain
from app.config import Config


GEMINI_MODELS_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models"
)


class GeminiModelCheckError(RuntimeError):
    """A listagem de modelos falhou e o resultado nao e confiavel."""


@dataclass(frozen=True)
class GeminiModelHealthReport:
    """Comparacao entre a configuracao local e os modelos da conta.

    ``quota_limits`` permanece ``None`` porque o endpoint ListModels informa
    capacidades do modelo, mas nao as cotas/RPD da conta associada a chave.
    """

    configured_models: tuple[str, ...]
    account_models: tuple[str, ...]
    stale_models: tuple[str, ...]
    quota_limits: dict[str, object] | None = None


def _configured_model_names(config: Config) -> tuple[str, ...]:
    specs = (
        parse_chain(config.gemini_analyze_models)
        + parse_chain(config.gemini_confirm_models)
    )
    # Um modelo pode participar das duas cadeias; preserve a primeira ordem.
    return tuple(dict.fromkeys(spec.name for spec in specs))


def check_gemini_models(
    config: Config,
    http=None,
) -> GeminiModelHealthReport:
    """Lista os modelos visiveis para a chave e aponta nomes defasados.

    O cliente HTTP e injetavel para permitir testes sem rede. Erros de rede,
    HTTP ou resposta malformada levantam ``GeminiModelCheckError``: uma falha
    de consulta nunca e apresentada como se todos os modelos existissem.
    """

    owns_client = http is None
    client = http if http is not None else httpx.Client(timeout=30)
    account_models: set[str] = set()
    seen_page_tokens: set[str] = set()
    page_token: str | None = None

    try:
        while True:
            params = {"key": config.gemini_api_key}
            if page_token:
                params["pageToken"] = page_token

            try:
                response = client.get(GEMINI_MODELS_URL, params=params)
            except httpx.HTTPError as exc:
                # Nao inclua o texto da excecao: clientes HTTP costumam
                # carregar a URL completa, que neste caso contem a chave.
                raise GeminiModelCheckError(
                    "erro de rede ao listar modelos Gemini "
                    f"({type(exc).__name__})"
                ) from None

            if response.status_code != 200:
                raise GeminiModelCheckError(
                    "falha ao listar modelos Gemini: "
                    f"HTTP {response.status_code}"
                )

            try:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise TypeError("resposta nao e um objeto")
                models = payload.get("models", [])
                if not isinstance(models, list):
                    raise TypeError("campo models nao e uma lista")
                for model in models:
                    if not isinstance(model, dict):
                        raise TypeError("item de models nao e um objeto")
                    name = model.get("name")
                    if not isinstance(name, str) or not name.startswith(
                        "models/"
                    ) or not name.removeprefix("models/"):
                        raise TypeError("modelo sem nome canonico")
                    account_models.add(name.removeprefix("models/"))
                next_page_token = payload.get("nextPageToken")
                if next_page_token is not None and not isinstance(
                    next_page_token, str
                ):
                    raise TypeError("nextPageToken nao e texto")
            except (AttributeError, TypeError, ValueError) as exc:
                raise GeminiModelCheckError(
                    "resposta invalida ao listar modelos Gemini"
                ) from exc

            if not next_page_token:
                break
            if next_page_token in seen_page_tokens:
                raise GeminiModelCheckError(
                    "paginacao invalida ao listar modelos Gemini: "
                    "nextPageToken repetido"
                )
            seen_page_tokens.add(next_page_token)
            page_token = next_page_token
    finally:
        if owns_client:
            client.close()

    configured_models = _configured_model_names(config)
    stale_models = tuple(
        name for name in configured_models if name not in account_models
    )
    return GeminiModelHealthReport(
        configured_models=configured_models,
        account_models=tuple(sorted(account_models)),
        stale_models=stale_models,
    )
