"""Tests for the product profile registry and declared condition."""

import json
from pathlib import Path

import pytest

from app.products.base import (
    _REGISTRY,
    ProductProfile,
    all_profiles,
    declarou_defeito,
    estado_declarado,
    get_profile,
    register,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text())


def perfil(key: str, **kwargs) -> ProductProfile:
    """Minimal profile with only the required fields."""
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
    """Restores the module-level registry after each test."""
    reg = dict(_REGISTRY)
    yield
    _REGISTRY.clear()
    _REGISTRY.update(reg)


class TestRegistro:
    def test_perfil_registrado_pode_ser_recuperado(self):
        p = perfil("generico")
        register(p)
        assert get_profile("generico") is p
        assert p in all_profiles()

    def test_chave_desconhecida_cai_no_padrao(self):
        p = perfil("generico")
        register(p)
        register(perfil("iphone"))
        assert get_profile("nao_existe") is p
        assert get_profile(None) is p
        assert get_profile("") is p

    def test_ordem_estavel_de_registro(self):
        register(perfil("generico"))
        register(perfil("iphone"))
        register(perfil("macbook"))
        register(perfil("ipad"))
        register(perfil("watch"))
        register(perfil("rayban"))
        register(perfil("veiculo"))
        chaves = [p.key for p in all_profiles()]
        # Import order in `app/products/__init__.py` sets the order of the product
        # type select: new profiles go last.
        assert chaves == [
            "generico",
            "iphone",
            "macbook",
            "ipad",
            "watch",
            "rayban",
            "veiculo",
        ]


class TestPadroesDoContrato:
    def test_piso_de_preco_em_euros(self):
        assert perfil("generico").ref_price_floor_eur == 100

    def test_perfil_sem_extras_nao_interfere_em_nada(self):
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

    def test_perfil_e_imutavel(self):
        from dataclasses import FrozenInstanceError

        p = perfil("generico")
        with pytest.raises(FrozenInstanceError):
            p.key = "outro"  # type: ignore[misc]


class TestTextoForte:
    """Title plus description, keeping the boundary between the two."""

    def test_junta_com_pausa_de_frase(self):
        from app.products.base import PAUSA_ENTRE_CAMPOS, texto_forte

        assert PAUSA_ENTRE_CAMPOS == ". "
        # A plain space would turn "Watch Ultra" + "2 cargadores" into "ultra 2".
        assert texto_forte("Apple Watch Ultra", "2 cargadores incluidos") == (
            "Apple Watch Ultra. 2 cargadores incluidos"
        )

    def test_nao_dobra_a_pontuacao_que_ja_existe(self):
        from app.products.base import texto_forte

        assert texto_forte("Apple Watch Ultra.", "Impecable") == ("Apple Watch Ultra. Impecable")
        assert texto_forte("Apple Watch Ultra!", "Impecable") == ("Apple Watch Ultra! Impecable")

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
        # the good end of the menu never counts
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
        """A flat `condition` string is display text, not the closed-set value.

        The machine value lives in `condition_value`.
        """
        assert estado_declarado({"condition": "Lo ha dado todo"}) is None
        assert declarou_defeito({"condition": "Lo ha dado todo"}) is False
        # the flat form that counts is the dedicated key
        assert estado_declarado({"condition_value": "has_given_it_all"}) == "has_given_it_all"
        assert declarou_defeito({"condition_value": "has_given_it_all"}) is True

    def test_valor_de_maquina_vence_o_texto_de_exibicao(self):
        attrs = {
            "condition": {"value": "good", "text": "En buen estado"},
            "condition_value": "has_given_it_all",
        }
        assert estado_declarado(attrs) == "has_given_it_all"
        assert declarou_defeito(attrs) is True
