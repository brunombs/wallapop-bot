"""Free Gemini model chains with daily quotas persisted in the database.

When every model fails, the batch returns to the queue without spending an attempt.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.config import Config
from app.db import utcnow
from app.models import AiUso, ProviderState

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
)

logger = logging.getLogger(__name__)

# Arbitrary default, not measured.
_BACKOFF_PADRAO_S = 60.0
_BACKOFF_MIN_S = 1.0

# A revoked or invalid key does not deserve a quick retry.
_BACKOFF_AUTENTICACAO_S = 900.0

# Overload (5xx, timeout) doubles the backoff on each consecutive failure:
# Google still charges these calls against the daily quota. The cap is short
# because a stalled listing delays its alert.
_SOBRECARGA = {"http_500", "http_503", "timeout"}
_BACKOFF_SOBRECARGA_MAX_S = 300.0

# Each provider resets its daily quota at midnight in its own timezone.
_FUSO_DA_COTA = {
    "gemini": ZoneInfo("America/Los_Angeles"),
}


def dia_da_cota(provider: str, agora: datetime | None = None) -> str:
    """Current quota day (YYYY-MM-DD) in the provider's reset timezone."""
    if agora is None:
        agora = datetime.now(UTC)
    elif agora.tzinfo is None:
        agora = agora.replace(tzinfo=UTC)
    fuso = _FUSO_DA_COTA.get(provider, UTC)
    return agora.astimezone(fuso).strftime("%Y-%m-%d")


class ProviderError(Exception):
    pass


class AllProvidersExhausted(ProviderError):
    """No model answered. Carries the cause per model, so an invalid key is
    not reported as an exhausted quota.
    """

    def __init__(self, message: str = "", motivos: dict | None = None):
        super().__init__(message or "nenhum modelo de IA disponivel agora")
        # model -> (cause, detail); cause is "cota" or "provedor"
        self.motivos: dict[str, tuple[str, str]] = dict(motivos or {})

    @property
    def falhas_de_provedor(self) -> dict[str, str]:
        """Models that failed due to a provider error (key, network, 5xx)."""
        return {
            modelo: detalhe for modelo, (causa, detalhe) in self.motivos.items() if causa != "cota"
        }


class MalformedResponse(ProviderError):
    """A paid response that is unusable.

    `motivo` is the usage counter key: "malformada" (invalid JSON or schema),
    "cortada" (MAX_TOKENS) or "sem_texto" (SAFETY, RECITATION...).
    """

    def __init__(
        self, model: str, message: str = "", *, motivo: str = "malformada", uso: dict | None = None
    ):
        super().__init__(message or f"resposta malformada de {model}")
        self.model = model
        self.motivo = motivo
        self.uso = uso or {}


class _QuotaExceeded(Exception):
    pass


class _Transient(Exception):
    """Failure that sidelines the model for a while (in-memory backoff).

    The message keeps the provider's short text: "HTTP 503" alone does not
    distinguish overload from a disabled model.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_s: float | None = None,
        retry_source: str | None = None,
        motivo: str = "rede",
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.retry_source = retry_source
        self.motivo = motivo


# Max detail length stored in logs and `ai_uso`.
_DETALHE_MAX = 160
_CHAVE_NA_URL_RE = re.compile(r"key=[^&\s'\"]+")


def _limpar_detalhe(texto, segredos=()) -> str:
    """One short line, without the API key (Gemini puts it in the URL)."""
    limpo = _CHAVE_NA_URL_RE.sub("key=***", " ".join(str(texto or "").split()))
    for segredo in segredos:
        if segredo:
            limpo = limpo.replace(segredo, "***")
    return limpo[:_DETALHE_MAX]


def _mensagem_do_provedor(resp) -> str:
    """Provider's short error message (`error.message`)."""
    try:
        dados = resp.json()
    except Exception:  # noqa: BLE001 - error body can be anything
        dados = None
    mensagem = ""
    if isinstance(dados, dict):
        erro = dados.get("error")
        if isinstance(erro, dict):
            mensagem = str(erro.get("message") or "")
        elif isinstance(erro, str):
            mensagem = erro
    if not mensagem:
        mensagem = str(getattr(resp, "text", "") or "")
    return " ".join(mensagem.split())[:_DETALHE_MAX]


def _erro_de_rede(exc: Exception) -> _Transient:
    # Exception name only: httpx messages may include the URL, which holds the key.
    motivo = "timeout" if isinstance(exc, httpx.TimeoutException) else "rede"
    return _Transient(f"rede: {type(exc).__name__}", motivo=motivo)


def _inteiro(valor) -> int:
    try:
        return max(0, int(valor or 0))
    except (TypeError, ValueError):
        return 0


def _gravar_uso(
    sf,
    *,
    dia: str,
    modelo: str,
    cadeia: str,
    resultado: str,
    segundos: float,
    uso: dict | None,
    detalhe: str | None,
    anuncios: int = 0,
) -> None:
    """Add one call to `ai_uso` (atomic upsert; worker and panel both write)."""
    uso = uso or {}
    agora = utcnow()
    stmt = sqlite_insert(AiUso).values(
        dia=dia,
        modelo=modelo,
        cadeia=cadeia,
        resultado=resultado,
        n=1,
        tokens_entrada=_inteiro(uso.get("entrada")),
        tokens_saida=_inteiro(uso.get("saida")),
        tokens_pensamento=_inteiro(uso.get("pensamento")),
        tokens_cache=_inteiro(uso.get("cache")),
        anuncios=_inteiro(anuncios),
        segundos=max(0.0, float(segundos)),
        segundos_max=max(0.0, float(segundos)),
        ultimo_detalhe=detalhe,
        ultimo_em=agora,
    )
    novo = stmt.excluded
    stmt = stmt.on_conflict_do_update(
        index_elements=["dia", "modelo", "cadeia", "resultado"],
        set_={
            "n": AiUso.n + 1,
            "tokens_entrada": AiUso.tokens_entrada + novo.tokens_entrada,
            "tokens_saida": AiUso.tokens_saida + novo.tokens_saida,
            "tokens_pensamento": (AiUso.tokens_pensamento + novo.tokens_pensamento),
            "tokens_cache": AiUso.tokens_cache + novo.tokens_cache,
            "anuncios": AiUso.anuncios + novo.anuncios,
            "segundos": AiUso.segundos + novo.segundos,
            "segundos_max": func.max(AiUso.segundos_max, novo.segundos_max),
            "ultimo_detalhe": func.coalesce(novo.ultimo_detalhe, AiUso.ultimo_detalhe),
            "ultimo_em": novo.ultimo_em,
        },
    )
    with sf() as s:
        s.execute(stmt)
        s.commit()


def uso_de_ia_hoje(session, provedores: dict[str, str]) -> dict[str, dict]:
    """Today's results per model across all chains.

    `provedores` maps model -> provider, so each model uses its own quota day.
    """
    saida: dict[str, dict] = {}
    for modelo, provedor in provedores.items():
        linhas = (
            session.execute(
                select(AiUso).where(AiUso.modelo == modelo, AiUso.dia == dia_da_cota(provedor))
            )
            .scalars()
            .all()
        )
        resumo = {
            "ok": 0,
            "falhas": {},
            "tokens_entrada": 0,
            "tokens_saida": 0,
            "tokens_pensamento": 0,
            "segundos_ok": None,
            "segundos_max_ok": None,
            "ultimo_motivo": None,
            "ultimo_detalhe": None,
            "ultimo_em": None,
        }
        segundos_ok = 0.0
        for linha in linhas:
            resumo["tokens_entrada"] += linha.tokens_entrada
            resumo["tokens_saida"] += linha.tokens_saida
            resumo["tokens_pensamento"] += linha.tokens_pensamento
            if linha.resultado == "ok":
                resumo["ok"] += linha.n
                segundos_ok += linha.segundos
                resumo["segundos_max_ok"] = max(
                    resumo["segundos_max_ok"] or 0.0, linha.segundos_max
                )
                continue
            resumo["falhas"][linha.resultado] = resumo["falhas"].get(linha.resultado, 0) + linha.n
            if linha.ultimo_em is not None and (
                resumo["ultimo_em"] is None or linha.ultimo_em > resumo["ultimo_em"]
            ):
                resumo["ultimo_em"] = linha.ultimo_em
                resumo["ultimo_motivo"] = linha.resultado
                resumo["ultimo_detalhe"] = linha.ultimo_detalhe
        if resumo["ok"]:
            resumo["segundos_ok"] = segundos_ok / resumo["ok"]
        saida[modelo] = resumo
    return saida


@dataclass(frozen=True)
class ModelSpec:
    name: str
    rpd: int
    interval_s: float
    provider: str = "gemini"
    chain_id: str = field(default="default", compare=False)
    # Gemini `thinkingLevel`; None = model default
    pensamento: str | None = field(default=None, compare=False)


# Values Gemini accepts for `thinkingLevel`.
NIVEIS_DE_PENSAMENTO = ("minimal", "low", "medium", "high")


def parse_chain(raw: str, chain_id: str = "default") -> list[ModelSpec]:
    """Parse `model:rpd:interval[:level]`, comma separated.

    A numeric fourth field is a legacy format and ignored; unknown text is an
    error so a typo in the panel does not silently mean "no level".
    """
    specs: list[ModelSpec] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(":")
        if len(fields) < 3:
            raise ValueError(f"cadeia invalida: '{part}' (esperado modelo:rpd:intervalo[:nivel])")
        pensamento = None
        extra = fields[3].strip().lower() if len(fields) > 3 else ""
        if extra and not extra.isdigit():
            if extra not in NIVEIS_DE_PENSAMENTO:
                raise ValueError(
                    f"nivel de raciocinio invalido em '{part}' (use "
                    f"{', '.join(NIVEIS_DE_PENSAMENTO)})"
                )
            pensamento = extra
        specs.append(
            ModelSpec(
                name=fields[0],
                rpd=int(fields[1]),
                interval_s=float(fields[2]),
                provider="gemini",
                chain_id=chain_id,
                pensamento=pensamento,
            )
        )
    return specs


def _headers_normalizados(resp) -> dict[str, str]:
    headers = getattr(resp, "headers", None) or {}
    try:
        return {str(nome).lower(): str(valor).strip() for nome, valor in headers.items()}
    except (AttributeError, TypeError, ValueError):
        return {}


def _numero_nao_negativo(valor: str | None) -> float | None:
    if valor is None:
        return None
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numero) or numero < 0:
        return None
    return numero


def _retry_after_segundos(valor: str | None, agora: datetime) -> float | None:
    segundos = _numero_nao_negativo(valor)
    if segundos is not None:
        return segundos
    if not valor:
        return None
    try:
        data = parsedate_to_datetime(valor)
    except (TypeError, ValueError, OverflowError):
        return None
    if data.tzinfo is None:
        data = data.replace(tzinfo=UTC)
    if agora.tzinfo is None:
        agora = agora.replace(tzinfo=UTC)
    return max(0.0, (data - agora).total_seconds())


def _dica_de_recuo(resp, agora: datetime) -> tuple:
    headers = _headers_normalizados(resp)
    retry_after = _retry_after_segundos(headers.get("retry-after"), agora)
    if retry_after is not None:
        return retry_after, "Retry-After"
    return None, None


def _tempo_de_recuo(exc: _Transient) -> tuple[float, str]:
    if exc.retry_after_s is not None:
        segundos = max(_BACKOFF_MIN_S, exc.retry_after_s)
        return segundos, exc.retry_source or "cabecalho do provedor"
    if exc.status_code in {401, 403}:
        return _BACKOFF_AUTENTICACAO_S, "constante 401/403"
    return _BACKOFF_PADRAO_S, "constante padrao"


def _valores_json(text: str) -> list:
    """Every complete JSON value in the text, in order, skipping anything else.

    Decodes from each `{` or `[`; delimiters that do not start valid JSON are skipped.
    """
    decoder = json.JSONDecoder()
    valores: list = []
    i = 0
    while True:
        posicoes = [p for p in (text.find("{", i), text.find("[", i)) if p != -1]
        if not posicoes:
            return valores
        inicio = min(posicoes)
        try:
            valor, i = decoder.raw_decode(text, inicio)
        except ValueError:
            i = inicio + 1
            continue
        valores.append(valor)


def _extract_json(text: str):
    """The JSON object or array in the text, even inside a code fence.

    Whichever value starts first wins, so an array of objects is not read as
    its first object. Several consecutive objects (one per line, as Gemma
    answers) become a list.
    """
    valores = _valores_json(text)
    if not valores:
        raise ValueError("sem JSON no texto")
    if len(valores) > 1 and all(isinstance(v, dict) for v in valores):
        return valores
    return valores[0]


# Keys a model without `responseSchema` commonly wraps the requested list in.
_CHAVES_DE_EMBRULHO = ("items", "results", "data", "anuncios", "ads")


def _desembrulhar(parsed):
    """The requested list, bare or wrapped in an object.

    An object with no known key raises instead of returning [], so the batch
    goes back to the queue rather than burning an attempt for every listing.
    """
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        for chave in _CHAVES_DE_EMBRULHO:
            if isinstance(parsed.get(chave), list):
                return parsed[chave]
        raise ValueError(f"objeto sem lista reconhecivel (chaves: {sorted(parsed)[:5]})")
    raise ValueError("resposta que nao e lista nem objeto")


_TIPOS_PYTHON = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "number": (int, float),
    "integer": int,
}


def _tipo_confere(valor, tipo) -> bool:
    if tipo not in _TIPOS_PYTHON:
        return True
    # bool is a subclass of int, but True is not a number here.
    if tipo in ("number", "integer") and isinstance(valor, bool):
        return False
    return isinstance(valor, _TIPOS_PYTHON[tipo])


def _validar_schema(valor, schema: dict, caminho: str = "$") -> None:
    """Validate the JSON Schema subset used by the project's contracts.

    The model may ignore `responseSchema`; a missing required field would
    otherwise reach the domain as None (e.g. `is_target` becoming False).
    """
    tipo = schema.get("type")
    if not _tipo_confere(valor, tipo):
        raise ValueError(f"{caminho}: esperado {tipo}")

    if "enum" in schema and valor not in schema["enum"]:
        raise ValueError(f"{caminho}: valor fora do enum")

    if tipo == "object":
        ausentes = [campo for campo in schema.get("required", []) if campo not in valor]
        if ausentes:
            raise ValueError(f"{caminho}: campos obrigatorios ausentes: {', '.join(ausentes)}")
        for campo, regra in schema.get("properties", {}).items():
            if campo in valor:
                _validar_schema(valor[campo], regra, f"{caminho}.{campo}")
    elif tipo == "array" and isinstance(schema.get("items"), dict):
        for indice, item in enumerate(valor):
            _validar_schema(item, schema["items"], f"{caminho}[{indice}]")


def _ler_resposta(modelo: str, text: str, uso: dict, schema: dict | None):
    """The answer parsed and validated, or `MalformedResponse`."""
    try:
        data = _extract_json(text)
        espera_lista = (schema or {}).get("type") == "array"
        resultado = _desembrulhar(data) if espera_lista else data
        if schema is not None:
            _validar_schema(resultado, schema)
    except ValueError as exc:
        # Include the start of the response in the log and `error`.
        inicio = " ".join(text.split())[:160]
        raise MalformedResponse(
            modelo,
            f"{modelo}: {exc} | finishReason={uso.get('fim') or '?'} | inicio: {inicio!r}",
            uso=uso,
        ) from None
    return resultado


def _corpo_gemini(
    spec: ModelSpec, system: str, user: str, schema: dict | None, max_saida: int | None
) -> dict:
    is_gemma = spec.name.startswith("gemma")
    text = f"{system}\n\n{user}" if is_gemma else user
    body: dict = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        # No temperature/top_p/top_k: newer Gemini models reject them.
        "generationConfig": {"responseMimeType": "application/json"},
    }
    if spec.pensamento:
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": spec.pensamento}
    # Thinking tokens share this cap, so only set it for minimal thinking.
    if max_saida and spec.pensamento in (None, "minimal"):
        body["generationConfig"]["maxOutputTokens"] = max_saida
    # Gemma has no system instruction; it is prepended to the text above.
    if not is_gemma:
        body["system_instruction"] = {"parts": [{"text": system}]}
    if schema is not None:
        body["generationConfig"]["responseSchema"] = schema
    return body


def _erro_http(resp, agora: datetime) -> Exception:
    """The exception for a non-200 answer."""
    status = resp.status_code
    if status == 429 and "perday" in resp.text.lower().replace(" ", ""):
        return _QuotaExceeded(_mensagem_do_provedor(resp))
    # 400/401/403 land here too; the detail lets the panel say "check the key".
    prefixo, motivo = (
        ("HTTP 429 (limite por minuto)", "http_429_minuto")
        if status == 429
        else (f"HTTP {status}", f"http_{status}")
    )
    espera, origem = _dica_de_recuo(resp, agora)
    return _Transient(
        _com_mensagem(prefixo, resp),
        status_code=status,
        retry_after_s=espera,
        retry_source=origem,
        motivo=motivo,
    )


def _texto_da_resposta(modelo: str, resp) -> tuple[str, dict]:
    """(text, token usage) from a 200 answer."""
    try:
        data = resp.json()
    except ValueError as exc:
        raise MalformedResponse(modelo, "resposta HTTP do Gemini nao e JSON") from exc
    uso = _uso_gemini(data)
    try:
        candidato = data["candidates"][0]
        partes = candidato.get("content", {}).get("parts") or []
        fim = candidato.get("finishReason") or "?"
    except (KeyError, IndexError, TypeError, AttributeError):
        raise MalformedResponse(
            modelo, "resposta do Gemini sem texto", motivo="sem_texto", uso=uso
        ) from None
    uso["fim"] = fim
    # Join all text parts except thoughts: in thinking models part 0 is the
    # thought and the JSON comes later.
    texto = "".join(
        p["text"]
        for p in partes
        if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")
    )
    if fim == "MAX_TOKENS":
        # Otherwise truncated JSON shows up as a generic "Expecting ','".
        raise MalformedResponse(
            modelo,
            f"{modelo}: resposta cortada no limite de tokens "
            f"(finishReason=MAX_TOKENS, {len(texto)} caracteres); o lote e "
            "grande demais para ele",
            motivo="cortada",
            uso=uso,
        )
    if not texto:
        raise MalformedResponse(
            modelo,
            f"resposta do Gemini sem texto (finishReason={fim})",
            motivo="sem_texto",
            uso=uso,
        )
    return texto, uso


# One lock per model for the whole process, not per pool: the LLM is called
# from several threads and the pool is rebuilt when the key changes. Without
# it, two threads could break the call interval and lose quota counts.
# RLock because `_count` also takes it and is called inside the section.
_TRAVAS_POR_MODELO: dict[str, threading.RLock] = {}
_TRAVA_DAS_TRAVAS = threading.Lock()


def _trava_do_modelo(nome: str) -> threading.RLock:
    with _TRAVA_DAS_TRAVAS:
        return _TRAVAS_POR_MODELO.setdefault(nome, threading.RLock())


class ProviderPool:
    def __init__(
        self, cfg: Config, sf, http=None, sleep=time.sleep, clock=time.monotonic, wall_clock=None
    ):
        self._cfg = cfg
        self._sf = sf
        self._http = http
        self._sleep = sleep
        self._clock = clock
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))
        self._last_call: dict[str, float] = {}
        self._disabled_until: dict[tuple[str, str], float] = {}
        # consecutive overload failures, so the backoff grows
        self._seguidas: dict[tuple[str, str], int] = {}

    @property
    def cfg(self) -> Config:
        """The config this pool was built with (the worker compares signatures)."""
        return self._cfg

    def _client(self):
        if self._http is None:
            self._http = httpx.Client(timeout=90)
        return self._http

    @property
    def chain_analyze(self) -> list[ModelSpec]:
        chain = (
            parse_chain(self._cfg.gemini_analyze_models, chain_id="analyze")
            if self._cfg.gemini_api_key
            else []
        )
        return chain

    def quotas_today(self) -> list[dict]:
        seen: dict[str, ModelSpec] = {}
        for spec in self.chain_analyze:
            seen.setdefault(spec.name, spec)
        result = []
        with self._sf() as s:
            for name, spec in seen.items():
                state = s.get(ProviderState, name)
                today = dia_da_cota(spec.provider)
                used = state.used if state and state.day == today else 0
                result.append({"model": name, "used": used, "rpd": spec.rpd})
        return result

    def _state_today(self, session, spec: ModelSpec) -> ProviderState:
        state = session.get(ProviderState, spec.name)
        today = dia_da_cota(spec.provider)
        if state is None:
            state = ProviderState(model=spec.name, day=today, used=0)
            session.add(state)
        elif state.day != today:
            state.day = today
            state.used = 0
        return state

    def _available(self, spec: ModelSpec) -> bool:
        """Daily quota only; the in-memory backoff is checked by complete_json."""
        with self._sf() as s:
            state = self._state_today(s, spec)
            available = state.used < spec.rpd
            s.commit()
        return available

    def _count(self, spec: ModelSpec, burn_all: bool = False) -> None:
        with _trava_do_modelo(spec.name), self._sf() as s:
            state = self._state_today(s, spec)
            state.used = spec.rpd if burn_all else state.used + 1
            s.commit()

    def _respect_interval(self, spec: ModelSpec) -> None:
        elapsed = self._clock() - self._last_call.get(spec.name, -1e9)
        if elapsed < spec.interval_s:
            self._sleep(spec.interval_s - elapsed)
        self._last_call[spec.name] = self._clock()

    def _reservar_chamada(self, spec: ModelSpec) -> bool:
        """Take one call from the daily quota, waiting for the interval."""
        # Quota check, interval wait and count happen under the lock; the
        # HTTP call (up to 90 s) does not, so another thread can use another model.
        with _trava_do_modelo(spec.name):
            if not self._available(spec):
                return False
            self._respect_interval(spec)
            # Count before calling: Google charges 503s and timeouts too.
            self._count(spec)
        return True

    def _aplicar_recuo(self, backoff_key: tuple[str, str], exc: _Transient) -> str:
        """Sideline the model and describe the backoff for the log."""
        backoff_s, origem = _tempo_de_recuo(exc)
        if exc.retry_after_s is None and exc.motivo in _SOBRECARGA:
            seguidas = self._seguidas.get(backoff_key, 0)
            self._seguidas[backoff_key] = seguidas + 1
            backoff_s = min(backoff_s * 2 ** min(seguidas, 10), _BACKOFF_SOBRECARGA_MAX_S)
            origem = f"sobrecarga seguida {seguidas + 1}"
        self._disabled_until[backoff_key] = self._clock() + backoff_s
        return f"recuo segundos={backoff_s:g} origem={origem}"

    def complete_json(
        self,
        chain: list[ModelSpec],
        system: str,
        user: str,
        exclude=frozenset(),
        response_schema: dict | None = None,
        rotulo: str | None = None,
        anuncios: int = 0,
        max_saida: int | None = None,
    ) -> tuple:
        """First model in the chain that returns valid JSON.

        Models that support it get `response_schema` as Gemini's
        `responseSchema`; the rest get it through the prompt. An array schema
        returns a list. `rotulo` and `anuncios` only feed the usage counter.
        """
        # Why each model was skipped, so callers can tell quota from a bad key.
        motivos: dict[str, tuple[str, str]] = {}
        ultima_malformada: MalformedResponse | None = None
        conta = {"rotulo": rotulo, "anuncios": anuncios}
        for spec in chain:
            backoff_key = (spec.chain_id, spec.name)
            if spec.name in exclude:
                continue
            if self._disabled_until.get(backoff_key, 0.0) > self._clock():
                motivos[spec.name] = ("provedor", "em recuo por erro recente")
                continue
            if not self._reservar_chamada(spec):
                motivos[spec.name] = ("cota", "cota do dia esgotada")
                continue
            t0 = self._clock()
            try:
                text, uso = self._call_gemini(spec, system, user, response_schema, max_saida)
                self._seguidas.pop(backoff_key, None)
                resultado = _ler_resposta(spec.name, text, uso, response_schema)
            except _QuotaExceeded as exc:
                self._count(spec, burn_all=True)
                detalhe = str(exc) or "cota do dia esgotada no provedor"
                self._falhou(spec, "cota_dia", t0, detalhe, **conta)
                motivos[spec.name] = ("cota", "cota do dia esgotada")
            except _Transient as exc:
                recuo = self._aplicar_recuo(backoff_key, exc)
                self._falhou(spec, exc.motivo, t0, str(exc), recuo=recuo, **conta)
                motivos[spec.name] = ("provedor", str(exc) or "erro no provedor")
            except MalformedResponse as exc:
                # A 200 without the expected envelope or JSON only fails this model.
                self._falhou(spec, exc.motivo, t0, str(exc), uso=exc.uso, **conta)
                ultima_malformada = exc
                motivos[spec.name] = ("provedor", str(exc))
            else:
                self._anotar(spec, "ok", t0, uso=uso, **conta)
                return resultado, spec.name
        # A paid but invalid response is reported only after the whole chain
        # fails, so callers can keep the item pending instead of treating it
        # as a quota problem.
        if ultima_malformada is not None:
            raise ultima_malformada
        raise AllProvidersExhausted("nenhum modelo de IA disponivel agora", motivos=motivos)

    def _segredos(self) -> tuple[str, ...]:
        return (self._cfg.gemini_api_key,)

    def _anotar(
        self,
        spec: ModelSpec,
        resultado: str,
        t0: float,
        *,
        uso: dict | None = None,
        detalhe: str | None = None,
        rotulo: str | None = None,
        anuncios: int = 0,
    ) -> None:
        """Record the call in `ai_uso`. Never breaks the LLM call."""
        try:
            _gravar_uso(
                self._sf,
                dia=dia_da_cota(spec.provider),
                modelo=spec.name,
                cadeia=(f"{spec.chain_id}/{rotulo}" if rotulo else spec.chain_id),
                anuncios=anuncios,
                resultado=resultado,
                segundos=self._clock() - t0,
                uso=uso,
                detalhe=detalhe,
            )
        except Exception as exc:  # noqa: BLE001 - counter is best effort
            logger.warning("Contador de uso de IA falhou (%s): %s", spec.name, type(exc).__name__)

    def _falhou(
        self,
        spec: ModelSpec,
        motivo: str,
        t0: float,
        detalhe: str,
        *,
        uso: dict | None = None,
        recuo: str | None = None,
        rotulo: str | None = None,
        anuncios: int = 0,
    ) -> None:
        """Log one line per failure, with its reason, and count it."""
        segundos = self._clock() - t0
        detalhe = _limpar_detalhe(detalhe, self._segredos())
        logger.warning(
            "Falha de IA: cadeia=%s modelo=%s motivo=%s em %.1f s: %s%s",
            spec.chain_id,
            spec.name,
            motivo,
            segundos,
            detalhe,
            f" | {recuo}" if recuo else "",
        )
        self._anotar(spec, motivo, t0, uso=uso, detalhe=detalhe, rotulo=rotulo, anuncios=anuncios)

    def _call_gemini(
        self,
        spec: ModelSpec,
        system: str,
        user: str,
        schema: dict | None = None,
        max_saida: int | None = None,
    ) -> tuple[str, dict]:
        body = _corpo_gemini(spec, system, user, schema, max_saida)
        url = GEMINI_URL.format(model=spec.name, key=self._cfg.gemini_api_key)
        try:
            resp = self._client().post(url, json=body)
        except httpx.HTTPError as exc:
            raise _erro_de_rede(exc) from exc
        if resp.status_code != 200:
            raise _erro_http(resp, self._wall_clock())
        return _texto_da_resposta(spec.name, resp)


def _com_mensagem(prefixo: str, resp) -> str:
    mensagem = _mensagem_do_provedor(resp)
    return f"{prefixo}: {mensagem}" if mensagem else prefixo


def _uso_gemini(data) -> dict:
    meta = data.get("usageMetadata") if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        return {}
    return {
        "entrada": _inteiro(meta.get("promptTokenCount")),
        "saida": _inteiro(meta.get("candidatesTokenCount")),
        "pensamento": _inteiro(meta.get("thoughtsTokenCount")),
        # part of `entrada` served from Google's implicit cache
        "cache": _inteiro(meta.get("cachedContentTokenCount")),
    }


def pool_efetivo(sf, cfg: Config | None = None, **kw) -> ProviderPool:
    """Pool built from the effective config (panel settings over `.env`).

    Building it from the raw process config would keep using an old key after
    it was changed in the panel.
    """
    from app.config_dinamica import config_efetiva

    with sf() as s:
        return ProviderPool(config_efetiva(s, cfg), sf, **kw)
