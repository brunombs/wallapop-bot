"""Testes de `app/products/overrides.py` (T1.21: saude + overrides editaveis).

Cobre o merge por `dataclasses.replace` (campo nulo nao entra, funcao nunca e
sobrescritivel), a compilacao de `prompt_blocks` (erro por bloco, sem derrubar
o perfil), a recarga por carimbo (so quando muda, inclusive ao apagar a ultima
linha) e a saude por perfil (o alarme do perfil mudo).
"""
import json

import pytest
from sqlalchemy import text

from app.models import Analysis, CustomProfile, ProfileOverride
from app.products import get_profile
from app.products.base import aplicar_efetivos
from app.products.overrides import (
    CAMPOS_SIMPLES,
    LIMIAR_PERFIL_MUDO,
    aplicar,
    checagem_devida,
    compilar_blocos,
    erros,
    limpar_cache,
    saude,
    talvez_recarregar,
)
from tests.factories import make_listing, make_search


@pytest.fixture(autouse=True)
def _isolado():
    """`_EFETIVO` e o cache deste modulo sao globais de processo: sem reset,
    um teste vazaria perfil/override para o proximo (banco diferente)."""
    limpar_cache()
    yield
    aplicar_efetivos({})
    limpar_cache()


# --------------------------------------------------------------------- merge

def test_campos_simples_sao_exatamente_os_do_brief():
    assert CAMPOS_SIMPLES == (
        "display_name", "display_name_plural", "example_url",
        "prompt_rules", "ref_price_floor_eur",
    )


def test_override_muda_o_efetivo_e_apagar_restaura_o_codigo(sf):
    codigo = get_profile("iphone")
    with sf() as s:
        s.add(ProfileOverride(profile_key="iphone",
                              display_name="iPhone (customizado)"))
        s.commit()
        aplicar(s)
    assert get_profile("iphone").display_name == "iPhone (customizado)"
    # o resto do perfil, que ninguem sobrescreveu, continua do codigo
    assert get_profile("iphone").prompt_rules == codigo.prompt_rules

    with sf() as s:
        s.delete(s.get(ProfileOverride, "iphone"))
        s.commit()
        aplicar(s)
    assert get_profile("iphone").display_name == codigo.display_name


def test_campo_nulo_na_linha_nao_entra_no_replace(sf):
    codigo = get_profile("macbook")
    with sf() as s:
        s.add(ProfileOverride(profile_key="macbook",
                              ref_price_floor_eur=250))
        s.commit()
        aplicar(s)
    efetivo = get_profile("macbook")
    assert efetivo.ref_price_floor_eur == 250
    assert efetivo.display_name == codigo.display_name
    assert efetivo.prompt_rules == codigo.prompt_rules
    assert efetivo.display_name_plural == codigo.display_name_plural
    assert efetivo.example_url == codigo.example_url


def test_string_vazia_tambem_nao_entra_no_replace(sf):
    """Diferente de `None`, mas o painel manda `""` quando o campo fica em
    branco no formulario: o contrato e o mesmo, restaura o codigo."""
    codigo = get_profile("watch")
    with sf() as s:
        s.add(ProfileOverride(profile_key="watch", display_name=""))
        s.commit()
        aplicar(s)
    assert get_profile("watch").display_name == codigo.display_name


def test_override_nao_alcanca_campo_que_e_funcao(sf):
    """`build_keys`/`corroborate`/`out_of_scope` nunca sao sobrescritos: nem
    fazem parte de `CAMPOS_SIMPLES`, entao `_sobrepor` nem tenta tocar neles."""
    assert "build_keys" not in CAMPOS_SIMPLES
    assert "corroborate" not in CAMPOS_SIMPLES
    assert "out_of_scope" not in CAMPOS_SIMPLES
    codigo = get_profile("iphone")
    with sf() as s:
        s.add(ProfileOverride(profile_key="iphone", display_name="iPhone X"))
        s.commit()
        aplicar(s)
    efetivo = get_profile("iphone")
    assert efetivo.build_keys is codigo.build_keys
    assert efetivo.corroborate is codigo.corroborate
    assert efetivo.out_of_scope is codigo.out_of_scope


def test_perfil_criado_pelo_painel_roda_no_registro_efetivo(sf):
    """A outra metade do merge: perfis CRIADOS (custom_profiles) tambem
    entram no registro, via `declarativo.montar`."""
    with sf() as s:
        s.add(CustomProfile(key="airfryer", display_name="Air Fryer"))
        s.commit()
        aplicar(s)
    perfil = get_profile("airfryer")
    assert perfil.key == "airfryer"
    assert perfil.display_name == "Air Fryer"


def test_perfil_criado_nao_sequestra_chave_de_codigo(sf):
    """Segunda tranca: mesmo que uma linha torta chegue com uma chave
    reservada (por fora da rota, que ja recusa isso), `aplicar` ignora."""
    with sf() as s:
        s.add(CustomProfile(key="watch", display_name="Sequestrado"))
        s.commit()
        aplicar(s)
    assert get_profile("watch").display_name != "Sequestrado"
    assert "watch" in erros()
    assert "sistema" in erros()["watch"][0]


def test_perfil_criado_que_nao_monta_nao_derruba_os_outros(sf, monkeypatch):
    import app.products.overrides as mod

    def _quebra(_linha):
        raise ValueError("vocabulario invalido")

    monkeypatch.setattr(mod, "montar", _quebra)
    with sf() as s:
        s.add(CustomProfile(key="quebrado", display_name="Quebrado"))
        s.commit()
        aplicar(s)
    # o perfil de codigo continua respondendo normalmente
    assert get_profile("iphone").key == "iphone"
    assert "nao pode ser montado" in erros()["quebrado"][0]


# ---------------------------------------------------- linha corrompida -----
#
# Fix report da revisao (Critical 1): uma coluna corrompida (gravada por fora
# da rota) atravessava o merge sem checagem de tipo/faixa, e so explodia bem
# mais tarde, dentro do laco do worker (`price >= floor` com `floor` sendo uma
# string). `_valor_valido` + o try/except no laco dos perfis de codigo
# fecham as duas pontas: o campo ruim nunca entra no perfil vivo, e mesmo que
# `_sobrepor` explodisse por outro motivo, o perfil de codigo sobrevive.

def test_ref_price_floor_com_texto_corrompido_nao_entra_no_perfil(sf):
    codigo = get_profile("iphone")
    with sf() as s:
        s.add(ProfileOverride(profile_key="iphone", display_name="iPhone loja"))
        s.commit()
        # simula uma escrita por fora do ORM/da rota (SQLite nao aplica o
        # tipo da coluna, entao isto e uma linha real e possivel no banco)
        s.execute(text(
            "UPDATE profile_overrides SET ref_price_floor_eur = 'garbage' "
            "WHERE profile_key = 'iphone'"))
        s.commit()
        aplicar(s)

    efetivo = get_profile("iphone")
    assert efetivo.key == "iphone"
    # o campo valido continua aplicado...
    assert efetivo.display_name == "iPhone loja"
    # ...mas o campo corrompido cai no padrao do codigo, nunca na string crua
    assert efetivo.ref_price_floor_eur == codigo.ref_price_floor_eur
    assert isinstance(efetivo.ref_price_floor_eur, int)
    assert any("ref_price_floor_eur" in msg for msg in erros().get("iphone", []))


def test_ref_price_floor_negativo_nao_entra_no_perfil(sf):
    codigo = get_profile("macbook")
    with sf() as s:
        s.add(ProfileOverride(profile_key="macbook", ref_price_floor_eur=-999))
        s.commit()
        aplicar(s)

    efetivo = get_profile("macbook")
    assert efetivo.ref_price_floor_eur == codigo.ref_price_floor_eur
    assert any("ref_price_floor_eur" in msg for msg in erros().get("macbook", []))


def test_linha_corrompida_nao_derruba_os_outros_perfis_de_codigo(sf):
    """Mesmo com uma linha ruim gravada, os OUTROS cinco perfis de codigo
    continuam saindo intactos do `aplicar`, e o app sobe normal."""
    with sf() as s:
        s.execute(text(
            "INSERT INTO profile_overrides (profile_key, ref_price_floor_eur, "
            "updated_at) VALUES ('iphone', 'garbage', '2026-01-01 00:00:00')"))
        s.commit()
        aplicar(s)  # nao pode levantar

    assert get_profile("macbook").key == "macbook"
    assert get_profile("watch").key == "watch"
    assert get_profile("generico").key == "generico"


def test_excecao_inesperada_no_merge_preserva_o_perfil_de_codigo(sf, monkeypatch):
    """`_sobrepor` explodindo por qualquer outro motivo (nao so tipo/faixa)
    tambem nao pode derrubar o perfil de codigo nem os demais."""
    import app.products.overrides as mod

    def _quebra(_perfil, _linha):
        raise RuntimeError("merge explodiu")

    monkeypatch.setattr(mod, "_sobrepor", _quebra)
    with sf() as s:
        s.add(ProfileOverride(profile_key="iphone", display_name="x"))
        s.commit()
        aplicar(s)  # nao pode levantar

    assert get_profile("iphone").key == "iphone"
    assert get_profile("macbook").key == "macbook"
    assert "merge explodiu" in " ".join(erros().get("iphone", []))


# ---------------------------------------------------------- prompt_blocks

def test_gatilho_invalido_vira_erro_visivel_sem_derrubar_o_perfil(sf):
    blocos = json.dumps([
        {"gatilho": "iphone [", "texto": "gatilho quebrado, regex invalida"},
        {"gatilho": "pro", "texto": "bloco valido"},
    ], ensure_ascii=False)
    with sf() as s:
        s.add(ProfileOverride(profile_key="iphone", prompt_blocks=blocos))
        s.commit()
        aplicar(s)

    perfil = get_profile("iphone")
    # o perfil continua ele mesmo (nao caiu no generico em silencio)
    assert perfil.key == "iphone"
    # so o bloco valido sobreviveu
    assert len(perfil.prompt_blocks) == 1
    assert perfil.prompt_blocks[0][1] == "bloco valido"
    # o erro do bloco quebrado fica visivel
    assert any("bloco 1" in msg for msg in erros().get("iphone", []))


def test_bloco_sem_gatilho_ou_texto_e_ignorado_com_erro(sf):
    blocos = json.dumps([{"gatilho": "", "texto": "sem gatilho"}])
    with sf() as s:
        s.add(ProfileOverride(profile_key="macbook", prompt_blocks=blocos))
        s.commit()
        aplicar(s)
    assert get_profile("macbook").prompt_blocks == ()
    assert erros().get("macbook")


def test_compilar_blocos_direto():
    ok = compilar_blocos("x", json.dumps([{"gatilho": "abc", "texto": "y"}]))
    assert len(ok) == 1
    assert ok[0][0].search("ABCdef")  # IGNORECASE

    vazio = compilar_blocos("x", None)
    assert vazio == ()

    torto = compilar_blocos("x", "nao e json valido")
    assert torto == ()


# --------------------------------------------------------------- recarga

def test_checagem_devida_respeita_o_intervalo():
    limpar_cache()
    assert checagem_devida(agora=0.0) is True


def test_recarga_so_acontece_quando_o_carimbo_muda_inclusive_apagando_a_ultima_linha(sf):
    limpar_cache()
    with sf() as s:
        assert talvez_recarregar(s, agora=0.0) is True  # primeira vez, sempre recarrega
        assert get_profile("iphone").display_name != "Override 1"

        # dentro do intervalo: nem checa o banco, mesmo que algo tenha mudado
        s.add(ProfileOverride(profile_key="iphone", display_name="Override 1"))
        s.commit()
        assert talvez_recarregar(s, agora=1.0) is False
        assert get_profile("iphone").display_name != "Override 1"

        # intervalo vencido, carimbo mudou (uma linha nova): recarrega
        assert talvez_recarregar(s, agora=11.0) is True
        assert get_profile("iphone").display_name == "Override 1"

        # intervalo vencido, carimbo igual: nao recarrega (mas checou)
        assert talvez_recarregar(s, agora=22.0) is False

        # apaga a UNICA linha: o carimbo volta a (0, None, 0, None), e isso
        # tambem tem que disparar a recarga (o "voltar ao padrao")
        s.delete(s.get(ProfileOverride, "iphone"))
        s.commit()
        assert talvez_recarregar(s, agora=33.0) is True
        assert get_profile("iphone").display_name != "Override 1"


def test_recarga_cobre_as_duas_tabelas(sf):
    """Criar um perfil (custom_profiles) tem que mudar o carimbo tanto quanto
    editar um perfil de codigo (profile_overrides): senao um perfil criado
    nunca chegaria ao worker."""
    limpar_cache()
    with sf() as s:
        assert talvez_recarregar(s, agora=0.0) is True
        s.add(CustomProfile(key="airfryer", display_name="Air Fryer"))
        s.commit()
        assert talvez_recarregar(s, agora=0.5) is False  # dentro do intervalo
        assert talvez_recarregar(s, agora=11.0) is True
    assert get_profile("airfryer").key == "airfryer"


# ------------------------------------------------------------------ saude

def _analise(s, listing, **kw):
    defaults = dict(listing_id=listing.id, trigger="new", status="done")
    defaults.update(kw)
    a = Analysis(**defaults)
    s.add(a)
    return a


def test_saude_conta_coletados_analisados_com_chave_e_referencia(sf):
    with sf() as s:
        busca = make_search(s, profile_key="iphone")
        l1 = make_listing(s, search=busca)
        l2 = make_listing(s, search=busca)
        l3 = make_listing(s, search=busca)
        _analise(s, l1, profile_key="iphone", status="done",
                variant_key="iphone_13_pro_128", ref_price=500.0)
        _analise(s, l2, profile_key="iphone", status="done",
                fallback_key="iphone_13")
        _analise(s, l3, profile_key="iphone", status="pending")
        s.commit()
        item = saude(s)["iphone"]

    assert item["coletados"] == 3
    assert item["analisados"] == 2  # so os "done" contam
    assert item["com_chave"] == 2
    assert item["com_referencia"] == 1
    assert item["mudo"] is False


def test_saude_conta_os_cortados_pelo_titulo(sf):
    from app.products.base import VEREDITO_SEM_PALAVRA
    with sf() as s:
        busca = make_search(s, profile_key="iphone")
        _analise(s, make_listing(s, search=busca), profile_key="iphone",
                status="skipped", verdict=VEREDITO_SEM_PALAVRA)
        _analise(s, make_listing(s, search=busca), profile_key="iphone",
                status="done")
        s.commit()
        assert saude(s)["iphone"]["sem_palavra"] == 1


def test_saude_perfil_sem_nada_ainda_nao_aparece(sf):
    with sf() as s:
        assert saude(s) == {}


def test_perfil_mudo_dispara_o_selo(sf):
    with sf() as s:
        busca = make_search(s, profile_key="rayban")
        for _ in range(LIMIAR_PERFIL_MUDO):
            listing = make_listing(s, search=busca)
            _analise(s, listing, profile_key="rayban", status="done")
        s.commit()
        item = saude(s)["rayban"]

    assert item["analisados"] == LIMIAR_PERFIL_MUDO
    assert item["com_chave"] == 0
    assert item["mudo"] is True


def test_perfil_com_uma_chave_nao_dispara_o_selo_mesmo_com_volume(sf):
    with sf() as s:
        busca = make_search(s, profile_key="rayban")
        for i in range(LIMIAR_PERFIL_MUDO):
            listing = make_listing(s, search=busca)
            chave = "rayban_meta" if i == 0 else None
            _analise(s, listing, profile_key="rayban", status="done",
                    variant_key=chave)
        s.commit()
        item = saude(s)["rayban"]

    assert item["analisados"] == LIMIAR_PERFIL_MUDO
    assert item["com_chave"] == 1
    assert item["mudo"] is False


def test_perfil_abaixo_do_limiar_nao_dispara_o_selo(sf):
    with sf() as s:
        busca = make_search(s, profile_key="rayban")
        for _ in range(LIMIAR_PERFIL_MUDO - 1):
            listing = make_listing(s, search=busca)
            _analise(s, listing, profile_key="rayban", status="done")
        s.commit()
        item = saude(s)["rayban"]

    assert item["mudo"] is False
