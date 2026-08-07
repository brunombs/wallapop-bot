"""Testes da espinha dos perfis de produto (registro, sobreposicao, estado)."""
import json
from pathlib import Path

import pytest

from app.products.base import (
    _EFETIVO,
    _REGISTRY,
    ProductProfile,
    all_profiles,
    aplicar_efetivos,
    declarou_defeito,
    default_profile_key,
    estado_declarado,
    get_profile,
    perfis_de_codigo,
    register,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text())


def perfil(key: str, **kwargs) -> ProductProfile:
    """Perfil minimo, so com os campos obrigatorios, para exercitar o registro."""
    base = dict(
        key=key,
        display_name=key.title(),
        noun=key,
        prompt_rules="",
        extra_fields={},
        build_keys=lambda _d: (None, None, []),
        label=lambda _vk: key,
        spec_props=(),
    )
    base.update(kwargs)
    return ProductProfile(**base)


@pytest.fixture(autouse=True)
def registro_limpo():
    """Cada teste mexe em dicionarios de modulo, entao restaura o estado depois."""
    reg = dict(_REGISTRY)
    efe = dict(_EFETIVO)
    yield
    _REGISTRY.clear()
    _REGISTRY.update(reg)
    _EFETIVO.clear()
    _EFETIVO.update(efe)


class TestRegistro:
    def test_registra_e_recupera(self):
        p = perfil("generico")
        register(p)
        assert get_profile("generico") is p
        assert p in perfis_de_codigo()
        assert p in all_profiles()

    def test_chave_desconhecida_cai_no_padrao(self):
        assert default_profile_key() == "generico"
        p = perfil("generico")
        register(p)
        register(perfil("iphone"))
        assert get_profile("nao_existe") is p
        assert get_profile(None) is p
        assert get_profile("") is p

    def test_ordem_estavel_codigo_antes_de_criado(self):
        register(perfil("generico"))
        register(perfil("iphone"))
        register(perfil("macbook"))
        register(perfil("ipad"))
        register(perfil("watch"))
        register(perfil("rayban"))
        aplicar_efetivos({"zzz": perfil("zzz"), "aaa": perfil("aaa")})
        chaves = [p.key for p in all_profiles()]
        # A ordem dos de codigo e a do import em `app/products/__init__.py`, e
        # e ela que define a ordem do `<select>` de tipo de produto: perfil
        # novo entra no fim, e os criados pelo painel vem depois, alfabeticos.
        assert chaves == [
            "generico", "iphone", "macbook", "ipad", "watch", "rayban", "aaa", "zzz",
        ]


class TestSobreposicao:
    def test_efetivo_ganha_do_codigo(self):
        register(perfil("generico"))
        sobreposto = perfil("generico", display_name="Generico do painel")
        aplicar_efetivos({"generico": sobreposto})
        assert get_profile("generico") is sobreposto
        # o registro de codigo continua intacto (e a verdade de base)
        assert perfis_de_codigo()[0].display_name == "Generico"

    def test_re_registro_invalida_o_efetivo(self):
        register(perfil("generico"))
        aplicar_efetivos({"generico": perfil("generico", display_name="Sobreposto")})
        novo = perfil("generico", display_name="Nova versao do codigo")
        register(novo)
        assert get_profile("generico") is novo

    def test_aplicar_efetivos_troca_o_mapa_inteiro(self):
        register(perfil("generico"))
        antigo = perfil("generico", display_name="Antigo")
        aplicar_efetivos({"generico": antigo})
        novo = perfil("generico", display_name="Novo")
        aplicar_efetivos({"generico": novo})
        assert get_profile("generico") is novo
        # o mapa anterior foi descartado, nao mesclado
        aplicar_efetivos({})
        assert get_profile("generico").display_name == "Generico"


class TestPadroesDoContrato:
    def test_piso_de_preco_em_euros(self):
        assert perfil("generico").ref_price_floor_eur == 100

    def test_padroes_inertes(self):
        p = perfil("generico")
        assert p.is_ambiguous("qualquer") is False
        assert p.corroborate is None
        assert p.unknown_spec({}) is None
        assert p.denied_spec({}) is None
        assert p.grave_defect_rx is None
        assert p.text_flags is None
        assert p.score_penalty({}) == 0.0
        assert p.out_of_scope("qualquer titulo") is False
        assert p.afirma_chaves_conhecidas is False
        assert p.prompt_blocks == ()
        assert p.display_name_plural == ""
        assert p.example_url == ""

    def test_e_imutavel(self):
        from dataclasses import FrozenInstanceError

        p = perfil("generico")
        with pytest.raises(FrozenInstanceError):
            p.key = "outro"  # type: ignore[misc]


class TestTextoForte:
    """Titulo + descricao com o LIMITE entre os dois campos preservado."""

    def test_junta_com_pausa_de_frase(self):
        from app.products.base import PAUSA_ENTRE_CAMPOS, texto_forte

        assert PAUSA_ENTRE_CAMPOS == ". "
        # O espaco apagaria o limite: um titulo terminado no nome do modelo e
        # uma descricao comecada em numero viram "ultra 2", e o perfil do Watch
        # le aquele "2" como geracao.
        assert texto_forte("Apple Watch Ultra", "2 cargadores incluidos") == (
            "Apple Watch Ultra. 2 cargadores incluidos"
        )

    def test_nao_dobra_a_pontuacao_que_ja_existe(self):
        from app.products.base import texto_forte

        assert texto_forte("Apple Watch Ultra.", "Impecable") == (
            "Apple Watch Ultra. Impecable"
        )
        assert texto_forte("Apple Watch Ultra!", "Impecable") == (
            "Apple Watch Ultra! Impecable"
        )

    @pytest.mark.parametrize(
        "partes,esperado",
        [
            ((), ""),
            ((None, None), ""),
            (("", "  "), ""),
            (("so o titulo", None), "so o titulo"),
            ((None, "so a descricao"), "so a descricao"),
            (("  com espaco  ", " e mais  "), "com espaco. e mais"),
        ],
    )
    def test_campo_vazio_nao_vira_pontuacao_solta(self, partes, esperado):
        from app.products.base import texto_forte

        assert texto_forte(*partes) == esperado


class TestEstadoDeclarado:
    def test_fixture_real_de_detalhe(self):
        attrs = load("item_detail.json")["type_attributes"]
        assert attrs["condition"]["value"] == "as_good_as_new"
        assert estado_declarado(attrs) == "as_good_as_new"
        # o lado bom do menu nunca vale nota
        assert declarou_defeito(attrs) is False

    def test_lado_defeito_do_menu(self):
        attrs = {"condition": {"value": "has_given_it_all", "text": "Lo ha dado todo"}}
        assert estado_declarado(attrs) == "has_given_it_all"
        assert declarou_defeito(attrs) is True

    @pytest.mark.parametrize(
        "valor",
        ["un_opened", "in_box", "new", "as_good_as_new", "good", "fair"],
    )
    def test_demais_valores_do_menu_nao_sao_defeito(self, valor):
        attrs = {"condition": {"value": valor}}
        assert estado_declarado(attrs) == valor
        assert declarou_defeito(attrs) is False

    def test_sem_condition_ou_sem_attrs(self):
        assert estado_declarado(None) is None
        assert estado_declarado({}) is None
        assert estado_declarado({"condition": {}}) is None
        assert estado_declarado({"condition": None}) is None
        assert declarou_defeito(None) is False
        assert declarou_defeito({}) is False

    def test_string_achatada_em_condition_e_exibicao_e_nao_vale_nota(self):
        """`condition` achatado e o texto que a PESSOA le, nunca o valor fechado.

        O normalizador do detalhe guarda ali "Como nuevo" e "Lo ha dado todo",
        e so em `condition_value` guarda `as_good_as_new`/`has_given_it_all`.
        Enquanto esta funcao aceitava a string solta, ela devolvia a frase em
        espanhol como se fosse valor de maquina: `declarou_defeito` comparava
        "Lo ha dado todo" com a lista fechada, nunca casava, e a porta ficava
        MORTA em producao enquanto testes que fabricavam
        `{"condition": "has_given_it_all"}` na mao passavam de verde.
        """
        assert estado_declarado({"condition": "Lo ha dado todo"}) is None
        assert declarou_defeito({"condition": "Lo ha dado todo"}) is False
        # a forma achatada que VALE e a chave dedicada
        assert estado_declarado({"condition_value": "has_given_it_all"}) \
            == "has_given_it_all"
        assert declarou_defeito({"condition_value": "has_given_it_all"}) is True

    def test_valor_de_maquina_vence_o_texto_de_exibicao(self):
        attrs = {"condition": {"value": "good", "text": "En buen estado"},
                 "condition_value": "has_given_it_all"}
        assert estado_declarado(attrs) == "has_given_it_all"
        assert declarou_defeito(attrs) is True
