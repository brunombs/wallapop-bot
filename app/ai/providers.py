"""Cadeias de modelos gratuitos com cotas persistidas. Gemini primeiro, Groq na cauda."""
from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx

from app.config import Config
from app.models import ProviderState

GEMINI_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
              "{model}:generateContent?key={key}")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

logger = logging.getLogger(__name__)

# Em 03/09/2026, 60s e valor de arbitrio, nao uma medicao. A frequencia real
# do castigo e desconhecida: _disabled_until vive na memoria do processo,
# zera a cada restart e nao houve uma linha de 429 nos logs das ultimas 24h.
_BACKOFF_PADRAO_S = 60.0
_BACKOFF_MIN_S = 1.0

# Chave revogada ou invalida nao merece retentativa apressada; por isso o teto
# de 900s para 401/403 e maior e proposital.
_BACKOFF_AUTENTICACAO_S = 900.0

# cada provedor zera a cota diaria a meia-noite do seu proprio fuso, nao no
# fuso de quem opera o bot (Madri): usar o dia de Madri aqui faria a cota
# resetar cedo ou tarde demais, dependendo da epoca do ano
_FUSO_DA_COTA = {
    "gemini": ZoneInfo("America/Los_Angeles"),
    "groq": timezone.utc,
}


def dia_da_cota(provider: str, agora: datetime | None = None) -> str:
    """Dia (YYYY-MM-DD) vigente no fuso em que a cota do provedor reseta."""
    if agora is None:
        agora = datetime.now(timezone.utc)
    elif agora.tzinfo is None:
        agora = agora.replace(tzinfo=timezone.utc)
    fuso = _FUSO_DA_COTA.get(provider, timezone.utc)
    return agora.astimezone(fuso).strftime("%Y-%m-%d")


class ProviderError(Exception):
    pass


class AllProvidersExhausted(ProviderError):
    """Ninguem atendeu, com a causa de cada modelo da cadeia.

    Sem as causas, chave invalida e cota esgotada chegam iguais em quem chama:
    o botao de teste do painel dizia "a cota de hoje acabou" para uma chave
    errada, que e justamente o erro mais provavel daquela tela.
    """

    def __init__(self, message: str = "", motivos: dict | None = None):
        super().__init__(message or "nenhum modelo de IA disponivel agora")
        # modelo -> (causa, detalhe); causa e "cota" ou "provedor"
        self.motivos: dict[str, tuple[str, str]] = dict(motivos or {})

    @property
    def falhas_de_provedor(self) -> dict[str, str]:
        """Modelos que falharam por erro do provedor (chave, rede, 5xx)."""
        return {modelo: detalhe
                for modelo, (causa, detalhe) in self.motivos.items()
                if causa != "cota"}


class MalformedResponse(ProviderError):
    def __init__(self, model: str, message: str = ""):
        super().__init__(message or f"resposta malformada de {model}")
        self.model = model


class _QuotaExceeded(Exception):
    pass


class _Transient(Exception):
    def __init__(self, message: str, *, status_code: int | None = None,
                 retry_after_s: float | None = None,
                 retry_source: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.retry_source = retry_source


@dataclass(frozen=True)
class ModelSpec:
    name: str
    rpd: int
    interval_s: float
    provider: str = "gemini"
    chain_id: str = field(default="default", compare=False)
    # nivel de raciocinio (`thinkingLevel` do Gemini); None = padrao do modelo
    pensamento: str | None = field(default=None, compare=False)


# Os niveis que o Gemini aceita em `thinkingLevel` (o substituto do
# `thinking_budget`, aviso do Google de 10/2026).
NIVEIS_DE_PENSAMENTO = ("minimal", "low", "medium", "high")


def parse_chain(raw: str, provider: str = "gemini",
                chain_id: str = "default") -> list[ModelSpec]:
    """`modelo:rpd:intervalo[:nivel]`, separados por virgula.

    O quarto campo e o nivel de raciocinio. Numero ali e o formato da OLX (o
    lote) e e ignorado; texto fora de `NIVEIS_DE_PENSAMENTO` e erro, para um
    erro de digitacao no painel nao virar "sem nivel" calado.
    """
    specs: list[ModelSpec] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(":")
        if len(fields) < 3:
            raise ValueError(f"cadeia invalida: '{part}' "
                             "(esperado modelo:rpd:intervalo[:nivel])")
        pensamento = None
        extra = fields[3].strip().lower() if len(fields) > 3 else ""
        if extra and not extra.isdigit():
            if extra not in NIVEIS_DE_PENSAMENTO:
                raise ValueError(
                    f"nivel de raciocinio invalido em '{part}' (use "
                    f"{', '.join(NIVEIS_DE_PENSAMENTO)})")
            pensamento = extra
        specs.append(ModelSpec(name=fields[0], rpd=int(fields[1]),
                               interval_s=float(fields[2]), provider=provider,
                               chain_id=chain_id, pensamento=pensamento))
    return specs


_DURACAO_GROQ_RE = re.compile(
    r"(?:(?P<h>\d+(?:\.\d+)?)h)?"
    r"(?:(?P<m>\d+(?:\.\d+)?)m)?"
    r"(?:(?P<s>\d+(?:\.\d+)?)s)?",
    re.IGNORECASE,
)


def _headers_normalizados(resp) -> dict[str, str]:
    headers = getattr(resp, "headers", None) or {}
    try:
        return {str(nome).lower(): str(valor).strip()
                for nome, valor in headers.items()}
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
        data = data.replace(tzinfo=timezone.utc)
    if agora.tzinfo is None:
        agora = agora.replace(tzinfo=timezone.utc)
    return max(0.0, (data - agora).total_seconds())


def _duracao_groq_segundos(valor: str | None) -> float | None:
    if not valor:
        return None
    match = _DURACAO_GROQ_RE.fullmatch(valor.strip())
    if match is None or not any(match.groupdict().values()):
        return None
    partes = {nome: float(numero or 0.0)
              for nome, numero in match.groupdict().items()}
    segundos = partes["h"] * 3600 + partes["m"] * 60 + partes["s"]
    return segundos if math.isfinite(segundos) else None


def _dica_de_recuo(resp, agora: datetime, *, groq: bool) -> tuple:
    headers = _headers_normalizados(resp)
    retry_after = _retry_after_segundos(headers.get("retry-after"), agora)
    if retry_after is not None:
        return retry_after, "Retry-After"
    if not groq:
        return None, None

    candidatas = []
    for nome, valor in headers.items():
        if not nome.startswith("x-ratelimit-reset-"):
            continue
        segundos = _duracao_groq_segundos(valor)
        if segundos is not None:
            candidatas.append((segundos, nome))
    if not candidatas:
        return None, None

    corpo = str(getattr(resp, "text", "") or "").lower()
    tokens_esgotados = _numero_nao_negativo(
        headers.get("x-ratelimit-remaining-tokens")) == 0
    if tokens_esgotados or "token" in corpo or "tpm" in corpo:
        for segundos, nome in candidatas:
            if nome.endswith("-tokens"):
                return segundos, nome
    return min(candidatas)


def _groq_esgotou_cota_diaria(resp) -> bool:
    headers = _headers_normalizados(resp)
    restante = _numero_nao_negativo(
        headers.get("x-ratelimit-remaining-requests"))
    if restante == 0:
        return True
    corpo = str(getattr(resp, "text", "") or "").lower()
    compacto = re.sub(r"[\s_-]+", "", corpo)
    return ("perday" in compacto or "daily" in compacto
            or "requests/day" in compacto or "request/day" in compacto
            or "tokens/day" in compacto or "token/day" in compacto
            or "rpd" in compacto or "tpd" in compacto)


def _tempo_de_recuo(exc: _Transient) -> tuple[float, str]:
    if exc.retry_after_s is not None:
        segundos = max(_BACKOFF_MIN_S, exc.retry_after_s)
        return segundos, exc.retry_source or "cabecalho do provedor"
    if exc.status_code in {401, 403}:
        return _BACKOFF_AUTENTICACAO_S, "constante 401/403"
    return _BACKOFF_PADRAO_S, "constante padrao"


def _valores_json(text: str) -> list:
    """Todos os valores JSON completos do texto, na ordem, pulando o resto.

    Le valor a valor (`raw_decode`), a partir de cada `{` ou `[`: o que vem
    antes, entre e depois (cerca de codigo, frase, lixo) fica de fora. Um
    delimitador que nao abre JSON valido e pulado e a busca segue dele.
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
    """O objeto OU a lista JSON do texto, mesmo com cerca de codigo.

    A lista existe porque a extracao em lote pede um array de objetos, um por
    anuncio. Vale o valor que comeca PRIMEIRO: procurar `{` antes de `[` faria
    um array de objetos ser lido como o primeiro objeto dele, ou seja, o lote
    inteiro viraria um anuncio so, calado.

    Varios OBJETOS seguidos sao um por anuncio (o Gemma responde assim, um por
    linha) e viram a lista. Antes, `json.loads` do texto inteiro parava em
    "Extra data". Qualquer outra sobra depois do primeiro valor e ignorada.
    """
    valores = _valores_json(text)
    if not valores:
        raise ValueError("sem JSON no texto")
    if len(valores) > 1 and all(isinstance(v, dict) for v in valores):
        return valores
    return valores[0]


# As chaves com que um modelo sem `responseSchema` costuma embrulhar a lista
# que se pediu. A ordem e a da OLX (medida em producao la).
_CHAVES_DE_EMBRULHO = ("items", "results", "data", "anuncios", "ads")

_INSTRUCAO_DE_EMBRULHO = (
    '\n\nIMPORTANTE: responda com um UNICO objeto JSON no formato '
    '{"items": [ ... ]}, onde "items" e a lista pedida.')


def _desembrulhar(parsed):
    """A lista pedida, esteja ela nua ou dentro de um objeto.

    Objeto SEM nenhuma chave conhecida nao e "nenhum anuncio", e a diferenca
    custa caro: devolver `[]` aqui faria quem chama tratar o lote como omitido
    inteiro e queimar a tentativa dos N anuncios de uma vez, empurrando todos
    para `failed` em tres ciclos. Levantar deixa o lote voltar para a fila.
    """
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        for chave in _CHAVES_DE_EMBRULHO:
            if isinstance(parsed.get(chave), list):
                return parsed[chave]
        raise ValueError(f"objeto sem lista reconhecivel "
                         f"(chaves: {sorted(parsed)[:5]})")
    raise ValueError("resposta que nao e lista nem objeto")


def _validar_schema(valor, schema: dict, caminho: str = "$") -> None:
    """Valida o subconjunto de JSON Schema usado pelos contratos do projeto.

    O schema enviado ao Gemini ajuda a guiar o modelo, mas nao substitui a
    validacao local: Gemma e Groq nem aceitam `responseSchema`, e qualquer
    provedor pode devolver um payload incompleto. Sem esta conferencia, um
    campo obrigatorio ausente chega ao dominio como `None`; em `is_target`, por
    exemplo, isso virava `False` e recusava o anuncio silenciosamente.
    """
    tipo = schema.get("type")
    tipos_python = {
        "object": dict,
        "array": list,
        "string": str,
        "boolean": bool,
    }
    if tipo in tipos_python and not isinstance(valor, tipos_python[tipo]):
        raise ValueError(f"{caminho}: esperado {tipo}")
    if tipo == "number" and (isinstance(valor, bool)
                             or not isinstance(valor, (int, float))):
        raise ValueError(f"{caminho}: esperado number")
    if tipo == "integer" and (isinstance(valor, bool)
                              or not isinstance(valor, int)):
        raise ValueError(f"{caminho}: esperado integer")

    if "enum" in schema and valor not in schema["enum"]:
        raise ValueError(f"{caminho}: valor fora do enum")

    if tipo == "object":
        ausentes = [campo for campo in schema.get("required", [])
                    if campo not in valor]
        if ausentes:
            raise ValueError(f"{caminho}: campos obrigatorios ausentes: "
                             f"{', '.join(ausentes)}")
        for campo, regra in schema.get("properties", {}).items():
            if campo in valor:
                _validar_schema(valor[campo], regra, f"{caminho}.{campo}")
    elif tipo == "array" and isinstance(schema.get("items"), dict):
        for indice, item in enumerate(valor):
            _validar_schema(item, schema["items"], f"{caminho}[{indice}]")


def _aceita_schema(spec: ModelSpec) -> bool:
    """Todo modelo da API do Gemini aceita `responseSchema`, o Gemma inclusive.

    So o Groq fica de fora: ele roda `json_object` puro (sem schema nenhum), e
    a lista e pedida por INSTRUCAO no prompt e conferida no desembrulho.

    O Gemma ficava de fora ate 11/2026, e era metade do motivo de ele quase
    nunca responder (380 acertos em 1.384 tentativas): sem modo JSON, a
    resposta vinha em prosa ou em markdown. A OLX manda o schema para o Gemma
    desde o ADR 0014 e ele funciona como reserva la.
    """
    return spec.provider != "groq"


class ProviderPool:
    def __init__(self, cfg: Config, sf, http=None, sleep=time.sleep,
                 clock=time.monotonic, wall_clock=None):
        self._cfg = cfg
        self._sf = sf
        self._http = http
        self._sleep = sleep
        self._clock = clock
        self._wall_clock = (wall_clock
                            or (lambda: datetime.now(timezone.utc)))
        self._last_call: dict[str, float] = {}
        self._disabled_until: dict[tuple[str, str], float] = {}

    @property
    def cfg(self) -> Config:
        """A config com que este pool foi montado (o worker compara a assinatura)."""
        return self._cfg

    def _client(self):
        if self._http is None:
            self._http = httpx.Client(timeout=90)
        return self._http

    @property
    def chain_analyze(self) -> list[ModelSpec]:
        chain = (parse_chain(self._cfg.gemini_analyze_models,
                             chain_id="analyze")
                 if self._cfg.gemini_api_key else [])
        return chain + self._groq_tail("analyze")

    @property
    def chain_confirm(self) -> list[ModelSpec]:
        chain = (parse_chain(self._cfg.gemini_confirm_models,
                             chain_id="confirm")
                 if self._cfg.gemini_api_key else [])
        # Sem Groq de proposito: ele e reserva da ANALISE, nao do juiz. Foi o
        # juiz de 873 de 2.707 confirmacoes (out-nov/2026), e a OLX ja o tinha
        # reprovado como juiz (ADR 0032). Sem juiz Gemini, o alerta sai
        # marcado "sem confirmacao premium".
        return chain

    def _groq_tail(self, chain_id: str) -> list[ModelSpec]:
        if not self._cfg.groq_api_key:
            return []
        return [ModelSpec(self._cfg.groq_model, self._cfg.groq_daily_budget,
                          self._cfg.groq_min_interval, provider="groq",
                          chain_id=chain_id)]

    def quotas_today(self) -> list[dict]:
        seen: dict[str, ModelSpec] = {}
        for spec in self.chain_analyze + self.chain_confirm:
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
        """So a cota do dia: o recuo em memoria e conferido por complete_json,
        que precisa separar uma coisa da outra ao relatar a causa."""
        with self._sf() as s:
            state = self._state_today(s, spec)
            available = state.used < spec.rpd
            s.commit()
        return available

    def _count(self, spec: ModelSpec, burn_all: bool = False) -> None:
        with self._sf() as s:
            state = self._state_today(s, spec)
            state.used = spec.rpd if burn_all else state.used + 1
            s.commit()

    def _respect_interval(self, spec: ModelSpec) -> None:
        elapsed = self._clock() - self._last_call.get(spec.name, -1e9)
        if elapsed < spec.interval_s:
            self._sleep(spec.interval_s - elapsed)
        self._last_call[spec.name] = self._clock()

    def complete_json(self, chain: list[ModelSpec], system: str, user: str,
                      exclude=frozenset(),
                      response_schema: dict | None = None) -> tuple:
        """Primeiro modelo da cadeia que responder JSON valido.

        `response_schema` e o schema JSON da resposta. Quem o aceita recebe a
        trava de verdade (`responseSchema` do Gemini); quem nao aceita recebe a
        mesma exigencia por instrucao no prompt, e a resposta e desembrulhada
        aqui. Schema de array devolve `list`, e nao `dict`.
        """
        # por que cada modelo ficou de fora, para quem chama poder distinguir
        # "acabou a cota" de "o provedor recusou a chave"
        motivos: dict[str, tuple[str, str]] = {}
        ultima_malformada: MalformedResponse | None = None
        espera_lista = (response_schema or {}).get("type") == "array"
        for spec in chain:
            backoff_key = (spec.chain_id, spec.name)
            if spec.name in exclude:
                continue
            if self._disabled_until.get(backoff_key, 0.0) > self._clock():
                motivos[spec.name] = ("provedor", "em recuo por erro recente")
                continue
            if not self._available(spec):
                motivos[spec.name] = ("cota", "cota do dia esgotada")
                continue
            self._respect_interval(spec)
            self._count(spec)
            schema = response_schema if _aceita_schema(spec) else None
            pedido = user
            if espera_lista and schema is None:
                pedido += _INSTRUCAO_DE_EMBRULHO
            try:
                if spec.provider == "groq":
                    text = self._call_groq(spec, system, pedido)
                else:
                    text = self._call_gemini(spec, system, pedido, schema)
            except _QuotaExceeded:
                self._count(spec, burn_all=True)
                motivos[spec.name] = ("cota", "cota do dia esgotada")
                continue
            except _Transient as exc:
                backoff_s, origem = _tempo_de_recuo(exc)
                self._disabled_until[backoff_key] = self._clock() + backoff_s
                logger.warning(
                    "Modelo em recuo: cadeia=%s modelo=%s segundos=%g origem=%s",
                    spec.chain_id, spec.name, backoff_s, origem,
                )
                motivos[spec.name] = ("provedor", str(exc) or "erro no provedor")
                continue
            except MalformedResponse as exc:
                # Corpo HTTP 200 sem o envelope esperado tambem e falha deste
                # modelo, nao motivo para impedir os seguintes de responder.
                ultima_malformada = exc
                motivos[spec.name] = ("provedor", str(exc))
                continue
            try:
                data = _extract_json(text)
                resultado = _desembrulhar(data) if espera_lista else data
                if response_schema is not None:
                    _validar_schema(resultado, response_schema)
                return resultado, spec.name
            except ValueError as exc:
                # O comeco da resposta vai junto: sem ele nao havia como saber
                # o que o modelo devolveu (vai para o log e para `error`).
                inicio = " ".join(text.split())[:160]
                ultima_malformada = MalformedResponse(
                    spec.name, f"{spec.name}: {exc} | inicio: {inicio!r}")
                motivos[spec.name] = ("provedor", str(ultima_malformada))
                continue
        # Preserva o contrato de quem chama: uma resposta paga mas invalida
        # conta como `MalformedResponse` somente depois de o pool inteiro
        # falhar. A extracao pode entao manter o item pendente e registrar a
        # tentativa, sem confundir o caso com simples falta de cota.
        if ultima_malformada is not None:
            raise ultima_malformada
        raise AllProvidersExhausted("nenhum modelo de IA disponivel agora",
                                    motivos=motivos)

    def _call_gemini(self, spec: ModelSpec, system: str, user: str,
                     schema: dict | None = None) -> str:
        is_gemma = spec.name.startswith("gemma")
        text = f"{system}\n\n{user}" if is_gemma else user
        body: dict = {
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            # Sem `temperature`/`top_p`/`top_k`: desde o 3.6 Flash eles nao
            # tem efeito, e o Google avisou (10/2026) que os proximos modelos
            # devolvem erro com eles.
            "generationConfig": {"responseMimeType": "application/json"},
        }
        if spec.pensamento:
            body["generationConfig"]["thinkingConfig"] = {
                "thinkingLevel": spec.pensamento}
        # O Gemma nao tem instrucao de sistema: ela vai no proprio texto, acima.
        if not is_gemma:
            body["system_instruction"] = {"parts": [{"text": system}]}
        if schema is not None:
            body["generationConfig"]["responseSchema"] = schema
        url = GEMINI_URL.format(model=spec.name, key=self._cfg.gemini_api_key)
        try:
            resp = self._client().post(url, json=body)
        except httpx.HTTPError as exc:
            raise _Transient(f"rede: {type(exc).__name__}")
        if resp.status_code == 429:
            if "perday" in resp.text.lower().replace(" ", ""):
                raise _QuotaExceeded()
            espera, origem = _dica_de_recuo(
                resp, self._wall_clock(), groq=False)
            raise _Transient("HTTP 429 (limite por minuto)", status_code=429,
                             retry_after_s=espera, retry_source=origem)
        if resp.status_code != 200:
            # 400/401/403 entram aqui: a rotacao segue igual, mas o detalhe vai
            # junto para o painel poder dizer "confira a chave" em vez de "cota"
            espera, origem = _dica_de_recuo(
                resp, self._wall_clock(), groq=False)
            raise _Transient(f"HTTP {resp.status_code}",
                             status_code=resp.status_code,
                             retry_after_s=espera, retry_source=origem)
        try:
            data = resp.json()
        except ValueError as exc:
            raise MalformedResponse(spec.name,
                                    "resposta HTTP do Gemini nao e JSON") from exc
        try:
            candidato = data["candidates"][0]
            partes = candidato.get("content", {}).get("parts") or []
            fim = candidato.get("finishReason") or "?"
        except (KeyError, IndexError, TypeError, AttributeError):
            raise MalformedResponse(spec.name, "resposta do Gemini sem texto")
        # TODAS as partes de texto, pulando as de raciocinio: no modelo que
        # "pensa", a parte 0 e o pensamento e o JSON vem depois. Ler so
        # `parts[0]` dava "sem JSON no texto" (a OLX ja tinha corrigido isto).
        texto = "".join(p["text"] for p in partes
                        if isinstance(p, dict) and isinstance(p.get("text"), str)
                        and not p.get("thought"))
        if fim == "MAX_TOKENS":
            # Sem isto, o JSON cortado chegava como um "Expecting ','" generico.
            raise MalformedResponse(
                spec.name, f"{spec.name}: resposta cortada no limite de tokens "
                f"({len(texto)} caracteres); o lote e grande demais para ele")
        if not texto:
            raise MalformedResponse(
                spec.name, f"resposta do Gemini sem texto (finishReason={fim})")
        return texto

    def _call_groq(self, spec: ModelSpec, system: str, user: str) -> str:
        body = {
            "model": spec.name,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        try:
            resp = self._client().post(GROQ_URL, json=body, headers={
                "Authorization": f"Bearer {self._cfg.groq_api_key}"})
        except httpx.HTTPError as exc:
            raise _Transient(f"rede: {type(exc).__name__}")
        if resp.status_code == 429:
            if _groq_esgotou_cota_diaria(resp):
                raise _QuotaExceeded()
            espera, origem = _dica_de_recuo(
                resp, self._wall_clock(), groq=True)
            raise _Transient("HTTP 429 (limite temporario)", status_code=429,
                             retry_after_s=espera, retry_source=origem)
        if resp.status_code != 200:
            espera, origem = _dica_de_recuo(
                resp, self._wall_clock(), groq=True)
            raise _Transient(f"HTTP {resp.status_code}",
                             status_code=resp.status_code,
                             retry_after_s=espera, retry_source=origem)
        try:
            data = resp.json()
        except ValueError as exc:
            raise MalformedResponse(spec.name,
                                    "resposta HTTP do Groq nao e JSON") from exc
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise MalformedResponse(spec.name, "resposta do Groq sem texto")


def pool_efetivo(sf, cfg: Config | None = None, **kw) -> ProviderPool:
    """Pool com a configuracao que vale: o painel por cima do `.env`.

    Existe para que ninguem monte o pool com o `Config` cru do processo: quem
    fizer isso continua batendo com a chave do arquivo depois de o dono ter
    trocado a chave pela tela.
    """
    from app.config_dinamica import config_efetiva

    with sf() as s:
        return ProviderPool(config_efetiva(s, cfg), sf, **kw)
