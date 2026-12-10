"""Testes do perfil iPad (`app/products/ipad.py`): quatro linhas, quatro cortes.

O iPad e o primeiro perfil com LINHAS de corte diferentes no mesmo catalogo, e
cada uma pediu emprestado o molde de um perfil que ja existia:

- base e mini cortam por NUMERO de geracao (molde iPhone: base >= 10, mini >= 7);
- pro corta por CHIP (molde MacBook: M1 em diante; a era Intel/A-series fica fora);
- air corta por geracao COM alias de chip ("iPad Air M2" e o Air 6), que e o
  hibrido dos dois.

Tres destinos para um modelo, e a diferenca entre eles e o que o painel mostra:

- iPad reconhecido abaixo do corte (iPad 9, Air 4, mini 6, Pro de 2018): CALADO;
- geracao ou chip acima do conhecido: tratado como real, vira chave, sem aviso;
- qualquer outra coisa (galaxy tab, lixo): aviso de catalogo incompleto.

A chave carrega a CONECTIVIDADE (wifi/cell) porque ela muda o preco; o tamanho
de tela NAO entra, por decisao do planejamento (risco aceito e registrado no
modulo).
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.products import senales_es
from app.products.base import get_profile
from app.products.ipad import (
    _AIR_CHIP_ALIAS,
    _ANO_FUTURO,
    _ANO_PARA_CHIP_PRO,
    _FLAGS,
    _GRAVE_RX,
    _MINIMOS,
    _MODELOS,
    _PESOS,
    _PROMPT_RULES,
    _STORAGES,
    PROFILE,
    _ano_e_base,
    _base_storage,
    _corroborate,
    _denied_spec,
    _frase_modelos_reais,
    _normalize_model,
    _out_of_scope,
    _text_flags,
    _unknown_spec,
)

RAIZ = Path(__file__).resolve().parents[1]

IPAD = get_profile("ipad")


def _chave(data, strong, weak=""):
    """Do payload do LLM ate a chave, passando pela corroboracao."""
    eff, ev = _corroborate(data, strong, weak)
    variante, _fallback, assumidos = IPAD.build_keys(eff)
    return variante, assumidos, ev


class TestRegistro:
    def test_identidade_do_perfil(self):
        assert PROFILE.key == "ipad"
        assert PROFILE.display_name == "iPad"
        # O plural e DECLARADO (colar "s" no display_name e o bug que o campo
        # existe para evitar).
        assert PROFILE.display_name_plural == "iPads"
        assert PROFILE.noun == "iPad"
        assert PROFILE.example_url.startswith("https://es.wallapop.com/")

    def test_piso_de_preco(self):
        # Decisao 3 da spec: iPad tem piso proprio de 60 EUR (a linha comeca
        # mais barata que iPhone e MacBook, e o piso padrao de 100 apagaria
        # comparavel legitimo).
        assert PROFILE.ref_price_floor_eur == 60

    def test_spec_props_do_wallapop(self):
        assert PROFILE.spec_props == ("brand", "model", "storage_capacity", "condition")

    def test_importar_o_pacote_basta_para_registrar(self):
        codigo = "import app.products as p; print(p.get_profile('ipad').key)"
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "ipad"

    def test_hooks_ligados_no_perfil(self):
        # Escrever a funcao nao basta: ela precisa estar ligada no perfil.
        assert PROFILE.corroborate is not None
        assert PROFILE.text_flags is not None
        assert PROFILE.grave_defect_rx is not None
        assert PROFILE.unknown_spec({"model": "galaxy tab s9"}) is not None
        assert PROFILE.out_of_scope("ipad air 4") is True
        assert PROFILE.score_penalty({"flags": ["pantalla_rota"]}) == -10


class TestCatalogoCoerente:
    def test_toda_entrada_tem_ano_e_base_real(self):
        for chave, (ano, base) in _MODELOS.items():
            assert 2020 <= ano <= _ANO_FUTURO, chave
            assert base in _STORAGES, chave

    def test_o_catalogo_do_brief_esta_inteiro(self):
        assert _MODELOS == {
            "ipad_10": (2022, 64),
            "ipad_11": (2025, 128),
            "ipad_air_5": (2022, 64),
            "ipad_air_6": (2024, 128),
            "ipad_air_7": (2025, 128),
            "ipad_pro_m1": (2021, 128),
            "ipad_pro_m2": (2022, 128),
            "ipad_pro_m4": (2024, 256),
            "ipad_pro_m5": (2025, 256),
            "ipad_mini_7": (2024, 128),
        }

    def test_cortes_por_linha(self):
        assert _MINIMOS == {"ipad": 10, "ipad_air": 5, "ipad_mini": 7}

    def test_alias_de_chip_do_air(self):
        assert _AIR_CHIP_ALIAS == {"m1": 5, "m2": 6, "m3": 7}

    def test_toda_entrada_do_catalogo_sobrevive_a_normalizacao(self):
        # O catalogo nao pode conter chave que o proprio parser rejeite: seria
        # um modelo afirmado no prompt e depois recusado no codigo.
        for chave in _MODELOS:
            assert _normalize_model(chave) == chave, chave


class TestNormalizacao:
    @pytest.mark.parametrize(
        "entrada,esperado",
        [
            ("ipad_10", "ipad_10"),
            ("iPad 10", "ipad_10"),
            ("iPad 10a generacion", "ipad_10"),
            ("iPad 10ª generación", "ipad_10"),
            ("iPad decima generacion", "ipad_10"),
            ("ipad 11", "ipad_11"),
            ("ipad_air_5", "ipad_air_5"),
            ("iPad Air 5", "ipad_air_5"),
            ("ipad air m1", "ipad_air_5"),
            ("ipad air m2", "ipad_air_6"),
            ("iPad Air M3 256GB", "ipad_air_7"),
            ("iPad Air 11 pulgadas M2", "ipad_air_6"),
            ("ipad_pro_m4", "ipad_pro_m4"),
            ("iPad Pro M4 11 pulgadas", "ipad_pro_m4"),
            ("iPad Pro 2021", "ipad_pro_m1"),
            ("ipad pro 2022", "ipad_pro_m2"),
            ("iPad Pro M2 2022", "ipad_pro_m2"),
            ("ipad_mini_7", "ipad_mini_7"),
            ("iPad Mini 7 (2024)", "ipad_mini_7"),
        ],
    )
    def test_grafias_reais_de_anuncio(self, entrada, esperado):
        assert _normalize_model(entrada) == esperado

    @pytest.mark.parametrize(
        "entrada",
        ["galaxy tab s9", "lenovo tab p11", "iphone 13", "macbook air m1", "", None],
    )
    def test_o_que_nao_e_ipad(self, entrada):
        assert _normalize_model(entrada) is None

    @pytest.mark.parametrize("bruto", ["ipad", "iPad Air", "iPad Pro", "iPad mini"])
    def test_linha_sem_geracao_nao_vira_modelo(self, bruto):
        # "Se o anuncio disser so iPad, OMITA": chutar a geracao aqui seria
        # inventar o comparavel, que e onde o dinheiro mora.
        assert _normalize_model(bruto) is None


class TestCortePorLinha:
    """A fronteira do dinheiro, linha por linha."""

    @pytest.mark.parametrize("dentro", ["ipad_10", "iPad 10", "ipad_11"])
    def test_base_entra_da_decima_em_diante(self, dentro):
        assert _normalize_model(dentro) is not None

    @pytest.mark.parametrize("fora", ["ipad_9", "iPad 9", "iPad 9a generacion", "ipad 8", "iPad 5"])
    def test_base_abaixo_da_decima_fica_fora(self, fora):
        assert _normalize_model(fora) is None

    @pytest.mark.parametrize("dentro", ["ipad_air_5", "ipad air m1", "ipad_air_6"])
    def test_air_entra_do_quinto_em_diante(self, dentro):
        assert _normalize_model(dentro) is not None

    @pytest.mark.parametrize("fora", ["ipad_air_4", "iPad Air 4", "iPad Air 2", "ipad air 1"])
    def test_air_abaixo_do_quinto_fica_fora(self, fora):
        assert _normalize_model(fora) is None

    @pytest.mark.parametrize("dentro", ["ipad_pro_m1", "iPad Pro 2021", "ipad_pro_m2"])
    def test_pro_entra_do_m1_em_diante(self, dentro):
        assert _normalize_model(dentro) is not None

    @pytest.mark.parametrize(
        "fora",
        ["iPad Pro 2018", "iPad Pro 2020", "iPad Pro 12.9 A12X", "ipad pro a12z"],
    )
    def test_pro_da_era_anterior_ao_m1_fica_fora(self, fora):
        # O corte do Pro e por CHIP (molde MacBook): sem chip M, sem chave.
        assert _normalize_model(fora) is None

    @pytest.mark.parametrize("dentro", ["ipad_mini_7", "iPad mini 7"])
    def test_mini_entra_do_setimo_em_diante(self, dentro):
        assert _normalize_model(dentro) is not None

    @pytest.mark.parametrize("fora", ["ipad_mini_6", "iPad mini 6", "iPad Mini 2"])
    def test_mini_abaixo_do_setimo_fica_fora(self, fora):
        assert _normalize_model(fora) is None


class TestFuturoPorRegra:
    """A Apple lanca iPad novo com frequencia: o modelo seguinte tem que
    funcionar sem ninguem abrir este arquivo (a licao do iPhone)."""

    @pytest.mark.parametrize(
        "bruto,esperado",
        [
            ("ipad 12", "ipad_12"),
            ("iPad Air 8", "ipad_air_8"),
            ("iPad Air M4", "ipad_air_8"),
            ("ipad pro m6", "ipad_pro_m6"),
            ("iPad mini 8", "ipad_mini_8"),
        ],
    )
    def test_acima_do_conhecido_e_aceito(self, bruto, esperado):
        assert _normalize_model(bruto) == esperado

    @pytest.mark.parametrize(
        "futuro,base",
        [("ipad_12", 128), ("ipad_air_8", 128), ("ipad_pro_m6", 256), ("ipad_mini_8", 128)],
    )
    def test_futuro_herda_a_base_do_ultimo_conhecido_da_linha(self, futuro, base):
        assert _base_storage(futuro) == base

    def test_futuro_herda_o_ano_declarado(self):
        assert _ano_e_base("ipad_12") == (_ANO_FUTURO, 128)
        assert _ano_e_base("ipad_pro_m6") == (_ANO_FUTURO, 256)

    def test_futuro_vira_chave_completa(self):
        vk, fb, assumed = IPAD.build_keys({"model": "iPad Air 8"})
        assert vk == "ipad_air_8_128_wifi"
        assert fb == "ipad_air_8"
        assert assumed == ["capacidade", "conectividade"]


class TestCapacidadeBase:
    @pytest.mark.parametrize(
        "modelo,base",
        [
            ("ipad_10", 64),
            ("ipad_11", 128),
            ("ipad_air_5", 64),
            ("ipad_air_6", 128),
            ("ipad_air_7", 128),
            ("ipad_pro_m1", 128),
            ("ipad_pro_m2", 128),
            ("ipad_pro_m4", 256),
            ("ipad_pro_m5", 256),
            ("ipad_mini_7", 128),
        ],
    )
    def test_base_de_cada_modelo(self, modelo, base):
        assert _base_storage(modelo) == base

    @pytest.mark.parametrize("fora", ["ipad_9", "ipad_air_4", "ipad_mini_6"])
    def test_fora_do_corte_nao_tem_base(self, fora):
        assert _base_storage(fora) is None


class TestChaves:
    """A chave da secao 8: linha + geracao/chip + capacidade + celular sim/nao."""

    def test_tudo_informado(self):
        vk, fb, assumed = IPAD.build_keys(
            {"model": "ipad air m2", "storage_gb": 256, "cellular": True}
        )
        assert vk == "ipad_air_6_256_cell"
        assert fb == "ipad_air_6"
        assert assumed == []

    def test_conectividade_ausente_assume_wifi(self):
        # WiFi e a configuracao mais barata: se o preco e bom no pior caso, e
        # bom de verdade.
        vk, _, assumed = IPAD.build_keys({"model": "ipad_air_6", "storage_gb": 256})
        assert vk == "ipad_air_6_256_wifi"
        assert assumed == ["conectividade"]

    def test_celular_negado_nao_e_suposicao(self):
        vk, _, assumed = IPAD.build_keys({"model": "ipad_10", "storage_gb": 64, "cellular": False})
        assert vk == "ipad_10_64_wifi"
        assert assumed == []

    def test_sem_capacidade_assume_a_base(self):
        vk, _, assumed = IPAD.build_keys({"model": "ipad_pro_m4"})
        assert vk == "ipad_pro_m4_256_wifi"
        assert assumed == ["capacidade", "conectividade"]

    def test_arredonda_para_o_degrau_real(self):
        assert IPAD.build_keys({"model": "ipad_10", "storage_gb": 65})[0] == ("ipad_10_64_wifi")
        assert IPAD.build_keys({"model": "ipad_pro_m5", "storage_gb": 2000})[0] == (
            "ipad_pro_m5_2048_wifi"
        )

    @pytest.mark.parametrize(
        "modelo,gb,esperado",
        [
            ("ipad_pro_m4", 128, "ipad_pro_m4_256_wifi"),
            ("ipad_11", 64, "ipad_11_128_wifi"),
            ("ipad_air_6", 64, "ipad_air_6_128_wifi"),
            ("ipad_mini_7", 64, "ipad_mini_7_128_wifi"),
        ],
    )
    def test_capacidade_abaixo_da_base_sobe_para_a_base(self, modelo, gb, esperado):
        # Capacidade que a Apple nunca vendeu naquele modelo nao e configuracao
        # rara, e dado errado, e a chave fantasma vira preco de referencia de si
        # mesma (o `iphone_17_128` medido na OLX).
        vk, _, assumed = IPAD.build_keys({"model": modelo, "storage_gb": gb})
        assert vk == esperado
        assert "capacidade" in assumed

    @pytest.mark.parametrize("modelo,gb", [("ipad_10", 64), ("ipad_10", 256), ("ipad_air_5", 256)])
    def test_capacidade_que_existe_passa_intacta(self, modelo, gb):
        vk, _, assumed = IPAD.build_keys({"model": modelo, "storage_gb": gb})
        assert vk == f"{modelo}_{gb}_wifi"
        assert "capacidade" not in assumed

    def test_acima_da_base_nunca_e_rebaixado(self):
        # So o lado de BAIXO e decidivel sem tabela nova.
        assert IPAD.build_keys({"model": "ipad_10", "storage_gb": 1024})[0] == ("ipad_10_1024_wifi")

    @pytest.mark.parametrize("fora", ["ipad_9", "iPad Air 4", "iPad mini 6", "iPad Pro 2018"])
    def test_modelo_fora_do_corte_nao_gera_chave(self, fora):
        assert IPAD.build_keys({"model": fora, "storage_gb": 64}) == (None, None, [])

    def test_sem_modelo_nao_gera_chave(self):
        assert IPAD.build_keys({"storage_gb": 256, "cellular": True}) == (None, None, [])

    @pytest.mark.parametrize(
        "modelo",
        [
            "ipad_10",
            "ipad_11",
            "ipad_12",
            "ipad_air_5",
            "ipad_air_9",
            "ipad_pro_m1",
            "ipad_pro_m7",
            "ipad_mini_7",
            "ipad_mini_9",
        ],
    )
    def test_nenhuma_chave_nasce_com_capacidade_nula(self, modelo):
        # Linha do catalogo que ficasse sem nenhum modelo conhecido produziria
        # uma chave "ipad_x_None_wifi", que agrupa comparavel de verdade sob um
        # nome inventado. Barato de checar, caro de descobrir depois.
        vk, _, _ = IPAD.build_keys({"model": modelo})
        assert vk and "None" not in vk


class TestLabel:
    @pytest.mark.parametrize(
        "chave,rotulo",
        [
            ("ipad_air_6_256_wifi", "iPad Air 6 (M2) 256GB WiFi"),
            ("ipad_air_5_64_cell", "iPad Air 5 (M1) 64GB Cellular"),
            ("ipad_pro_m4_512_cell", "iPad Pro M4 512GB Cellular"),
            ("ipad_10_64_wifi", "iPad 10 64GB WiFi"),
            ("ipad_mini_7_128_cell", "iPad mini 7 128GB Cellular"),
        ],
    )
    def test_rotulos(self, chave, rotulo):
        assert IPAD.label(chave) == rotulo

    def test_fallback_key_nao_confunde_modelo_com_capacidade(self):
        assert IPAD.label("ipad_air_6") == "iPad Air 6 (M2)"
        assert IPAD.label("ipad_10") == "iPad 10"

    def test_sem_chave(self):
        assert "iPad" in IPAD.label(None)


class TestCorroboracao:
    """Modelo exige eco no texto; capacidade sem eco cai para a base; celular
    so e verdade com a palavra do vendedor."""

    @pytest.mark.parametrize(
        "modelo,texto",
        [
            ("ipad_air_6", "vendo ipad air 6 impecable"),
            ("ipad_air_6", "ipad air m2 como nuevo"),
            ("ipad_air_6", "iPad Air 6ª generación"),
            ("ipad_pro_m4", "ipad pro m4 con teclado"),
            ("ipad_pro_m4", "tablet apple m4 precintada"),
            ("ipad_10", "ipad 10 con funda"),
            ("ipad_10", "ipad 10a generacion"),
            ("ipad_10", "ipad decima generacion"),
            ("ipad_mini_7", "ipad mini 7 impecable"),
        ],
    )
    def test_modelo_com_eco_no_texto_forte(self, modelo, texto):
        eff, ev = _corroborate({"model": modelo}, texto, "")
        assert eff.get("model") == modelo
        assert ev.get("model") == "text"

    def test_o_ano_prova_o_chip_do_pro(self):
        # Sem isto a tabela de ano do Pro seria letra morta: "iPad Pro 2021" e
        # como meio Wallapop anuncia, viraria ipad_pro_m1 na normalizacao e
        # perderia a chave por falta de eco, saindo sem comparavel e sem
        # alerta, calado, que e o pior jeito de errar neste sistema.
        vk, _, ev = _chave({"model": "ipad_pro_m1"}, "vendo ipad pro 2021 11 pulgadas")
        assert ev.get("model") == "text"
        assert vk == "ipad_pro_m1_128_wifi"

    def test_o_ano_de_outro_modelo_nao_prova(self):
        eff, ev = _corroborate({"model": "ipad_pro_m1"}, "ipad pro 2024 impecable", "")
        assert eff.get("model") is None
        assert ev.get("model") == "none"

    def test_modelo_com_eco_so_nos_campos_limita_a_confianca(self):
        eff, ev = _corroborate({"model": "ipad_pro_m4"}, "tablet apple", "pro m4")
        assert eff.get("model") == "ipad_pro_m4"
        assert ev.get("model") == "props"
        assert ev.get("confidence_cap") == 0.4

    def test_modelo_sem_eco_cai(self):
        eff, ev = _corroborate({"model": "ipad_pro_m4"}, "tablet apple 256gb", "")
        assert eff.get("model") is None
        assert ev.get("model") == "none"
        assert IPAD.build_keys(eff)[0] is None

    def test_storage_sem_eco_cai_para_a_base(self):
        vk, assumed, ev = _chave(
            {"model": "ipad_air_5", "storage_gb": 256}, "ipad air m1 impecable"
        )
        assert ev.get("storage_gb") == "none"
        assert vk == "ipad_air_5_64_wifi"
        assert assumed == ["capacidade", "conectividade"]

    def test_storage_com_eco_passa(self):
        eff, ev = _corroborate({"model": "ipad_air_5", "storage_gb": 256}, "ipad air m1 256gb", "")
        assert eff.get("storage_gb") == 256
        assert ev.get("storage_gb") is None

    def test_eco_em_tera(self):
        eff, _ = _corroborate({"model": "ipad_pro_m4", "storage_gb": 2048}, "ipad pro m4 2tb", "")
        assert eff.get("storage_gb") == 2048

    def test_tera_arredondado_pelo_llm_tambem_prova(self):
        # A IA escreve 2000 para "2TB"; o eco tem que ser procurado no degrau
        # CANONICO, senao 2000 // 1024 da 1 e a busca vira "1 tb".
        eff, _ = _corroborate({"model": "ipad_pro_m4", "storage_gb": 2000}, "ipad pro m4 2tb", "")
        assert IPAD.build_keys(eff)[0] == "ipad_pro_m4_2048_wifi"

    @pytest.mark.parametrize(
        "texto",
        [
            "ipad 10 con celular",
            "ipad 10 5g",
            "ipad 10 lte",
            "ipad 10 con ranura sim",
            "ipad 10 cellular",
            # A guarda contra a negacao longa nao pode comer o anuncio bom:
            "ipad 10 wifi + cellular 64gb",
            "ipad 10 con tarjeta sim incluida",
            "ipad 10 impecable, funciona con cualquier operadora, tiene 5g",
        ],
    )
    def test_celular_com_eco_vale(self, texto):
        eff, _ = _corroborate({"model": "ipad_10", "cellular": True}, texto, "")
        assert eff.get("cellular") is True
        assert IPAD.build_keys(eff)[0].endswith("_cell")

    @pytest.mark.parametrize(
        "texto",
        [
            "ipad 10 wifi, sin sim",
            "ipad 10 no tiene ranura sim",
            "ipad 10 sin 5g",
            # A frase longa, que e como o vendedor realmente escreve: entre a
            # negacao e a palavra "sim" cabem 29 caracteres, mais do que a
            # janela de 25 da tabela compartilhada (calibrada para defeito
            # colado na negacao, "sin true tone", "nunca cambiada").
            "ipad 10 no tiene ranura para tarjeta sim",
            "ipad 10 no viene con ranura para la tarjeta sim",
            "ipad 10 no incluye ranura para tarjeta sim, es wifi",
            "ipad 10 solo wifi, con ranura para tarjeta sim ausente",
            "ipad 10 version wifi, tampoco tiene ranura para tarjeta sim",
        ],
    )
    def test_celular_negado_no_texto_nao_confirma(self, texto):
        # O anuncio de iPad WiFi diz "sin sim", e ler aquele "sim" como eco
        # mediria o aparelho contra a mediana do celular, que e mais alta: o
        # preco normal viraria desconto e o desconto viraria alerta falso.
        eff, _ = _corroborate({"model": "ipad_10", "cellular": True}, texto, "")
        assert eff.get("cellular") is None
        assert IPAD.build_keys(eff)[0].endswith("_wifi")

    def test_celular_sem_eco_vira_wifi_com_suposicao(self):
        # Celular custa mais caro: sem a palavra do vendedor, o comparavel e o
        # WiFi (mais barato), que e o pior caso para quem compra.
        vk, assumed, _ = _chave(
            {"model": "ipad_10", "storage_gb": 64, "cellular": True},
            "ipad 10 64gb impecable",
        )
        assert vk == "ipad_10_64_wifi"
        assert assumed == ["conectividade"]


class TestForaDeEscopoPeloTitulo:
    @pytest.mark.parametrize(
        "titulo",
        [
            "iPad 9 128gb como nuevo",
            "ipad 6 generacion",
            "iPad 2018 32gb",
            "iPad 2021 wifi",
            "iPad Air 2 buen estado",
            "ipad air 4 64gb",
            "iPad mini 5 celular",
            "iPad mini 6 impecable",
        ],
    )
    def test_titulo_explicito_de_modelo_antigo_pula(self, titulo):
        assert _out_of_scope(titulo) is True

    @pytest.mark.parametrize(
        "titulo",
        [
            "iPad 10 64gb wifi",
            "iPad 11 con garantia",
            "iPad Air 5 M1 256gb",
            "iPad Air M2 precintado",
            "iPad Pro M4 11 pulgadas",
            "iPad Pro 2021 1tb",
            "iPad mini 7 celular",
            "iPad 12 nuevo",
        ],
    )
    def test_modelo_no_escopo_segue(self, titulo):
        assert _out_of_scope(titulo) is False

    def test_dois_modelos_no_titulo_segue(self):
        # "Cambio por iPad Air 4" num anuncio do Air 6 e comum, e pular
        # descartaria o anuncio bom.
        assert _out_of_scope("iPad Air 6, cambio por iPad Air 4") is False

    @pytest.mark.parametrize(
        "titulo", ["iPad seminuevo con funda", "Apple iPad con factura", "tablet apple"]
    )
    def test_titulo_sem_geracao_segue_o_caminho_normal(self, titulo):
        # Na duvida, gasta a requisicao: e mais barato que perder o negocio.
        assert _out_of_scope(titulo) is False

    def test_titulo_vazio(self):
        assert _out_of_scope("") is False
        assert _out_of_scope(None) is False


class TestSilencioDoEscopo:
    @pytest.mark.parametrize(
        "antigo",
        [
            "ipad 9",
            "iPad 9a generacion",
            "iPad Air 4",
            "iPad Air 2",
            "iPad mini 6",
            "iPad Pro 2018",
            "iPad Pro 12.9 A12X",
        ],
    )
    def test_ipad_antigo_sai_calado(self, antigo):
        assert _unknown_spec({"model": antigo}) is None

    @pytest.mark.parametrize("bruto", ["ipad", "iPad Air", "iPad Pro", "iPad mini"])
    def test_linha_sem_geracao_sai_calada_e_sem_chave(self, bruto):
        # O contrato do brief: sem chave, sem aviso e sem alerta. Falta de dado
        # nao e catalogo incompleto.
        assert _unknown_spec({"model": bruto}) is None
        assert IPAD.build_keys({"model": bruto}) == (None, None, [])

    @pytest.mark.parametrize("lixo", ["galaxy tab s9", "lenovo tab p11", "xiaomi pad 6"])
    def test_modelo_irreconhecivel_avisa(self, lixo):
        aviso = _unknown_spec({"model": lixo})
        assert aviso is not None and lixo.lower() in aviso.lower()

    def test_futuro_nao_avisa_porque_vira_chave(self):
        assert _unknown_spec({"model": "iPad Air 8"}) is None
        assert IPAD.build_keys({"model": "iPad Air 8"})[0] == "ipad_air_8_128_wifi"

    def test_sem_modelo_nao_avisa(self):
        assert _unknown_spec({}) is None
        assert _unknown_spec({"model": ""}) is None


class TestFrase:
    def test_afirma_o_catalogo_com_o_ano(self):
        frase = _frase_modelos_reais()
        for pedaco in (
            "iPad 10 (2022)",
            "iPad 11 (2025)",
            "iPad Air 6 M2 (2024)",
            "iPad Pro M4 (2024)",
            "iPad mini 7 (2024)",
        ):
            assert pedaco in frase, pedaco

    def test_nao_afirma_modelo_fora_do_corte(self):
        frase = _frase_modelos_reais()
        assert "iPad 9" not in frase
        assert "iPad Air 4" not in frase
        assert "iPad mini 6" not in frase

    def test_modelo_novo_aparece_sozinho(self):
        # O ponto da derivacao: ninguem precisa editar prosa.
        frase = _frase_modelos_reais({"ipad_air_8": (2026, 128)})
        assert "iPad Air 8 M4 (2026)" in frase


class TestPrompt:
    def test_avisa_que_geracao_futura_e_real(self):
        t = _PROMPT_RULES.lower()
        assert "nao recuse" in t
        assert "frequencia" in t

    def test_declara_o_idioma_e_o_escopo(self):
        assert "ESPANHOL" in _PROMPT_RULES
        # O corte de cada linha tem que estar escrito, senao a IA devolve
        # `model` de iPad antigo com a mesma conviccao dos que interessam.
        for termo in ("ipad_air_6", "ipad_pro_m1", "10a", "M1 (2021)", "mini a partir do 7"):
            assert termo in _PROMPT_RULES

    def test_ensina_os_campos_da_chave(self):
        t = _PROMPT_RULES.lower()
        assert "storage_gb" in t
        assert "cellular" in t

    def test_o_ano_de_cada_modelo_vai_no_prompt(self):
        assert _frase_modelos_reais() in _PROMPT_RULES


class TestRecusaContraditoria:
    def test_devolve_o_modelo_que_a_ia_negou(self):
        data = {
            "is_target": False,
            "model": "ipad_pro_m5",
            "inconsistencies": ["el ipad pro m5 no existe, modelo inventado"],
        }
        assert _denied_spec(data) == "ipad_pro_m5"

    def test_negacao_em_portugues_tambem_conta(self):
        data = {
            "is_target": False,
            "model": "ipad_air_7",
            "inconsistencies": ["iPad Air 7 nao existe, nao foi lancado"],
        }
        assert _denied_spec(data) == "ipad_air_7"

    def test_modelo_futuro_tambem_protegido(self):
        data = {
            "is_target": False,
            "model": "ipad_pro_m6",
            "inconsistencies": ["el ipad pro m6 no fue lanzado"],
        }
        assert _denied_spec(data) == "ipad_pro_m6"

    def test_recusa_legitima_passa(self):
        data = {
            "is_target": False,
            "model": "galaxy tab s9",
            "inconsistencies": ["no es un ipad, es un samsung"],
        }
        assert _denied_spec(data) is None

    def test_modelo_fora_do_corte_nao_e_protegido(self):
        data = {
            "is_target": False,
            "model": "ipad_air_4",
            "inconsistencies": ["el ipad air 4 no existe"],
        }
        assert _denied_spec(data) is None

    def test_negacao_longe_do_modelo_nao_conta(self):
        data = {
            "is_target": False,
            "model": "ipad_pro_m5",
            "inconsistencies": [
                "el numero de serie indicado no existe en la base de apple, y "
                "ademas de eso el vendedor afirma que el aparato es un ipad pro m5"
            ],
        }
        assert _denied_spec(data) is None

    def test_anuncio_aceito_nunca_e_contradicao(self):
        data = {
            "is_target": True,
            "model": "ipad_pro_m5",
            "inconsistencies": ["el ipad pro m5 no existe"],
        }
        assert _denied_spec(data) is None

    def test_perfil_expoe_a_funcao(self):
        data = {
            "is_target": False,
            "model": "ipad air m3",
            "inconsistencies": ["el ipad air m3 no existe"],
        }
        assert IPAD.denied_spec(data) == "ipad_air_7"


class TestSinais:
    """A tabela espanhola e compartilhada; o que muda por perfil e QUAIS sinais
    valem e QUANTO eles pesam."""

    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("icloud bloqueado", "icloud_bloqueado"),
            ("bloqueo de activacion", "icloud_bloqueado"),
            ("imei reportado", "imei_bloqueado"),
            ("no enciende", "no_enciende"),
            ("para piezas", "piezas"),
            ("se cayo al agua", "mojado"),
            ("pantalla rota pero funciona", "pantalla_rota"),
            ("pantalla no original", "pantalla_cambiada"),
            ("camara borrosa", "camara_o_audio"),
            ("altavoz bajo", "camara_o_audio"),
            ("bateria cambiada", "bateria_cambiada"),
            ("precintado a estrenar", "precintado_o_garantia"),
            ("con factura de compra", "precintado_o_garantia"),
        ],
    )
    def test_reconhece_a_redacao_do_anuncio(self, texto, flag):
        assert flag in _text_flags(texto)

    def test_face_id_nao_e_sinal_de_ipad(self):
        # A maioria dos iPads nao tem Face ID, e a flag sairia do nada.
        assert _text_flags("face id no funciona") == []
        assert "face_id_inoperante" not in _FLAGS

    def test_trasera_nao_e_sinal_de_ipad(self):
        # A traseira do iPad e aluminio: ela amassa, nao racha.
        assert "trasera_rota" not in _FLAGS

    def test_trinco_sem_lado_vai_para_a_pantalla(self):
        # Sem lado declarado, assume o pior: descontar demais custa um alerta a
        # menos, descontar de menos custa um alerta errado.
        assert "pantalla_rota" in _text_flags("tablet con el cristal roto")

    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("pantalla nunca cambiada, original de fabrica", "pantalla_cambiada"),
            ("sin grieta en la pantalla", "pantalla_rota"),
            ("no precintado, abierto para probar", "precintado_o_garantia"),
        ],
    )
    def test_negacao_nao_vira_defeito(self, texto, flag):
        assert flag not in _text_flags(texto)

    def test_texto_limpo_nao_gera_flag_de_defeito(self):
        flags = _text_flags("ipad air m2 256gb impecable con factura")
        assert not [f for f in flags if f != "precintado_o_garantia"]

    @pytest.mark.parametrize(
        "matador",
        [
            "icloud bloqueado",
            "no enciende",
            "para piezas",
            "mojado",
            "replica",
            "solo la caja",
            "solo cambio",
            "imei reportado",
        ],
    )
    def test_o_que_zera(self, matador):
        assert _GRAVE_RX.search(matador), matador

    @pytest.mark.parametrize(
        "recuperavel", ["pantalla rota", "pantalla cambiada", "bateria cambiada"]
    )
    def test_o_que_nao_zera(self, recuperavel):
        # Vira desconto, nao veto: na revenda o defeito recuperavel e
        # oportunidade.
        assert not _GRAVE_RX.search(recuperavel), recuperavel


class TestPesos:
    @pytest.mark.parametrize(
        "flag,peso",
        [
            ("pantalla_rota", -10),
            ("pantalla_cambiada", -8),
            ("camara_o_audio", -5),
            ("bateria_cambiada", -4),
            ("precintado_o_garantia", 3),
        ],
    )
    def test_peso_de_cada_flag(self, flag, peso):
        assert IPAD.score_penalty({"flags": [flag]}) == peso

    def test_tabela_completa(self):
        assert set(_PESOS) == {
            "pantalla_rota",
            "pantalla_cambiada",
            "camara_o_audio",
            "bateria_cambiada",
            "precintado_o_garantia",
        }

    def test_a_tela_do_ipad_doi_mais_que_a_do_iphone(self):
        # Inversao deliberada: num iPad a tela e cara, entao a quebrada pesa
        # MAIS que a trocada (no iPhone e o contrario).
        assert IPAD.score_penalty({"flags": ["pantalla_rota"]}) < IPAD.score_penalty(
            {"flags": ["pantalla_cambiada"]}
        )

    def test_flags_somam(self):
        assert IPAD.score_penalty({"flags": ["pantalla_rota", "camara_o_audio"]}) == -15

    def test_flag_grave_nao_tem_peso(self):
        # Grave zera pela condicao; somar peso descontaria duas vezes o mesmo.
        assert IPAD.score_penalty({"flags": ["icloud_bloqueado"]}) == 0
        assert IPAD.score_penalty({"flags": ["no_enciende"]}) == 0

    def test_flag_desconhecida_nao_quebra(self):
        assert IPAD.score_penalty({"flags": ["cosa_que_no_existe"]}) == 0
        assert IPAD.score_penalty({}) == 0

    def test_todo_peso_tem_sinal_correspondente(self):
        # Peso de flag que o perfil nao produz e desconto que nunca acontece.
        assert set(_PESOS) <= set(_FLAGS)


class TestTabelaCompartilhada:
    """Uma fonte so para os sinais espanhois dos perfis Apple."""

    def test_o_ipad_usa_a_tabela_compartilhada(self):
        assert _GRAVE_RX is senales_es.GRAVE_RX
        for nome in _FLAGS:
            assert nome in senales_es.SINAIS, nome
        # `is` numa regex nao prova nada (o `re` devolve o mesmo objeto para
        # dois `compile` do mesmo padrao), entao quem prova a fonte unica e a
        # PROCEDENCIA da funcao: ela so pode ter nascido da fabrica.
        assert _text_flags.__qualname__ == "construir_text_flags.<locals>.text_flags"

    def test_o_iphone_usa_a_mesma_fonte(self):
        from app.products import iphone

        assert iphone._text_flags.__module__ == "app.products.senales_es"
        assert iphone._GRAVE_RX is senales_es.GRAVE_RX
        assert "face_id_inoperante" in senales_es.SINAIS

    def test_nome_de_sinal_inexistente_quebra_no_import(self):
        # Um erro de digitacao num nome de flag produziria um sinal que nunca
        # dispara e um peso que nunca desconta, em silencio, para sempre.
        with pytest.raises(KeyError):
            senales_es.construir_text_flags(("pantalla_rota", "sinal_que_nao_existe"))

    def test_cada_perfil_escolhe_os_seus(self):
        from app.products import iphone

        assert "face_id_inoperante" in iphone._text_flags("sin face id")
        assert "face_id_inoperante" not in _text_flags("sin face id")


class TestAnoParaChipDoPro:
    def test_tabela_do_brief(self):
        assert _ANO_PARA_CHIP_PRO == {2021: "m1", 2022: "m2", 2024: "m4", 2025: "m5"}

    def test_o_chip_dito_ganha_do_ano(self):
        # "iPad Pro M4 (2022)" e erro de vendedor: o chip e o dado forte.
        assert _normalize_model("ipad pro m4 2022") == "ipad_pro_m4"
