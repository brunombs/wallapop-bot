"""Por que cada chamada de IA falhou, no log e no contador do dia.

Regressao de 24/11/2026 (producao, `sha-5326b1f`): o 3.8 Flash gastou 20 de 20
requisicoes do dia e nao deu nenhum julgamento, e o log so dizia "Modelo em
recuo ... origem=constante padrao", sem o motivo. A `MalformedResponse` e o
429 diario nem iam para o log. Sem o motivo, nao havia como decidir se o
modelo devia sair da cadeia, ter mais tempo ou raciocinar menos.
"""
import logging
from dataclasses import replace

import httpx
import pytest
from sqlalchemy import select

from app.ai.providers import AllProvidersExhausted, ProviderPool, uso_de_ia_hoje
from app.models import AiUso


class _R:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload


def _gem(text, fim="STOP", uso=None):
    corpo = {"candidates": [{"content": {"parts": [{"text": text}]},
                             "finishReason": fim}]}
    if uso is not None:
        corpo["usageMetadata"] = uso
    return _R(200, corpo)


def _erro_google(status, mensagem):
    corpo = {"error": {"code": status, "message": mensagem,
                       "status": "UNAVAILABLE"}}
    return _R(status, corpo, text=str(corpo))


class _Http:
    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(url)
        r = self.respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _pool(cfg, sf, respostas, **over):
    base = dict(gemini_api_key="SEGREDO123",
                gemini_analyze_models="m1:9:0,m2:9:0",
                gemini_confirm_models="c1:9:0")
    base.update(over)
    return ProviderPool(replace(cfg, **base), sf, http=_Http(respostas),
                        sleep=lambda _s: None)


def _linhas(sf):
    with sf() as s:
        return {(u.modelo, u.resultado): u
                for u in s.execute(select(AiUso)).scalars()}


def _falhas_logadas(caplog):
    return [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("Falha de IA")]


def test_timeout_vai_para_o_log_e_para_o_contador(cfg, sf, caplog):
    pool = _pool(cfg, sf, [httpx.ReadTimeout("demorou"), _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        _dados, modelo = pool.complete_json(pool.chain_analyze, "s", "u")
    assert modelo == "m2"
    [linha] = _falhas_logadas(caplog)
    assert "cadeia=analyze" in linha and "modelo=m1" in linha
    assert "motivo=timeout" in linha
    linhas = _linhas(sf)
    assert linhas[("m1", "timeout")].n == 1
    assert linhas[("m2", "ok")].n == 1


def test_http_503_leva_a_mensagem_curta_do_google(cfg, sf, caplog):
    pool = _pool(cfg, sf, [
        _erro_google(503, "The model is overloaded. Please try again later."),
        _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    [linha] = _falhas_logadas(caplog)
    assert "motivo=http_503" in linha
    assert "overloaded" in linha
    assert "overloaded" in _linhas(sf)[("m1", "http_503")].ultimo_detalhe


def test_resposta_cortada_loga_o_finish_reason(cfg, sf, caplog):
    pool = _pool(cfg, sf, [_gem('{"a": ', fim="MAX_TOKENS"),
                           _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    [linha] = _falhas_logadas(caplog)
    assert "motivo=cortada" in linha and "MAX_TOKENS" in linha


def test_resposta_sem_json_loga_malformada_com_o_finish_reason(cfg, sf, caplog):
    pool = _pool(cfg, sf, [_gem("so prosa", fim="STOP"), _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    [linha] = _falhas_logadas(caplog)
    assert "motivo=malformada" in linha
    assert "finishReason=STOP" in linha


def test_resposta_vazia_por_seguranca_loga_sem_texto(cfg, sf, caplog):
    vazia = _R(200, {"candidates": [{"content": {"parts": []},
                                     "finishReason": "SAFETY"}]})
    pool = _pool(cfg, sf, [vazia, _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    [linha] = _falhas_logadas(caplog)
    assert "motivo=sem_texto" in linha and "SAFETY" in linha


def test_cota_diaria_esgotada_no_provedor_vai_para_o_log(cfg, sf, caplog):
    pool = _pool(cfg, sf, [
        _R(429, text="Quota exceeded: GenerateRequestsPerDayPerProjectPerModel"),
        _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    [linha] = _falhas_logadas(caplog)
    assert "motivo=cota_dia" in linha
    assert _linhas(sf)[("m1", "cota_dia")].n == 1


def test_429_por_minuto_tem_motivo_proprio(cfg, sf, caplog):
    pool = _pool(cfg, sf, [_R(429, text="PerMinute"), _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    [linha] = _falhas_logadas(caplog)
    assert "motivo=http_429_minuto" in linha


def test_chave_da_api_nunca_aparece_no_detalhe(cfg, sf, caplog):
    pool = _pool(cfg, sf, [
        _erro_google(400, "API key not valid: key=SEGREDO123 rejeitada"),
        _gem('{"ok": 1}')])
    with caplog.at_level(logging.WARNING, logger="app.ai.providers"):
        pool.complete_json(pool.chain_analyze, "s", "u")
    assert "SEGREDO123" not in caplog.text
    assert "SEGREDO123" not in (_linhas(sf)[("m1", "http_400")].ultimo_detalhe or "")


def test_tokens_do_usage_metadata_sao_somados_por_dia(cfg, sf):
    uso = {"promptTokenCount": 1000, "candidatesTokenCount": 50,
           "thoughtsTokenCount": 200}
    pool = _pool(cfg, sf, [_gem('{"ok": 1}', uso=uso),
                           _gem('{"ok": 2}', uso=uso)])
    pool.complete_json(pool.chain_analyze, "s", "u")
    pool.complete_json(pool.chain_analyze, "s", "u")
    ok = _linhas(sf)[("m1", "ok")]
    assert ok.n == 2
    assert (ok.tokens_entrada, ok.tokens_saida, ok.tokens_pensamento) == (
        2000, 100, 400)


def test_resposta_malformada_tambem_conta_os_tokens_gastos(cfg, sf):
    uso = {"promptTokenCount": 700, "candidatesTokenCount": 10}
    pool = _pool(cfg, sf, [_gem("prosa", uso=uso), _gem('{"ok": 1}')])
    pool.complete_json(pool.chain_analyze, "s", "u")
    assert _linhas(sf)[("m1", "malformada")].tokens_entrada == 700


def test_contador_quebrado_nao_derruba_a_chamada(cfg, sf, monkeypatch, caplog):
    pool = _pool(cfg, sf, [_gem('{"ok": 1}')])

    def _explode(*_a, **_k):
        raise RuntimeError("banco travado")

    monkeypatch.setattr("app.ai.providers._gravar_uso", _explode)
    dados, modelo = pool.complete_json(pool.chain_analyze, "s", "u")
    assert (dados, modelo) == ({"ok": 1}, "m1")


def test_uso_de_ia_hoje_agrupa_por_modelo(cfg, sf):
    pool = _pool(cfg, sf, [httpx.ReadTimeout("x"), _gem('{"ok": 1}'),
                           _gem('{"ok": 1}')])
    pool.complete_json(pool.chain_analyze, "s", "u")
    pool.complete_json(pool.chain_analyze, "s", "u", exclude={"m1"})
    with sf() as s:
        uso = uso_de_ia_hoje(s, {"m1": "gemini", "m2": "gemini"})
    assert uso["m1"]["falhas"] == {"timeout": 1}
    assert uso["m1"]["ok"] == 0
    assert uso["m2"]["ok"] == 2
    assert uso["m1"]["ultimo_detalhe"]


def test_status_mostra_o_que_cada_modelo_rendeu_hoje(web):
    """O card de cotas diz quanto respondeu e por que o resto falhou."""
    from app.ai.providers import _gravar_uso, dia_da_cota
    from app.settings_store import set_settings

    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "k",
                         "gemini_confirm_models": "juiz-x:20:12:high"})
    dia = dia_da_cota("gemini")
    for resultado, detalhe in (("timeout", "rede: ReadTimeout"),
                               ("timeout", "rede: ReadTimeout"),
                               ("ok", None)):
        _gravar_uso(app.state.sf, dia=dia, modelo="juiz-x", cadeia="confirm",
                    resultado=resultado, segundos=19.0,
                    uso={"entrada": 2500, "saida": 300, "pensamento": 1200},
                    detalhe=detalhe)
    page = client.get("/status")
    assert page.status_code == 200
    assert "1 ok" in page.text
    assert "2 tempo esgotado" in page.text
    assert "rede: ReadTimeout" in page.text
    assert "7,5 mil" in page.text  # 3 x 2.500 tokens de entrada


def test_contador_guarda_o_tempo_maximo_de_quem_respondeu(cfg, sf):
    """Para decidir o tempo limite do juiz (90 s hoje) e preciso o PIOR caso
    de quem respondeu, nao so a media: cortar abaixo dele perde resposta."""
    from app.ai.providers import _gravar_uso, dia_da_cota

    dia = dia_da_cota("gemini")
    for segundos in (4.0, 31.5, 8.0):
        _gravar_uso(sf, dia=dia, modelo="juiz", cadeia="confirm",
                    resultado="ok", segundos=segundos, uso=None, detalhe=None)
    with sf() as s:
        uso = uso_de_ia_hoje(s, {"juiz": "gemini"})["juiz"]
    assert uso["segundos_max_ok"] == 31.5
    assert round(uso["segundos_ok"], 1) == 14.5


class _HttpComTimeout(_Http):
    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, timeout))
        return self.respostas.pop(0)


def test_juiz_espera_no_maximo_45_s_e_a_analise_90(cfg, sf):
    """26/11/2026: o juiz responde em 4-17 s quando responde; os timeouts de
    90 s eram chamadas presas, que seguravam o ciclo inteiro do bot. A analise
    fica nos 90 s do cliente (o dono decidiu mexer so no juiz)."""
    http = _HttpComTimeout([_gem('{"ok": 1}'), _gem('{"ok": 1}')])
    pool = ProviderPool(replace(cfg, gemini_api_key="k",
                                gemini_analyze_models="a:9:0",
                                gemini_confirm_models="j:9:0"),
                        sf, http=http, sleep=lambda _s: None)
    pool.complete_json(pool.chain_confirm, "s", "u")
    pool.complete_json(pool.chain_analyze, "s", "u")
    (_url_juiz, timeout_juiz), (_url_analise, timeout_analise) = http.calls
    assert timeout_juiz == 45.0
    assert timeout_analise is None  # vale o padrao do cliente (90 s)
