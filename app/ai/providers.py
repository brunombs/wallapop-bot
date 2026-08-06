"""Cadeias de modelos gratuitos com cotas persistidas. Gemini primeiro, Groq na cauda."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

from app.config import Config
from app.models import ProviderState

GEMINI_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
              "{model}:generateContent?key={key}")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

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
    pass


@dataclass(frozen=True)
class ModelSpec:
    name: str
    rpd: int
    interval_s: float
    provider: str = "gemini"


def parse_chain(raw: str, provider: str = "gemini") -> list[ModelSpec]:
    specs: list[ModelSpec] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(":")
        if len(fields) < 3:
            raise ValueError(f"cadeia invalida: '{part}' (esperado modelo:rpd:intervalo)")
        specs.append(ModelSpec(name=fields[0], rpd=int(fields[1]),
                               interval_s=float(fields[2]), provider=provider))
    return specs


def _extract_json(text: str) -> dict:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("sem objeto JSON no texto")
    return json.loads(text[start:end + 1])


class ProviderPool:
    def __init__(self, cfg: Config, sf, http=None, sleep=time.sleep,
                 clock=time.monotonic):
        self._cfg = cfg
        self._sf = sf
        self._http = http
        self._sleep = sleep
        self._clock = clock
        self._last_call: dict[str, float] = {}
        self._disabled_until: dict[str, float] = {}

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
        chain = (parse_chain(self._cfg.gemini_analyze_models)
                 if self._cfg.gemini_api_key else [])
        return chain + self._groq_tail()

    @property
    def chain_confirm(self) -> list[ModelSpec]:
        chain = (parse_chain(self._cfg.gemini_confirm_models)
                 if self._cfg.gemini_api_key else [])
        return chain + self._groq_tail()

    def _groq_tail(self) -> list[ModelSpec]:
        if not self._cfg.groq_api_key:
            return []
        return [ModelSpec(self._cfg.groq_model, self._cfg.groq_daily_budget,
                          self._cfg.groq_min_interval, provider="groq")]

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
                      exclude=frozenset()) -> tuple[dict, str]:
        # por que cada modelo ficou de fora, para quem chama poder distinguir
        # "acabou a cota" de "o provedor recusou a chave"
        motivos: dict[str, tuple[str, str]] = {}
        for spec in chain:
            if spec.name in exclude:
                continue
            if self._disabled_until.get(spec.name, 0.0) > self._clock():
                motivos[spec.name] = ("provedor", "em recuo por erro recente")
                continue
            if not self._available(spec):
                motivos[spec.name] = ("cota", "cota do dia esgotada")
                continue
            self._respect_interval(spec)
            self._count(spec)
            try:
                if spec.provider == "groq":
                    text = self._call_groq(spec, system, user)
                else:
                    text = self._call_gemini(spec, system, user)
            except _QuotaExceeded:
                self._count(spec, burn_all=True)
                motivos[spec.name] = ("cota", "cota do dia esgotada")
                continue
            except _Transient as exc:
                self._disabled_until[spec.name] = self._clock() + 900
                motivos[spec.name] = ("provedor", str(exc) or "erro no provedor")
                continue
            try:
                return _extract_json(text), spec.name
            except ValueError as exc:
                raise MalformedResponse(spec.name, f"{spec.name}: {exc}")
        raise AllProvidersExhausted("nenhum modelo de IA disponivel agora",
                                    motivos=motivos)

    def _call_gemini(self, spec: ModelSpec, system: str, user: str) -> str:
        is_gemma = spec.name.startswith("gemma")
        text = f"{system}\n\n{user}" if is_gemma else user
        body: dict = {
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"temperature": 0.2},
        }
        if not is_gemma:
            body["system_instruction"] = {"parts": [{"text": system}]}
            body["generationConfig"]["response_mime_type"] = "application/json"
        url = GEMINI_URL.format(model=spec.name, key=self._cfg.gemini_api_key)
        try:
            resp = self._client().post(url, json=body)
        except httpx.HTTPError as exc:
            raise _Transient(f"rede: {type(exc).__name__}")
        if resp.status_code == 429:
            if "perday" in resp.text.lower().replace(" ", ""):
                raise _QuotaExceeded()
            raise _Transient("HTTP 429 (limite por minuto)")
        if resp.status_code != 200:
            # 400/401/403 entram aqui: a rotacao segue igual, mas o detalhe vai
            # junto para o painel poder dizer "confira a chave" em vez de "cota"
            raise _Transient(f"HTTP {resp.status_code}")
        data = resp.json()
        try:
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError):
            raise MalformedResponse(spec.name, "resposta do Gemini sem texto")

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
        if resp.status_code != 200:
            raise _Transient(f"HTTP {resp.status_code}")
        data = resp.json()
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
