from dataclasses import replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.ai.providers import (
    AllProvidersExhausted,
    MalformedResponse,
    ModelSpec,
    ProviderPool,
    dia_da_cota,
    parse_chain,
)
from app.models import ProviderState


class _R:
    def __init__(self, status_code, payload=None, text="", json_error=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text
        self._json_error = json_error
        self.headers = headers or {}

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


def _gem(text):
    return _R(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


class _FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        return self.responses.pop(0)


class _Clock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


def _pool(cfg, sf, responses, **cfg_over):
    over = dict(gemini_api_key="gk", gemini_analyze_models="m1:2:0,m2:2:0")
    over.update(cfg_over)
    pool = ProviderPool(replace(cfg, **over), sf, http=_FakeHttp(responses), sleep=lambda _s: None)
    return pool


def _um_modelo(cfg, sf, responses, *, clock=None, wall_clock=None):
    """Pool with a single model, for the backoff tests."""
    kw = {"http": _FakeHttp(responses), "sleep": lambda _s: None}
    if clock is not None:
        kw["clock"] = clock
    if wall_clock is not None:
        kw["wall_clock"] = wall_clock
    return ProviderPool(
        replace(cfg, gemini_api_key="gk", gemini_analyze_models="g:10:0"),
        sf,
        **kw,
    )


def test_parse_chain_ignora_campos_alem_dos_tres_primeiros():
    chain = parse_chain("gemma-4-31b-it:14400:30:16:120,x:5:1")
    assert chain[0] == ModelSpec("gemma-4-31b-it", 14400, 30.0, "gemini")
    assert chain[1].name == "x"
    with pytest.raises(ValueError):
        parse_chain("so-nome")


def test_identidade_da_cadeia_preserva_compatibilidade_do_model_spec():
    padrao = parse_chain("m1:2:0")[0]
    analyze = parse_chain("m1:2:0", chain_id="analyze")[0]

    assert padrao.chain_id == "default"
    assert analyze.chain_id == "analyze"
    assert padrao == analyze
    assert hash(padrao) == hash(analyze)


def test_sucesso_conta_uso_persistido(cfg, sf):
    pool = _pool(cfg, sf, [_gem('{"score": 80}')])
    data, model = pool.complete_json(pool.chain_analyze, "sys", "user")
    assert (data, model) == ({"score": 80}, "m1")
    with sf() as s:
        state = s.get(ProviderState, "m1")
        assert (state.used, state.day) == (1, dia_da_cota("gemini"))


def test_sem_cota_pula_para_o_proximo(cfg, sf):
    with sf() as s:
        s.add(ProviderState(model="m1", day=dia_da_cota("gemini"), used=2))
        s.commit()
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')])
    _data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert model == "m2"
    assert "m2" in pool._http.calls[0]["url"]


def test_429_perday_queima_o_dia_e_cai_para_o_proximo(cfg, sf):
    pool = _pool(
        cfg, sf, [_R(429, text="Quota exceeded: GenerateRequestsPerDay"), _gem('{"ok": 1}')]
    )
    _data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert model == "m2"
    with sf() as s:
        assert s.get(ProviderState, "m1").used == 2  # the whole rpd is burned


def test_exclude_e_exaustao_total(cfg, sf):
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')])
    _d, model = pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1"})
    assert model == "m2"
    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1", "m2"})


def test_resposta_sem_json_tenta_o_proximo_modelo(cfg, sf):
    pool = _pool(
        cfg,
        sf,
        [
            _gem("desculpe, nao posso ajudar"),
            _gem('{"ok": 1}'),
        ],
    )
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")


def test_so_levanta_malformed_depois_de_todos_os_modelos_invalidos(cfg, sf):
    pool = _pool(
        cfg,
        sf,
        [
            _gem("desculpe, nao posso ajudar"),
            _gem("ainda sem json"),
        ],
    )
    with pytest.raises(MalformedResponse) as exc:
        pool.complete_json(pool.chain_analyze, "s", "u")
    assert exc.value.model == "m2"
    assert len(pool._http.calls) == 2


@pytest.mark.parametrize(
    "falha",
    [
        _R(500, text="indisponivel"),
        pytest.param(httpx.ReadTimeout("demorou"), id="timeout"),
    ],
)
def test_erro_http_ou_timeout_tenta_o_proximo_modelo(cfg, sf, falha):
    class _HttpQuePodeFalhar(_FakeHttp):
        def post(self, url, json=None, headers=None, timeout=None):
            self.calls.append({"url": url, "json": json, "headers": headers or {}})
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

    http = _HttpQuePodeFalhar([falha, _gem('{"ok": 1}')])
    pool = ProviderPool(
        replace(cfg, gemini_api_key="gk", gemini_analyze_models="m1:2:0,m2:2:0"),
        sf,
        http=http,
        sleep=lambda _s: None,
    )
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")


def test_json_http_invalido_tenta_o_proximo_modelo(cfg, sf):
    pool = _pool(
        cfg,
        sf,
        [
            _R(200, json_error=ValueError("corpo nao e json")),
            _gem('{"ok": 1}'),
        ],
    )
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")


def test_json_com_cerca_de_codigo_e_aceito(cfg, sf):
    pool = _pool(cfg, sf, [_gem('```json\n{"score": 9}\n```')])
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u")
    assert data == {"score": 9}


def test_gemma_nao_usa_system_instruction_mas_recebe_modo_json(cfg, sf):
    """Gemma gets the system prompt inline, plus JSON mode with a schema."""
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')], gemini_analyze_models="gemma-4-31b-it:10:0")
    pool.complete_json(pool.chain_analyze, "SISTEMA", "usuario", response_schema={"type": "object"})
    body = pool._http.calls[0]["json"]
    assert "system_instruction" not in body
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseSchema"] == {"type": "object"}
    assert "SISTEMA" in body["contents"][0]["parts"][0]["text"]


def test_parte_de_raciocinio_e_pulada(cfg, sf):
    """Thinking models put reasoning in part 0 and the JSON after it."""
    resposta = _R(
        200,
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Vou analisar cada anuncio...", "thought": True},
                            {"text": '{"ok": '},
                            {"text": "1}"},
                        ]
                    }
                }
            ]
        },
    )
    pool = _pool(cfg, sf, [resposta], gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u")
    assert data == {"ok": 1}


def test_resposta_cortada_no_limite_de_tokens_diz_o_motivo(cfg, sf):
    resposta = _R(
        200,
        {
            "candidates": [
                {"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"ok": '}]}}
            ]
        },
    )
    pool = _pool(cfg, sf, [resposta], gemini_analyze_models="m1:2:0")
    with pytest.raises(MalformedResponse, match="limite de tokens"):
        pool.complete_json(pool.chain_analyze, "s", "u")


def test_parse_chain_le_o_nivel_de_raciocinio():
    chain = parse_chain("a:500:4:minimal,b:20:12:high,c:5:1")
    assert [spec.pensamento for spec in chain] == ["minimal", "high", None]
    with pytest.raises(ValueError):
        parse_chain("a:500:4:maximo")


def test_nivel_de_raciocinio_vai_como_thinking_level(cfg, sf):
    """Gemini takes `thinking_level`, not `thinking_budget`."""
    pool = _pool(
        cfg,
        sf,
        [_gem('{"ok": 1}'), _gem('{"ok": 1}')],
        gemini_analyze_models="m1:2:0:minimal,m2:2:0",
    )
    pool.complete_json(pool.chain_analyze, "s", "u")
    pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1"})
    com, sem = (c["json"]["generationConfig"] for c in pool._http.calls)
    assert com["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert "thinkingConfig" not in sem


@pytest.mark.parametrize(
    ("headers", "agora_utc", "espera"),
    [
        ({"Retry-After": "2.5"}, datetime(2026, 9, 3, tzinfo=UTC), 2.5),
        (
            {"Retry-After": "Thu, 03 Sep 2026 12:01:30 GMT"},
            datetime(2026, 9, 3, 12, tzinfo=UTC),
            90.0,
        ),
    ],
)
def test_recuo_respeita_o_retry_after(cfg, sf, headers, agora_utc, espera):
    clock = _Clock()
    pool = _um_modelo(
        cfg,
        sf,
        [_R(429, text="PerMinute", headers=headers), _gem('{"ok": 1}')],
        clock=clock,
        wall_clock=lambda: agora_utc,
    )

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")

    clock.value += espera - 0.01
    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")
    assert len(pool._http.calls) == 1

    clock.value += 0.02
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "g")


@pytest.mark.parametrize(
    ("status", "headers", "espera"),
    [
        (429, {}, 60.0),
        (429, {"Retry-After": "ilegivel", "x-ratelimit-reset-tokens": "ilegivel"}, 60.0),
        (429, {"Retry-After": "0"}, 1.0),
        (500, {}, 60.0),
        (401, {}, 900.0),
        (403, {}, 900.0),
    ],
)
def test_recuo_aplica_piso_e_padrao_proporcional(cfg, sf, status, headers, espera):
    clock = _Clock()
    pool = _um_modelo(cfg, sf, [_R(status, headers=headers)], clock=clock)

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")

    assert pool._disabled_until[("analyze", "g")] == 100.0 + espera


@pytest.mark.parametrize(
    ("headers", "origem", "segundos"),
    [
        ({"Retry-After": "12"}, "Retry-After", "12"),
        ({}, "constante padrao", "60"),
    ],
)
def test_log_de_recuo_identifica_cadeia_modelo_tempo_e_origem(
    cfg, sf, caplog, headers, origem, segundos
):
    pool = _um_modelo(cfg, sf, [_R(429, headers=headers)], clock=_Clock())

    with (
        caplog.at_level("WARNING", logger="app.ai.providers"),
        pytest.raises(AllProvidersExhausted),
    ):
        pool.complete_json(pool.chain_analyze, "s", "u")

    mensagem = caplog.records[-1].getMessage()
    assert "cadeia=analyze" in mensagem
    assert "modelo=g" in mensagem
    assert f"segundos={segundos} origem={origem}" in mensagem


def test_erro_de_rede_rotaciona_para_o_proximo(cfg, sf):
    class _FakeHttpComErro(_FakeHttp):
        """Like _FakeHttp, but a response may be an Exception that post() raises."""

        def post(self, url, json=None, headers=None, timeout=None):
            self.calls.append({"url": url, "json": json, "headers": headers or {}})
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

    http = _FakeHttpComErro([httpx.ConnectError("boom"), _gem('{"ok": 1}')])
    pool = ProviderPool(
        replace(cfg, gemini_api_key="gk", gemini_analyze_models="m1:2:0,m2:2:0"),
        sf,
        http=http,
        sleep=lambda _s: None,
    )
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")
    assert ("analyze", "m1") in pool._disabled_until
    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m2"})


def test_exaustao_carrega_a_causa_de_cada_modelo(cfg, sf):
    # A 401 on the whole chain must read as a provider refusal, not as quota.
    pool = _pool(cfg, sf, [_R(401, text="API key not valid"), _R(401, text="API key not valid")])
    with pytest.raises(AllProvidersExhausted) as exc:
        pool.complete_json(pool.chain_analyze, "s", "u")
    falhas = exc.value.falhas_de_provedor
    assert set(falhas) == {"m1", "m2"}
    assert "401" in falhas["m1"]


def test_exaustao_por_cota_nao_vira_falha_de_provedor(cfg, sf):
    with sf() as s:
        s.add(ProviderState(model="m1", day=dia_da_cota("gemini"), used=2))
        s.add(ProviderState(model="m2", day=dia_da_cota("gemini"), used=2))
        s.commit()
    pool = _pool(cfg, sf, [])
    with pytest.raises(AllProvidersExhausted) as exc:
        pool.complete_json(pool.chain_analyze, "s", "u")
    assert exc.value.falhas_de_provedor == {}
    assert set(exc.value.motivos) == {"m1", "m2"}


def test_pool_efetivo_usa_as_chaves_do_banco(cfg, sf):
    from app.ai.providers import pool_efetivo
    from app.settings_store import set_settings

    with sf() as s:
        set_settings(s, {"gemini_api_key": "do-painel", "gemini_analyze_models": "m9:5:0"})
    pool = pool_efetivo(sf, cfg)
    assert [spec.name for spec in pool.chain_analyze] == ["m9"]
    assert pool._cfg.gemini_api_key == "do-painel"


def test_pool_nao_cria_http_client_sem_uso(cfg, sf):
    pool = ProviderPool(cfg, sf)
    assert pool._http is None
    pool.quotas_today()
    assert pool._http is None


def test_dia_da_cota_usa_o_fuso_do_provedor_nao_o_de_madri():
    # 08:30 in Madrid is still the previous day in Pacific time, where the
    # Gemini quota resets.
    agora_madrid = datetime(2026, 8, 6, 8, 30, tzinfo=ZoneInfo("Europe/Madrid"))
    assert dia_da_cota("gemini", agora_madrid) == "2026-08-05"


_LOTE = {"type": "array", "items": {"type": "object"}}


def test_gemini_manda_o_schema_como_trava_da_resposta(cfg, sf):
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}]')])
    data, _model = pool.complete_json(pool.chain_analyze, "s", "u", response_schema=_LOTE)
    gen = pool._http.calls[0]["json"]["generationConfig"]
    assert gen["responseMimeType"] == "application/json"
    assert gen["responseSchema"] == _LOTE
    # Gemini ignores temperature/top_p/top_k and will start rejecting them.
    assert "temperature" not in gen
    assert data == [{"id": "a"}]


def test_lista_nua_e_lida_como_lista_e_nao_como_o_primeiro_objeto(cfg, sf):
    """Looking for `{` before `[` would turn the batch into a single listing."""
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}, {"id": "b"}]')])
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u", response_schema=_LOTE)
    assert data == [{"id": "a"}, {"id": "b"}]


def test_gemma_recebe_o_schema_do_lote_e_dispensa_o_embrulho(cfg, sf):
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}]')], gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u", response_schema=_LOTE)
    assert data == [{"id": "a"}]
    body = pool._http.calls[0]["json"]
    assert body["generationConfig"]["responseSchema"] == _LOTE
    assert "IMPORTANTE" not in body["contents"][0]["parts"][0]["text"]


def test_objeto_sem_lista_reconhecivel_nao_vira_lote_vazio(cfg, sf):
    """An empty list would count the whole batch as omitted and burn attempts."""
    pool = _pool(
        cfg,
        sf,
        [
            _gem('{"anuncio": {"id": "a"}}'),
            _gem('{"outro": {"id": "a"}}'),
        ],
    )
    with pytest.raises(MalformedResponse):
        pool.complete_json(pool.chain_analyze, "s", "u", response_schema=_LOTE)
    assert len(pool._http.calls) == 2


def test_item_incompleto_para_o_schema_tenta_o_proximo_modelo(cfg, sf):
    schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "is_target": {"type": "boolean"},
            },
            "required": ["id", "is_target"],
        },
    }
    pool = _pool(
        cfg,
        sf,
        [
            _gem('[{"id": "a"}]'),
            _gem('[{"id": "a", "is_target": true}]'),
        ],
    )
    data, model = pool.complete_json(pool.chain_analyze, "s", "u", response_schema=schema)
    assert (data, model) == ([{"id": "a", "is_target": True}], "m2")


def test_varios_blocos_json_seguidos_viram_o_lote(cfg, sf):
    """Gemma may return one JSON object per line."""
    pool = _pool(
        cfg, sf, [_gem('{"id": "a"}\n{"id": "b"}')], gemini_analyze_models="gemma-4-31b-it:10:0"
    )
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u", response_schema=_LOTE)
    assert data == [{"id": "a"}, {"id": "b"}]


def test_lixo_depois_do_json_e_ignorado(cfg, sf):
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}]\n]}')], gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u", response_schema=_LOTE)
    assert data == [{"id": "a"}]


def test_resposta_sem_json_guarda_o_comeco_do_texto(cfg, sf):
    """The error keeps the start of the reply for diagnosis."""
    pool = _pool(
        cfg, sf, [_gem("Aqui esta a analise que voce pediu")], gemini_analyze_models="m1:2:0"
    )
    with pytest.raises(MalformedResponse, match="Aqui esta a analise"):
        pool.complete_json(pool.chain_analyze, "s", "u")


@pytest.mark.parametrize(
    "envelope",
    [{}, {"candidates": []}, {"candidates": ["texto"]}, {"candidates": [{"content": None}]}],
)
def test_envelope_sem_candidato_utilizavel_e_resposta_sem_texto(sf, cfg, envelope):
    pool = _pool(cfg, sf, [_R(200, envelope)], gemini_analyze_models="m1:2:0")
    with pytest.raises(MalformedResponse) as erro:
        pool.complete_json(pool.chain_analyze, "s", "u")
    assert erro.value.motivo == "sem_texto"


@pytest.mark.parametrize(
    ("regra", "valor", "mensagem"),
    [
        ({"type": "object"}, "[1]", "esperado object"),
        ({"type": "number"}, "true", "esperado number"),
        ({"type": "integer"}, "1.5", "esperado integer"),
        ({"type": "string", "enum": ["a"]}, '"b"', "valor fora do enum"),
    ],
)
def test_schema_recusa_valor_errado_dizendo_o_caminho(sf, cfg, regra, valor, mensagem):
    schema = {"type": "object", "properties": {"v": regra}}
    pool = _pool(cfg, sf, [_gem(f'{{"v": {valor}}}')], gemini_analyze_models="m1:2:0")
    with pytest.raises(MalformedResponse, match=rf"\$\.v: {mensagem}"):
        pool.complete_json(pool.chain_analyze, "s", "u", response_schema=schema)
