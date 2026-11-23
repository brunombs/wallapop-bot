from dataclasses import replace
from datetime import datetime, timezone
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
    def __init__(self, status_code, payload=None, text="", json_error=None,
                 headers=None):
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


def _groq(text):
    return _R(200, {"choices": [{"message": {"content": text}}]})


class _FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        return self.responses.pop(0)


class _Clock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


def _pool(cfg, sf, responses, **cfg_over):
    over = dict(gemini_api_key="gk",
                gemini_analyze_models="m1:2:0,m2:2:0",
                gemini_confirm_models="c1:2:0")
    over.update(cfg_over)
    pool = ProviderPool(replace(cfg, **over), sf, http=_FakeHttp(responses),
                        sleep=lambda _s: None)
    return pool


def _groq_pool(cfg, sf, responses, *, clock=None, wall_clock=None):
    kw = {"http": _FakeHttp(responses), "sleep": lambda _s: None}
    if clock is not None:
        kw["clock"] = clock
    if wall_clock is not None:
        kw["wall_clock"] = wall_clock
    return ProviderPool(
        replace(cfg, gemini_api_key="", groq_api_key="grk",
                groq_model="g", groq_daily_budget=10,
                groq_min_interval=0),
        sf, **kw,
    )


def test_parse_chain_ignora_campos_extras_do_formato_olx():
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
    pool = _pool(cfg, sf, [_R(429, text="Quota exceeded: GenerateRequestsPerDay"),
                           _gem('{"ok": 1}')])
    _data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert model == "m2"
    with sf() as s:
        assert s.get(ProviderState, "m1").used == 2  # rpd inteiro queimado


def test_exclude_e_exaustao_total(cfg, sf):
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')])
    _d, model = pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1"})
    assert model == "m2"
    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1", "m2"})


def test_resposta_sem_json_tenta_o_proximo_modelo(cfg, sf):
    pool = _pool(cfg, sf, [
        _gem("desculpe, nao posso ajudar"),
        _gem('{"ok": 1}'),
    ])
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")


def test_so_levanta_malformed_depois_de_todos_os_modelos_invalidos(cfg, sf):
    pool = _pool(cfg, sf, [
        _gem("desculpe, nao posso ajudar"),
        _gem("ainda sem json"),
    ])
    with pytest.raises(MalformedResponse) as exc:
        pool.complete_json(pool.chain_analyze, "s", "u")
    assert exc.value.model == "m2"
    assert len(pool._http.calls) == 2


@pytest.mark.parametrize("falha", [
    _R(500, text="indisponivel"),
    pytest.param(httpx.ReadTimeout("demorou"), id="timeout"),
])
def test_erro_http_ou_timeout_tenta_o_proximo_modelo(cfg, sf, falha):
    class _HttpQuePodeFalhar(_FakeHttp):
        def post(self, url, json=None, headers=None):
            self.calls.append({"url": url, "json": json,
                               "headers": headers or {}})
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

    http = _HttpQuePodeFalhar([falha, _gem('{"ok": 1}')])
    pool = ProviderPool(
        replace(cfg, gemini_api_key="gk",
                gemini_analyze_models="m1:2:0,m2:2:0",
                gemini_confirm_models="c1:2:0"),
        sf, http=http, sleep=lambda _s: None,
    )
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")


def test_json_http_invalido_tenta_o_proximo_modelo(cfg, sf):
    pool = _pool(cfg, sf, [
        _R(200, json_error=ValueError("corpo nao e json")),
        _gem('{"ok": 1}'),
    ])
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")


def test_json_com_cerca_de_codigo_e_aceito(cfg, sf):
    pool = _pool(cfg, sf, [_gem('```json\n{"score": 9}\n```')])
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u")
    assert data == {"score": 9}


def test_gemma_nao_usa_system_instruction_mas_recebe_modo_json(cfg, sf):
    """Como na OLX, onde o Gemma roda de reserva: o sistema vai no texto, e o
    modo JSON com schema vale para ele tambem. Sem o modo JSON, 72% das
    respostas do Gemma vinham fora do formato (1.384 tentativas, 380 acertos)."""
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')],
                 gemini_analyze_models="gemma-4-31b-it:10:0")
    pool.complete_json(pool.chain_analyze, "SISTEMA", "usuario",
                       response_schema={"type": "object"})
    body = pool._http.calls[0]["json"]
    assert "system_instruction" not in body
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseSchema"] == {"type": "object"}
    assert "SISTEMA" in body["contents"][0]["parts"][0]["text"]


def test_parte_de_raciocinio_e_pulada(cfg, sf):
    """Modelo que "pensa" devolve o raciocinio na parte 0 e o JSON depois; ler
    so `parts[0]` dava "sem JSON no texto" (o mesmo defeito que a OLX ja tinha
    corrigido)."""
    resposta = _R(200, {"candidates": [{"content": {"parts": [
        {"text": "Vou analisar cada anuncio...", "thought": True},
        {"text": '{"ok": '}, {"text": "1}"}]}}]})
    pool = _pool(cfg, sf, [resposta], gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u")
    assert data == {"ok": 1}


def test_resposta_cortada_no_limite_de_tokens_diz_o_motivo(cfg, sf):
    resposta = _R(200, {"candidates": [{"finishReason": "MAX_TOKENS",
                                        "content": {"parts": [{"text": '{"ok": '}]}}]})
    pool = _pool(cfg, sf, [resposta], gemini_analyze_models="m1:2:0")
    with pytest.raises(MalformedResponse, match="limite de tokens"):
        pool.complete_json(pool.chain_analyze, "s", "u")


def test_groq_na_cauda_quando_gemini_esgota(cfg, sf):
    pool = _pool(cfg, sf, [_groq('{"ok": 1}')],
                 gemini_analyze_models="m1:2:0", groq_api_key="grk",
                 groq_model="openai/gpt-oss-120b")
    _d, model = pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1"})
    assert model == "openai/gpt-oss-120b"
    call = pool._http.calls[0]
    assert call["headers"]["Authorization"] == "Bearer grk"
    assert call["json"]["response_format"] == {"type": "json_object"}


def test_recuo_do_groq_na_extracao_nao_bloqueia_o_juiz(cfg, sf):
    http = _FakeHttp([_R(429, text="tokens per minute"),
                      _groq('{"ok": 1}')])
    pool = ProviderPool(
        replace(cfg, gemini_api_key="", groq_api_key="grk",
                groq_model="g", groq_daily_budget=10,
                groq_min_interval=0),
        sf, http=http, sleep=lambda _s: None, clock=_Clock(),
    )

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")

    data, model = pool.complete_json(pool.chain_confirm, "s", "u")
    assert (data, model) == ({"ok": 1}, "g")
    assert ("analyze", "g") in pool._disabled_until
    assert ("confirm", "g") not in pool._disabled_until
    with sf() as s:
        assert s.get(ProviderState, "g").used == 2


def test_cota_e_resumo_do_groq_continuam_compartilhados_por_modelo(cfg, sf):
    pool = ProviderPool(
        replace(cfg, gemini_api_key="", groq_api_key="grk",
                groq_model="g", groq_daily_budget=10,
                groq_min_interval=0),
        sf, http=_FakeHttp([_groq('{"ok": 1}'), _groq('{"ok": 2}')]),
        sleep=lambda _s: None, clock=_Clock(),
    )

    pool.complete_json(pool.chain_analyze, "s", "u")
    pool.complete_json(pool.chain_confirm, "s", "u")

    with sf() as s:
        assert s.get(ProviderState, "g").used == 2
    assert pool.quotas_today() == [{"model": "g", "used": 2, "rpd": 10}]


def test_cota_gasta_na_extracao_indisponibiliza_o_modelo_no_juiz(cfg, sf):
    pool = ProviderPool(
        replace(cfg, gemini_api_key="", groq_api_key="grk",
                groq_model="g", groq_daily_budget=1,
                groq_min_interval=0),
        sf, http=_FakeHttp([_groq('{"ok": 1}')]),
        sleep=lambda _s: None, clock=_Clock(),
    )

    pool.complete_json(pool.chain_analyze, "s", "u")
    with pytest.raises(AllProvidersExhausted) as exc:
        pool.complete_json(pool.chain_confirm, "s", "u")

    assert exc.value.motivos == {"g": ("cota", "cota do dia esgotada")}
    assert len(pool._http.calls) == 1


def test_exclude_por_nome_remove_modelo_de_qualquer_cadeia(cfg, sf):
    pool = _groq_pool(cfg, sf, [])

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_confirm, "s", "u", exclude={"g"})

    assert pool._http.calls == []


def test_intervalo_do_groq_continua_compartilhado_por_modelo(cfg, sf):
    esperas = []
    pool = ProviderPool(
        replace(cfg, gemini_api_key="", groq_api_key="grk",
                groq_model="g", groq_daily_budget=10,
                groq_min_interval=4),
        sf, http=_FakeHttp([_groq('{"ok": 1}'), _groq('{"ok": 2}')]),
        sleep=esperas.append, clock=_Clock(),
    )

    pool.complete_json(pool.chain_analyze, "s", "u")
    pool.complete_json(pool.chain_confirm, "s", "u")

    assert esperas == [4]
    assert pool._last_call == {"g": 100.0}


@pytest.mark.parametrize(("headers", "agora_utc", "espera"), [
    ({"Retry-After": "2.5"}, datetime(2026, 9, 3, tzinfo=timezone.utc), 2.5),
    ({"Retry-After": "Thu, 03 Sep 2026 12:01:30 GMT"},
     datetime(2026, 9, 3, 12, tzinfo=timezone.utc), 90.0),
    ({"x-ratelimit-reset-tokens": "2.5s"},
     datetime(2026, 9, 3, tzinfo=timezone.utc), 2.5),
    ({"x-ratelimit-reset-tokens": "7m30s"},
     datetime(2026, 9, 3, tzinfo=timezone.utc), 450.0),
    ({"x-ratelimit-reset-requests": "7m30s"},
     datetime(2026, 9, 3, tzinfo=timezone.utc), 450.0),
    ({"x-ratelimit-reset-tokens": "1h2m3s"},
     datetime(2026, 9, 3, tzinfo=timezone.utc), 3723.0),
])
def test_groq_respeita_retry_after_e_formatos_de_reset(
        cfg, sf, headers, agora_utc, espera):
    clock = _Clock()
    pool = _groq_pool(
        cfg, sf, [_R(429, text="tokens per minute", headers=headers),
                  _groq('{"ok": 1}')],
        clock=clock, wall_clock=lambda: agora_utc,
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


@pytest.mark.parametrize(("status", "headers", "espera"), [
    (429, {}, 60.0),
    (429, {"Retry-After": "ilegivel",
           "x-ratelimit-reset-tokens": "ilegivel"}, 60.0),
    (429, {"Retry-After": "0"}, 1.0),
    (500, {}, 60.0),
    (401, {}, 900.0),
    (403, {}, 900.0),
])
def test_recuo_aplica_piso_e_padrao_proporcional(
        cfg, sf, status, headers, espera):
    clock = _Clock()
    pool = _groq_pool(cfg, sf, [_R(status, headers=headers)], clock=clock)

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")

    assert pool._disabled_until[("analyze", "g")] == 100.0 + espera


@pytest.mark.parametrize("resposta", [
    _R(429, text="rate limit reached: requests per day"),
    _R(429, text="rate limit reached: tokens/day"),
    _R(429, text="TPD limit reached"),
    _R(429, text="rate limit reached",
       headers={"x-ratelimit-remaining-requests": "0"}),
])
def test_groq_429_diario_queima_cota_compartilhada(cfg, sf, resposta):
    pool = _groq_pool(cfg, sf, [resposta], clock=_Clock())

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")

    with sf() as s:
        assert s.get(ProviderState, "g").used == 10
    assert pool._disabled_until == {}


def test_groq_429_de_tokens_restaura_so_depois_da_janela(cfg, sf):
    clock = _Clock()
    pool = _groq_pool(cfg, sf, [
        _R(429, text="tokens per minute", headers={
            "x-ratelimit-remaining-tokens": "0",
            "x-ratelimit-reset-tokens": "2.5s",
        }),
    ], clock=clock)

    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u")

    with sf() as s:
        assert s.get(ProviderState, "g").used == 1
    assert pool._disabled_until[("analyze", "g")] == 102.5


@pytest.mark.parametrize(("headers", "origem", "segundos"), [
    ({"Retry-After": "12"}, "Retry-After", "12"),
    ({}, "constante padrao", "60"),
])
def test_log_de_recuo_identifica_cadeia_modelo_tempo_e_origem(
        cfg, sf, caplog, headers, origem, segundos):
    pool = _groq_pool(cfg, sf, [_R(429, headers=headers)], clock=_Clock())

    with caplog.at_level("WARNING", logger="app.ai.providers"):
        with pytest.raises(AllProvidersExhausted):
            pool.complete_json(pool.chain_analyze, "s", "u")

    mensagem = caplog.records[-1].getMessage()
    assert "cadeia=analyze" in mensagem
    assert "modelo=g" in mensagem
    assert f"segundos={segundos} origem={origem}" in mensagem


def test_erro_de_rede_rotaciona_para_o_proximo(cfg, sf):
    class _FakeHttpComErro(_FakeHttp):
        """Mesma interface do _FakeHttp, mas uma resposta pode ser uma
        Exception: nesse caso post() a levanta em vez de retorna-la (simula
        ConnectError/ReadTimeout do httpx, que antes escapavam sem rotacao)."""

        def post(self, url, json=None, headers=None):
            self.calls.append({"url": url, "json": json, "headers": headers or {}})
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

    http = _FakeHttpComErro([httpx.ConnectError("boom"), _gem('{"ok": 1}')])
    pool = ProviderPool(replace(cfg, gemini_api_key="gk",
                                gemini_analyze_models="m1:2:0,m2:2:0",
                                gemini_confirm_models="c1:2:0"),
                        sf, http=http, sleep=lambda _s: None)
    data, model = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (data, model) == ({"ok": 1}, "m2")
    assert ("analyze", "m1") in pool._disabled_until
    with pytest.raises(AllProvidersExhausted):
        pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m2"})


def test_exaustao_carrega_a_causa_de_cada_modelo(cfg, sf):
    # chave invalida devolve 401 em toda a cadeia: quem pergunta precisa saber
    # que foi o provedor recusando, e nao a cota do dia acabando
    pool = _pool(cfg, sf, [_R(401, text="API key not valid"),
                           _R(401, text="API key not valid")])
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
        set_settings(s, {"gemini_api_key": "do-painel",
                         "gemini_analyze_models": "m9:5:0"})
    pool = pool_efetivo(sf, cfg)
    assert [spec.name for spec in pool.chain_analyze] == ["m9"]
    assert pool._cfg.gemini_api_key == "do-painel"


def test_pool_nao_cria_http_client_sem_uso(cfg, sf):
    pool = ProviderPool(cfg, sf)
    assert pool._http is None
    pool.quotas_today()
    assert pool._http is None


def test_dia_da_cota_usa_o_fuso_do_provedor_nao_o_de_madri():
    # 08:30 de 6/ago em Madri = 23:30 de 5/ago no Pacifico: a cota do Gemini
    # (que reseta a meia-noite de Los Angeles) ainda esta no dia anterior,
    # enquanto a do Groq (meia-noite UTC) ja virou.
    agora_madrid = datetime(2026, 8, 6, 8, 30, tzinfo=ZoneInfo("Europe/Madrid"))
    assert dia_da_cota("gemini", agora_madrid) == "2026-08-05"
    assert dia_da_cota("groq", agora_madrid) == "2026-08-06"


_LOTE = {"type": "array", "items": {"type": "object"}}


def test_gemini_manda_o_schema_como_trava_da_resposta(cfg, sf):
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}]')])
    data, _model = pool.complete_json(pool.chain_analyze, "s", "u",
                                      response_schema=_LOTE)
    gen = pool._http.calls[0]["json"]["generationConfig"]
    assert gen["responseMimeType"] == "application/json"
    assert gen["responseSchema"] == _LOTE
    assert gen["temperature"] == 0.2
    assert data == [{"id": "a"}]


def test_lista_nua_e_lida_como_lista_e_nao_como_o_primeiro_objeto(cfg, sf):
    """Procurar `{` antes de `[` faria o lote inteiro virar um anuncio so."""
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}, {"id": "b"}]')])
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u",
                                 response_schema=_LOTE)
    assert data == [{"id": "a"}, {"id": "b"}]


def test_groq_pede_embrulho_no_prompt_e_desembrulha_a_resposta(cfg, sf):
    pool = _pool(cfg, sf, [_groq('{"items": [{"id": "a"}]}')],
                 gemini_analyze_models="m1:2:0", groq_api_key="grk",
                 groq_model="g")
    data, model = pool.complete_json(pool.chain_analyze, "s", "u",
                                     exclude={"m1"}, response_schema=_LOTE)
    assert (data, model) == ([{"id": "a"}], "g")
    pedido = pool._http.calls[0]["json"]["messages"][1]["content"]
    assert '{"items": [ ... ]}' in pedido


def test_gemma_recebe_o_schema_do_lote_e_dispensa_o_embrulho(cfg, sf):
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}]')],
                 gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u",
                                 response_schema=_LOTE)
    assert data == [{"id": "a"}]
    body = pool._http.calls[0]["json"]
    assert body["generationConfig"]["responseSchema"] == _LOTE
    assert "IMPORTANTE" not in body["contents"][0]["parts"][0]["text"]


def test_objeto_sem_lista_reconhecivel_nao_vira_lote_vazio(cfg, sf):
    """`[]` aqui faria o lote inteiro contar como omitido e queimar tentativa."""
    pool = _pool(cfg, sf, [
        _gem('{"anuncio": {"id": "a"}}'),
        _gem('{"outro": {"id": "a"}}'),
    ])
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
    pool = _pool(cfg, sf, [
        _gem('[{"id": "a"}]'),
        _gem('[{"id": "a", "is_target": true}]'),
    ])
    data, model = pool.complete_json(
        pool.chain_analyze, "s", "u", response_schema=schema)
    assert (data, model) == ([{"id": "a", "is_target": True}], "m2")


def test_varios_blocos_json_seguidos_viram_o_lote(cfg, sf):
    """O Gemma devolvia um objeto por linha, e `json.loads` do texto inteiro
    parava em "Extra data: line 2" (36 falhas na primeira meia hora com o
    modo JSON ligado, 23/11/2026)."""
    pool = _pool(cfg, sf, [_gem('{"id": "a"}\n{"id": "b"}')],
                 gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u",
                                 response_schema=_LOTE)
    assert data == [{"id": "a"}, {"id": "b"}]


def test_lixo_depois_do_json_e_ignorado(cfg, sf):
    pool = _pool(cfg, sf, [_gem('[{"id": "a"}]\n]}')],
                 gemini_analyze_models="gemma-4-31b-it:10:0")
    data, _ = pool.complete_json(pool.chain_analyze, "s", "u",
                                 response_schema=_LOTE)
    assert data == [{"id": "a"}]


def test_resposta_sem_json_guarda_o_comeco_do_texto(cfg, sf):
    """Sem o comeco da resposta no erro, nao havia como saber o que o modelo
    tinha devolvido."""
    pool = _pool(cfg, sf, [_gem("Aqui esta a analise que voce pediu")],
                 gemini_analyze_models="m1:2:0")
    with pytest.raises(MalformedResponse, match="Aqui esta a analise"):
        pool.complete_json(pool.chain_analyze, "s", "u")
