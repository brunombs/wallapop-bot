"""Confirmacao premium: veta o ENVIO, nunca o numero (ADR 0026 da OLX).

Porte de OLX `score.py:CONFIRMATION_SCHEMA/prompt_de_confirmacao/confirm_batch`,
`processa.py:_juiz_no_envio/_esperar_para_juntar` e `notifier.py:saiu_sem_juiz`
(T1.14). O dinheiro deste modulo: um juiz indisponivel (cota esgotada, resposta
malformada, resposta fora do contrato, anuncio omitido) NUNCA muda o score nem
bloqueia o alerta (fail-open); so um veto EXPLICITO tira o anuncio da fila.
"""
from __future__ import annotations

import ast
import json
from datetime import timedelta
from pathlib import Path

from app.ai.confirm import (
    ESPERA_MAX_MINUTOS,
    LOTE_ALVO,
    _esperar_para_juntar,
    confirm_batch,
    juiz_no_envio,
    saiu_sem_juiz,
)
from app.ai.extract import invalida_confirmacao_se_o_retrato_mudou, o_que_o_juiz_ve
from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.db import utcnow
from app.models import Analysis, Listing, Search
from tests.factories import make_listing, make_search
from tests.fakes import FakePool


def test_todo_call_site_de_candidatura_passa_pela_confirmacao_premium():
    """Um caminho novo de alerta nao pode nascer fora do portao premium.

    O teste descobre os call sites em vez de manter uma lista fechada deles:
    qualquer chamada nova a ``enqueue``/``enqueue_alert`` entra na varredura e
    precisa ter, na mesma funcao, a confirmacao em lote ou na sessao atual.
    """
    app_dir = Path(__file__).parents[1] / "app"
    sem_portao: list[str] = []
    encontrados: list[str] = []

    for path in app_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for function in (
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ):
            calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
            cria_candidatura = any(
                isinstance(call.func, ast.Name)
                and call.func.id in {"enqueue", "enqueue_alert"}
                for call in calls
            )
            if not cria_candidatura:
                continue
            nome = f"{path.relative_to(app_dir.parent)}:{function.name}"
            encontrados.append(nome)
            passa_pelo_portao = any(
                isinstance(call.func, ast.Name)
                and call.func.id in {"confirm_batch", "confirm_in_session"}
                for call in calls
            )
            if not passa_pelo_portao:
                sem_portao.append(nome)

    assert encontrados, "nenhum call site de candidatura foi encontrado"
    assert sem_portao == [], (
        "call sites de candidatura sem confirmacao premium: "
        + ", ".join(sem_portao)
    )


def _analise(session, listing, *, profile_key="iphone", score=85,
            variant_key="iphone_13_pro_128", condition="bom", confidence=0.9,
            deal_confirmed=None) -> Analysis:
    analysis = Analysis(
        listing_id=listing.id, trigger="new", status="done",
        profile_key=profile_key, is_product=True, score=score,
        variant_key=variant_key, condition=condition, confidence=confidence,
        deal_confirmed=deal_confirmed, extracted="{}")
    session.add(analysis)
    session.flush()
    return analysis


def _resposta(id_, confirmado, **kw):
    base = {"id": id_, "confirmado": confirmado}
    base.update(kw)
    return base


def _item(sf, **kw):
    with sf() as s:
        search = make_search(s, profile_key=kw.pop("profile_key", "iphone"))
        listing = make_listing(s, search, price=250.0)
        analysis = _analise(s, listing, **kw)
        s.commit()
        return listing, analysis


# --- confirm_batch: veto, confirmacao, fail-open -----------------------------

class TestConfirmBatch:
    def test_veto_tira_da_fila_com_motivo(self, sf, cfg):
        listing, analysis = _item(sf)
        pool = FakePool([[_resposta(listing.id, False,
                                    motivo="texto diz M1, identificado M4")]])
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            assert saved.deal_confirmed is False
            assert saved.confirm_reason == "texto diz M1, identificado M4"
            assert saved.confirm_count == 1
            assert saved.score == 85  # o veto NUNCA muda o numero

    def test_veto_sem_motivo_declarado_grava_o_padrao(self, sf, cfg):
        listing, analysis = _item(sf)
        pool = FakePool([[_resposta(listing.id, False)]])
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        with sf() as s:
            from app.ai.confirm import SEM_MOTIVO_DECLARADO

            assert s.get(Analysis, analysis.id).confirm_reason == SEM_MOTIVO_DECLARADO

    def test_confirmado_carrega_verdict_e_risk_flags(self, sf, cfg):
        listing, analysis = _item(sf)
        pool = FakePool([[_resposta(listing.id, True,
                                    verdict="otimo preco, sem defeitos",
                                    risk_flags=["descricao curta"])]])
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            assert saved.deal_confirmed is True
            assert saved.confirm_reason is None
            assert saved.verdict == "otimo preco, sem defeitos"
            assert json.loads(saved.risk_flags) == ["descricao curta"]
            assert saved.confirm_count == 1
            assert saved.confirmed_at is not None
            assert saved.confirm_model == "fake-confirm"
            assert saved.score == 85  # confirmar tambem nao muda o numero

    def test_omissao_na_resposta_e_fail_open(self, sf, cfg):
        listing, analysis = _item(sf)
        pool = FakePool([[]])  # o lote inteiro saiu omitido
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            assert saved.deal_confirmed is None
            assert saved.confirm_count == 0

    def test_resposta_fora_do_contrato_nao_e_veto(self, sf, cfg):
        listing, analysis = _item(sf)
        # `confirmado` como string, nao booleano: fora do contrato.
        pool = FakePool([[{"id": listing.id, "confirmado": "nao"}]])
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            assert saved.deal_confirmed is None
            assert saved.confirm_count == 0

    def test_cota_esgotada_sobe_para_quem_chama(self, sf, cfg):
        """`confirm_batch` NAO decide o fail-open: quem decide e a fila
        (app/ai/analyze.py). Esta funcao so garante que o erro nao mexeu em
        nada."""
        listing, analysis = _item(sf)
        pool = FakePool([AllProvidersExhausted("cota do dia esgotada")])
        try:
            confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
            assert False, "deveria propagar"
        except AllProvidersExhausted:
            pass
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            assert saved.deal_confirmed is None
            assert saved.score == 85

    def test_resposta_malformada_sobe_para_quem_chama(self, sf, cfg):
        listing, analysis = _item(sf)
        pool = FakePool([MalformedResponse("fake-confirm", "sem json")])
        try:
            confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
            assert False, "deveria propagar"
        except MalformedResponse:
            pass

    def test_prompt_nunca_menciona_o_score(self, sf, cfg):
        """O score era a ancora que o LLM tentava corrigir na OLX (ADR 0026):
        nem o prompt nem o schema do juiz o carregam."""
        listing, analysis = _item(sf, score=97)
        pool = FakePool([[_resposta(listing.id, True)]])
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        assert "97" not in pool.calls[0]["user"]
        assert "score" not in pool.calls[0]["schema"]["items"]["properties"]

    def test_juiz_roda_de_novo_apos_o_retrato_mudar(self, sf, cfg):
        """`o_que_o_juiz_ve` mudou -> o selo cai (extract.py, ja testado) e o
        juiz roda de novo aqui, gastando cota de novo (`confirm_count` sobe)."""
        listing, analysis = _item(sf, deal_confirmed=True)
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            saved.confirm_count = 1
            antes = o_que_o_juiz_ve(saved)
            saved.variant_key = "iphone_13_pro_256"  # retrato mudou
            invalida_confirmacao_se_o_retrato_mudou(saved, antes)
            s.commit()
            assert saved.deal_confirmed is None  # o selo caiu

        pool = FakePool([[_resposta(listing.id, True, verdict="confirmado de novo")]])
        confirm_batch(sf, pool, cfg, [(listing.id, analysis.id)])
        assert len(pool.calls) == 1  # o juiz de fato rodou de novo
        with sf() as s:
            saved = s.get(Analysis, analysis.id)
            assert saved.deal_confirmed is True
            assert saved.verdict == "confirmado de novo"
            assert saved.confirm_count == 2  # cresce, nunca zera


# --- fonte unica: aviso na mensagem e carimbo da entrega ---------------------

def test_alerta_abaixo_do_teto_sem_juiz_avisa_que_nao_teve_juiz():
    """A mentira que a spec chama de risco n1.

    Anúncio abaixo do teto, sem mediana (score None), juiz indisponível
    (deal_confirmed None): o alerta SAI. `saiu_sem_juiz` precisa dizer que ele
    saiu sem segunda leitura. Hoje exige `score is not None` e diz que não.
    """
    search = Search(name="a", url="u", api_params="{}", min_score=70,
                    teto_eur=120, margem_pct=25, variantes_permitidas="")
    listing = Listing(id="x1", title="t", price=100.0)
    analysis = Analysis(listing_id="x1", trigger="new", score=None,
                        deal_confirmed=None, variant_key="iphone_12_pro_128")
    assert saiu_sem_juiz(analysis, search, listing) is True


def test_saiu_sem_juiz_cala_quando_o_portao_cala():
    """O outro lado: se o portão não deixa sair, não há aviso a dar."""
    search = Search(name="a", url="u", api_params="{}", min_score=70,
                    teto_eur=120, margem_pct=25, variantes_permitidas="")
    listing = Listing(id="x1", title="t", price=900.0)   # acima da banda
    analysis = Analysis(listing_id="x1", trigger="new", score=99,
                        deal_confirmed=None, variant_key="iphone_12_pro_128")
    assert saiu_sem_juiz(analysis, search, listing) is False


def test_saiu_sem_juiz_nao_pode_reimplementar_a_regra_do_portao():
    """Fonte única, provada na estrutura do código e não só no comportamento.

    Este teste falha no instante em que alguém reintroduz a cópia da régua
    dentro de `saiu_sem_juiz` — que é como o defeito nasceu. Mesmo espírito do
    teste estrutural do AI-002, que varre `app/` atrás de call site novo de
    `enqueue` que pule a confirmação.
    """
    import ast
    from pathlib import Path

    import app.ai.confirm

    fonte = Path(app.ai.confirm.__file__).read_text(encoding="utf-8")
    func = next(n for n in ast.walk(ast.parse(fonte))
                if isinstance(n, ast.FunctionDef) and n.name == "saiu_sem_juiz")

    chamadas = {n.func.id for n in ast.walk(func)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "no_alvo" in chamadas, (
        "saiu_sem_juiz precisa PERGUNTAR ao portao (app.ai.portao.no_alvo), "
        "nunca reescrever a regra")

    lidos = {n.attr for n in ast.walk(func) if isinstance(n, ast.Attribute)}
    proibidos = {"min_score", "teto_eur", "margem_pct", "variantes_permitidas",
                 "price", "score", "variant_key", "fallback_key"}
    intruso = lidos & proibidos
    assert not intruso, (
        f"saiu_sem_juiz voltou a ler {sorted(intruso)} por conta propria: "
        "isso e a regra duplicada, e ela faz a mensagem do Telegram mentir "
        "sobre ter tido segunda leitura")


class TestFonteUnica:

    def test_confirmado_e_premium_sem_aviso(self):
        search = Search(min_score=70)
        listing = Listing(price=100.0)
        analysis = Analysis(score=90, deal_confirmed=True)
        assert saiu_sem_juiz(analysis, search, listing) is False
        assert juiz_no_envio(analysis) == "premium"

    def test_sem_decisao_e_sem_juiz_com_aviso(self):
        search = Search(min_score=70)
        listing = Listing(price=100.0)
        analysis = Analysis(score=90, deal_confirmed=None)
        assert saiu_sem_juiz(analysis, search, listing) is True
        assert juiz_no_envio(analysis) == "sem_juiz"

    def test_score_abaixo_do_limiar_nao_avisa_mesmo_sem_decisao(self):
        """`saiu_sem_juiz` so vale quando o alerta REALMENTE vai sair: score
        abaixo do limiar nunca seria enviado, entao nao ha aviso de sem-juiz
        para dar."""
        search = Search(min_score=70)
        listing = Listing(price=100.0)
        analysis = Analysis(score=50, deal_confirmed=None)
        assert saiu_sem_juiz(analysis, search, listing) is False

    def test_veto_nao_e_rotulado_como_sem_juiz_no_aviso(self):
        """`False` e decisao (o juiz rodou e vetou), nao ausencia de juiz. O
        veto tira o anuncio da fila antes de chegar ao aviso; nao seria certo
        rotula-lo como "sem juiz" se por algum motivo chegasse aqui."""
        search = Search(min_score=70)
        listing = Listing(price=100.0)
        analysis = Analysis(score=90, deal_confirmed=False)
        assert saiu_sem_juiz(analysis, search, listing) is False

    def test_carimbo_e_aviso_sempre_concordam(self):
        """Fonte unica (T1.14, ADR 0029 da OLX): dado que o alerta so sai
        quando o score bateu o limiar (a mesma condicao do aviso), o aviso
        aparecer implica carimbo 'sem_juiz', e o aviso NAO aparecer implica
        carimbo 'premium'."""
        search = Search(min_score=70)
        listing = Listing(price=100.0)
        for confirmado in (True, None):
            analysis = Analysis(score=90, deal_confirmed=confirmado)
            aviso = saiu_sem_juiz(analysis, search, listing)
            carimbo = juiz_no_envio(analysis)
            assert aviso == (carimbo == "sem_juiz")


# --- espera adaptativa (ADR 0033 da OLX, numeros exatos) ---------------------

def _pendente(idade_minutos=0):
    criado = utcnow() - timedelta(minutes=idade_minutos)
    return (None, Analysis(created_at=criado))


class TestEsperaAdaptativa:
    def test_cota_folgada_nao_espera(self):
        pool = FakePool([], quotas=[{"model": "fake-confirm", "used": 5, "rpd": 100}])
        pendentes = [_pendente(), _pendente()]
        assert _esperar_para_juntar(pool, pendentes, utcnow()) is False

    def test_lote_alvo_nao_espera(self):
        pool = FakePool([], quotas=[{"model": "fake-confirm", "used": 38, "rpd": 40}])
        pendentes = [_pendente() for _ in range(LOTE_ALVO)]
        assert _esperar_para_juntar(pool, pendentes, utcnow()) is False

    def test_seis_minutos_de_fila_nao_espera(self):
        pool = FakePool([], quotas=[{"model": "fake-confirm", "used": 38, "rpd": 40}])
        pendentes = [_pendente(idade_minutos=6)]
        assert ESPERA_MAX_MINUTOS < 6
        assert _esperar_para_juntar(pool, pendentes, utcnow()) is False

    def test_cota_apertada_dois_candidatos_um_minuto_espera(self):
        pool = FakePool([], quotas=[{"model": "fake-confirm", "used": 38, "rpd": 40}])
        pendentes = [_pendente(idade_minutos=1), _pendente(idade_minutos=1)]
        assert _esperar_para_juntar(pool, pendentes, utcnow()) is True

    def test_sem_juiz_configurado_nunca_espera(self):
        pool = FakePool([])  # sem quotas: total == 0
        pendentes = [_pendente()]
        assert _esperar_para_juntar(pool, pendentes, utcnow()) is False

    def test_sem_pendentes_nunca_espera(self):
        pool = FakePool([], quotas=[{"model": "fake-confirm", "used": 38, "rpd": 40}])
        assert _esperar_para_juntar(pool, [], utcnow()) is False
