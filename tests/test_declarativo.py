"""Testes do perfil declarativo (`app/products/declarativo.py`, T1.20).

O que se exercita aqui e a porta de DADO que vira perfil sem codigo: a
validacao da chave, os normalizadores que a rota de criacao usa na escrita
(`tokens`, `mapa_de_sinonimos`) e `montar`, que soma o vocabulario da linha ao
do perfil generico e devolve um `ProductProfile` que roda de verdade no motor
declarativo (T1.5).
"""
import json
from types import SimpleNamespace

from app.products import generico
from app.products.declarativo import (
    KEY_RX,
    KEYS_RESERVADAS,
    key_invalida,
    mapa_de_sinonimos,
    montar,
    tokens,
)


def _linha(**kw):
    base = dict(
        key="watch2", display_name="Relogios genericos", display_name_plural=None,
        noun=None, prompt_rules=None, sinonimos=None, ruido=None, acompanha=None,
        ref_price_floor_eur=None, example_url=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------- key_invalida

class TestKeyInvalida:
    def test_chave_valida_nao_da_motivo(self):
        assert key_invalida("airfryer") is None

    def test_chave_de_dois_caracteres_vale(self):
        assert key_invalida("ab") is None

    def test_chave_de_um_caractere_nao_vale(self):
        assert key_invalida("a") is not None

    def test_chave_com_treze_caracteres_nao_vale(self):
        assert not KEY_RX.match("a" * 13)
        assert key_invalida("a" * 13) is not None

    def test_chave_com_doze_caracteres_vale(self):
        assert key_invalida("a" * 12) is None

    def test_chave_comecando_com_digito_nao_vale(self):
        assert key_invalida("1watch") is not None

    def test_chave_com_maiuscula_nao_vale(self):
        assert key_invalida("Watch2") is not None

    def test_chave_com_underscore_no_meio_vale(self):
        assert key_invalida("air_fryer") is None

    def test_chave_vazia_nao_vale(self):
        assert key_invalida("") is not None
        assert key_invalida(None) is not None

    def test_toda_chave_reservada_e_recusada(self):
        for reservada in KEYS_RESERVADAS:
            assert key_invalida(reservada) is not None

    def test_reservadas_sao_os_perfis_de_codigo(self):
        assert KEYS_RESERVADAS == {
            "generico", "iphone", "macbook", "ipad", "watch", "rayban", "veiculo"}

    def test_chave_parecida_com_reservada_nao_sequestra(self):
        # "watch2" nao e "watch": nao pode ser rejeitada so por comecar igual
        assert key_invalida("watch2") is None


# --------------------------------------------------------------------- tokens

class TestTokens:
    def test_frase_com_espaco_vira_dois_tokens(self):
        # "c" sai: token de 1 caractere e o resto de "usb-c".
        assert tokens(["cable usb-c"]) == ["cable", "usb"]

    def test_token_de_um_caractere_sai(self):
        assert tokens(["usb-c"]) == ["usb"]

    def test_dedup_preserva_a_primeira_ordem(self):
        assert tokens(["caja", "caja grande"]) == ["caja", "grande"]

    def test_item_nao_string_e_ignorado(self):
        assert tokens(["caja", 5, None, ["x"]]) == ["caja"]

    def test_valor_que_nao_e_lista_vira_lista_vazia(self):
        assert tokens("caja") == []
        assert tokens(None) == []
        assert tokens({"a": 1}) == []

    def test_acentos_e_maiusculas_sao_canonizados(self):
        assert tokens(["Cámara"]) == ["camara"]


# --------------------------------------------------------------- mapa_de_sinonimos

class TestMapaDeSinonimos:
    def test_par_simples_e_canonizado_dos_dois_lados(self):
        assert mapa_de_sinonimos({"iWatch": "Apple Watch"}) == {
            "iwatch": "apple_watch"}

    def test_chave_com_espaco_e_canonizada_na_escrita(self):
        # e o item 6 do Passo 1 do brief: sinonimo com espaco e canonizado.
        assert mapa_de_sinonimos({"reloj apple": "reloj apple watch"}) == {
            "reloj_apple": "reloj_apple_watch"}

    def test_par_identico_apos_canonizar_e_descartado(self):
        assert mapa_de_sinonimos({"mx keys mini": "MX Keys Mini"}) == {}

    def test_lado_vazio_e_descartado(self):
        assert mapa_de_sinonimos({"": "algo", "algo": ""}) == {}

    def test_valor_que_nao_e_dict_vira_dict_vazio(self):
        assert mapa_de_sinonimos(["a", "b"]) == {}
        assert mapa_de_sinonimos(None) == {}


# ------------------------------------------------------------------------ montar

class TestMontar:
    def test_perfil_roda_no_motor_com_prefixo_proprio(self):
        perfil = montar(_linha(key="watch2", display_name="Relogios"))
        fina, grossa, _assumidas = perfil.build_keys(
            {"marca": "Apple", "modelo": "Apple Watch Series 9", "variante": "45mm"})
        assert grossa.startswith("watch2_")
        assert fina is None or fina.startswith("watch2_")

    def test_display_name_e_noun_caem_no_padrao_quando_ausentes(self):
        perfil = montar(_linha(display_name="", noun=None))
        assert perfil.key == "watch2"
        assert perfil.noun == "produto"

    def test_prompt_rules_cai_no_padrao_do_generico_quando_ausente(self):
        perfil = montar(_linha(prompt_rules=None))
        assert perfil.prompt_rules == generico._PROMPT_RULES

    def test_prompt_rules_proprio_e_preservado(self):
        perfil = montar(_linha(prompt_rules="regra especifica do air fryer"))
        assert perfil.prompt_rules == "regra especifica do air fryer"

    def test_piso_de_preco_cai_no_padrao_do_generico_quando_ausente(self):
        perfil = montar(_linha(ref_price_floor_eur=None))
        assert perfil.ref_price_floor_eur == generico.PROFILE.ref_price_floor_eur

    def test_piso_de_preco_proprio_e_preservado(self):
        perfil = montar(_linha(ref_price_floor_eur=25))
        assert perfil.ref_price_floor_eur == 25

    def test_vocabulario_da_linha_e_somado_ao_do_generico_nao_substitui(self):
        # "nuevo" e ruido do GENERICO; o vocabulario do perfil criado nao o
        # apaga, so acrescenta.
        perfil = montar(_linha(ruido=json.dumps(["premium"])))
        fina, grossa, _ = perfil.build_keys(
            {"marca": "Xiaomi", "modelo": "Robot Vacuum Nuevo Premium"})
        assert "nuevo" not in (grossa or "") and "nuevo" not in (fina or "")
        assert "premium" not in (grossa or "") and "premium" not in (fina or "")

    def test_sinonimo_da_linha_remapeia_so_neste_perfil(self):
        perfil = montar(_linha(
            sinonimos=json.dumps({"robo aspirador": "aspiradora robot"})))
        _fina, grossa, _ = perfil.build_keys(
            {"marca": "Xiaomi", "modelo": "Robo Aspirador X10"})
        assert "aspiradora_robot" in grossa

    def test_colunas_json_tortas_nao_derrubam_montar(self):
        perfil = montar(_linha(sinonimos="{nao e json", ruido="tambem nao",
                                acompanha="[1, 2"))
        fina, grossa, _ = perfil.build_keys(
            {"marca": "Apple", "modelo": "Apple Watch Series 9"})
        assert grossa.startswith("watch2_")

    def test_example_url_e_display_name_plural_vazios_caem_em_string_vazia(self):
        perfil = montar(_linha(example_url=None, display_name_plural=None))
        assert perfil.example_url == ""
        assert perfil.display_name_plural == ""

    def test_afirma_chaves_conhecidas_e_sempre_true(self):
        assert montar(_linha()).afirma_chaves_conhecidas is True

    def test_defeito_e_penalidade_vem_do_generico(self):
        perfil = montar(_linha())
        assert perfil.grave_defect_rx is generico.PROFILE.grave_defect_rx
        assert perfil.text_flags is generico.PROFILE.text_flags
        assert perfil.score_penalty is generico.PROFILE.score_penalty
