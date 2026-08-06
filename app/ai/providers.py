"""Cadeias de modelos gratuitos com cotas persistidas. Gemini primeiro, Groq na cauda."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass

import httpx

from app.config import Config
from app.db import today_madrid
from app.models import ProviderState

GEMINI_URL = ("https://generativelanguage.googleapis.com/v1beta/models/"
              "{model}:generateContent?key={key}")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class ProviderError(Exception):
    pass


class AllProvidersExhausted(ProviderError):
    pass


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
                used = state.used if state and state.day == today_madrid() else 0
                result.append({"model": name, "used": used, "rpd": spec.rpd})
        return result

    def _state_today(self, session, spec: ModelSpec) -> ProviderState:
        state = session.get(ProviderState, spec.name)
        today = today_madrid()
        if state is None:
            state = ProviderState(model=spec.name, day=today, used=0)
            session.add(state)
        elif state.day != today:
            state.day = today
            state.used = 0
        return state

    def _available(self, spec: ModelSpec) -> bool:
        if self._disabled_until.get(spec.name, 0.0) > self._clock():
            return False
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
        for spec in chain:
            if spec.name in exclude or not self._available(spec):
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
                continue
            except _Transient:
                self._disabled_until[spec.name] = self._clock() + 900
                continue
            try:
                return _extract_json(text), spec.name
            except ValueError as exc:
                raise MalformedResponse(spec.name, f"{spec.name}: {exc}")
        raise AllProvidersExhausted("nenhum modelo de IA disponivel agora")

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
        except httpx.HTTPError:
            raise _Transient()
        if resp.status_code == 429:
            if "perday" in resp.text.lower().replace(" ", ""):
                raise _QuotaExceeded()
            raise _Transient()
        if resp.status_code != 200:
            raise _Transient()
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
        except httpx.HTTPError:
            raise _Transient()
        if resp.status_code != 200:
            raise _Transient()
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
