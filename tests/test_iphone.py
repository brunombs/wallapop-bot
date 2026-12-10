"""Testes do perfil iPhone (`app/products/iphone.py`): catalogo derivado, corte >= 13.

O catalogo e uma REGRA, nao uma tabela: o corte (geracao 13 em diante) e
decisao comercial do dono, e o SE inteiro fica fora por CONSEQUENCIA (nenhum
SE tem geracao >= 13), nao por uma linha propria de exclusao.

Tres destinos para um modelo, e a diferenca entre eles e o que o painel mostra:

- geracao 12 ou anterior (e todo SE): reconhecido e CALADO de proposito;
- geracao plausivelmente acima da conhecida: vira chave, nada a avisar;
- geracao absurdamente distante: aviso de catalogo incompleto;
- qualquer outra coisa (galaxy, lixo): aviso de catalogo incompleto.

A bateria segue a do perfil equivalente da OLX, adaptada: aqui o vocabulario e
ESPANHOL (Wallapop) e o formulario da plataforma oferece valores exatos, nao
faixas, entao a corroboracao nao tem rotulo de faixa a apagar.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.products.base import get_profile
from app.products.iphone import (
    _ANO_POR_GERACAO,
    _GEN_MAX_CONHECIDA,
    _GEN_MIN,
    _PROMPT_RULES,
    _STORAGES,
    PROFILE,
    _base_storage,
    _denied_spec,
    _frase_modelos_reais,
    _normalize_model,
    _out_of_scope,
    _unknown_spec,
)

RAIZ = Path(__file__).resolve().parents[1]

IPHONE = get_profile("iphone")


class TestRegistro:
    def test_identidade_do_perfil(self):
        assert PROFILE.key == "iphone"
        assert PROFILE.display_name == "iPhone"
        # O plural e DECLARADO (colar "s" no display_name e o bug que o campo
        # existe para evitar).
        assert PROFILE.display_name_plural == "iPhones"
        assert PROFILE.noun == "iPhone"
        assert PROFILE.example_url.startswith("https://es.wallapop.com/")

    def test_piso_de_preco(self):
        # Decisao 3 da spec: iPhone mantem o piso de 100 EUR (nada da linha
        # custa menos; abaixo disso e preco simbolico, o "escribeme").
        assert PROFILE.ref_price_floor_eur == 100

    def test_spec_props_do_wallapop(self):
        assert PROFILE.spec_props == (
            "brand",
            "model",
            "storage_capacity",
            "color",
            "condition",
        )

    def test_importar_o_pacote_basta_para_registrar(self):
        # O `register` roda no import do modulo, e quem dispara e o
        # `app/products/__init__.py`. Sem a linha de import la, o perfil so
        # existiria para quem importasse `app.products.iphone` na mao.
        codigo = "import app.products as p; print(p.get_profile('iphone').key)"
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "iphone"

    def test_hooks_ligados_no_perfil(self):
        # Escrever a funcao nao basta: ela precisa estar ligada no perfil.
        assert PROFILE.corroborate is not None
        assert PROFILE.text_flags is not None
        assert PROFILE.grave_defect_rx is not None
        assert PROFILE.unknown_spec({"model": "galaxy s24"}) is not None
        assert PROFILE.out_of_scope("iphone 11") is True


class TestNormalizacao:
    @pytest.mark.parametrize(
        "entrada,esperado",
        [
            ("iphone_13", "iphone_13"),
            ("iPhone 13 Pro Max", "iphone_13_pro_max"),
            ("iphone13", "iphone_13"),
            ("13promax", "iphone_13_pro_max"),
            ("iphone13promax", "iphone_13_pro_max"),
            ("14plus", "iphone_14_plus"),
            ("iPhone 16e", "iphone_16_e"),
            ("iphone 16 e", "iphone_16_e"),
            ("iPhone 17e", "iphone_17_e"),
            ("iPhone Air", "iphone_air"),
            ("air", "iphone_air"),
        ],
    )
    def test_grafias_reais_de_anuncio(self, entrada, esperado):
        assert _normalize_model(entrada) == esperado

    @pytest.mark.parametrize("entrada", ["galaxy_s24", "xiaomi", "", None, "ipad_pro"])
    def test_o_que_nao_e_iphone(self, entrada):
        assert _normalize_model(entrada) is None


class TestEscopoDaGeracao12:
    """Só Pro e Pro Max entram (decisão do dono, spec de 30/08/2026)."""

    def test_12_pro_e_12_pro_max_viram_chave(self):
        assert _normalize_model("iPhone 12 Pro") == "iphone_12_pro"
        assert _normalize_model("iphone 12 pro max") == "iphone_12_pro_max"
        assert _normalize_model("12promax") == "iphone_12_pro_max"

    def test_12_e_12_mini_continuam_fora(self):
        assert _normalize_model("iPhone 12") is None
        assert _normalize_model("iPhone 12 mini") is None

    def test_12_e_12_mini_saem_CALADOS_e_nao_como_catalogo_incompleto(self):
        """Silêncio deliberado: sem isto, todo iPhone 12 viraria aviso no
        painel e afogaria o alerta que o ADR 0018 criou."""
        assert _unknown_spec({"model": "iPhone 12"}) is None
        assert _unknown_spec({"model": "iPhone 12 mini"}) is None

    def test_a_capacidade_base_do_12_pro_e_128(self):
        assert _base_storage("iphone_12_pro") == 128
        assert _base_storage("iphone_12_pro_max") == 128

    def test_titulo_de_12_pro_nao_e_descartado_antes_do_detalhe(self):
        """A armadilha: `_out_of_scope` lê só o título. Enquanto ele achar que
        "iPhone 12 Pro" é modelo antigo, o alvo inteiro nasce mudo — sem erro,
        sem log, sem nunca ter pedido o detalhe."""
        assert _out_of_scope("iPhone 12 Pro 128GB impecable") is False
        assert _out_of_scope("iPhone 12 Pro Max 256GB") is False
        assert _out_of_scope("iPhone 12 128GB") is True
        assert _out_of_scope("iPhone 12 mini") is True


class TestCorteNaGeracao13:
    """A fronteira do dinheiro: 13 entra, 12 fica fora, SE fica fora por
    consequencia (nenhum SE tem geracao >= 13)."""

    @pytest.mark.parametrize(
        "modelo",
        ["iphone_13", "iphone_13_mini", "iphone_13_pro", "iphone_13_pro_max"],
    )
    def test_a_geracao_13_inteira_entra(self, modelo):
        assert _normalize_model(modelo) == modelo

    @pytest.mark.parametrize(
        "antigo",
        [
            "iphone_12",
            "iphone_12_mini",
            "iphone_11",
            "iphone_x",
            "iphone_xr",
            "iphone_xs_max",
            "iphone_8_plus",
            "iphone_7",
        ],
    )
    def test_geracao_12_ou_anterior_nao_vira_modelo(self, antigo):
        assert _normalize_model(antigo) is None

    @pytest.mark.parametrize("se", ["iphone_se", "iphone_se_2", "iphone_se_3", "iPhone SE 3"])
    def test_todo_se_fica_fora_por_consequencia(self, se):
        # Na OLX o SE 3 entrava como nominal. Aqui NAO ha entrada nominal de
        # SE, entao a linha inteira cai fora do corte, sem regra propria.
        assert _normalize_model(se) is None


class TestCapacidadeBase:
    @pytest.mark.parametrize(
        "modelo,base",
        [
            ("iphone_13", 128),
            ("iphone_13_pro_max", 128),
            ("iphone_14_plus", 128),
            ("iphone_15", 128),
            ("iphone_15_pro_max", 256),
            ("iphone_16_e", 128),
            ("iphone_16_pro", 128),
            ("iphone_16_pro_max", 256),
            ("iphone_17", 256),
            ("iphone_17_e", 256),
            ("iphone_17_pro_max", 256),
            ("iphone_air", 256),
        ],
    )
    def test_base_de_cada_modelo(self, modelo, base):
        assert _base_storage(modelo) == base

    def test_fora_do_corte_nao_tem_base(self):
        assert _base_storage("iphone_12") is None


class TestGeracaoFutura:
    """iPhone novo plausivel funciona sem deploy; numero absurdo nao."""

    def test_geracao_acima_da_conhecida_herda_a_base(self):
        futura = _GEN_MAX_CONHECIDA + 1
        assert _base_storage(f"iphone_{futura}_pro_max") == 256

    def test_geracao_futura_vira_chave_completa(self):
        futura = _GEN_MAX_CONHECIDA + 1
        vk, fb, assumed = IPHONE.build_keys({"model": f"iPhone {futura} Pro Max"})
        assert vk == f"iphone_{futura}_pro_max_256"
        assert fb == f"iphone_{futura}_pro_max"
        assert assumed == ["capacidade"]

    def test_geracao_futura_com_capacidade_dita(self):
        futura = _GEN_MAX_CONHECIDA + 2
        vk, _, assumed = IPHONE.build_keys({"model": f"iphone_{futura}", "storage_gb": 512})
        assert vk == f"iphone_{futura}_512"
        assert assumed == []

    def test_geracao_absurdamente_futura_vira_desconhecido_contavel(self):
        data = {"model": "iPhone 47 Pro"}

        assert _base_storage("iphone_47_pro") is None
        assert IPHONE.build_keys(data) == (None, None, [])
        assert IPHONE.unknown_spec(data) == "modelo iPhone 47 Pro"


class TestChaves:
    def test_modelo_e_capacidade(self):
        vk, fb, assumed = IPHONE.build_keys({"model": "iphone_13", "storage_gb": 128})
        assert vk == "iphone_13_128"
        assert fb == "iphone_13"
        assert assumed == []

    def test_sem_capacidade_assume_a_base(self):
        vk, _, assumed = IPHONE.build_keys({"model": "iphone_13_pro"})
        assert vk == "iphone_13_pro_128"
        assert assumed == ["capacidade"]

    def test_arredonda_para_o_degrau_real(self):
        assert IPHONE.build_keys({"model": "iphone_13", "storage_gb": 130})[0] == ("iphone_13_128")
        assert (
            IPHONE.build_keys({"model": "iphone_17_pro_max", "storage_gb": 2000})[0]
            == "iphone_17_pro_max_2048"
        )

    def test_modelo_fora_do_corte_nao_gera_chave(self):
        assert IPHONE.build_keys({"model": "iphone_12", "storage_gb": 64})[0] is None
        assert IPHONE.build_keys({"model": "iphone_se_3"})[0] is None

    def test_degraus_de_armazenamento(self):
        # O 17 Pro Max tem 2 TB; 32 GB nao existe em nenhum modelo do escopo.
        assert 2048 in _STORAGES
        assert 32 not in _STORAGES
        assert 64 in _STORAGES  # continua como degrau de ARREDONDAMENTO


class TestPisoDeCapacidadePorModelo:
    """Capacidade abaixo da base do modelo nao e configuracao rara, e dado
    errado, e o estrago e na REGUA: a chave inexistente vira variante propria e
    passa a ser preco de referencia de si mesma (o `iphone_17_128` fantasma
    medido na OLX em 02/08/2026)."""

    @pytest.mark.parametrize(
        "modelo,gb,esperado",
        [
            ("iphone_17", 128, "iphone_17_256"),
            ("iphone_17", 64, "iphone_17_256"),
            ("iphone_17_pro", 128, "iphone_17_pro_256"),
            ("iphone_15_pro_max", 128, "iphone_15_pro_max_256"),
            ("iphone_16_pro_max", 128, "iphone_16_pro_max_256"),
            ("iphone_13", 64, "iphone_13_128"),
            ("iphone_14_plus", 64, "iphone_14_plus_128"),
            ("iphone_air", 8, "iphone_air_256"),
        ],
    )
    def test_capacidade_impossivel_sobe_para_a_base(self, modelo, gb, esperado):
        assert IPHONE.build_keys({"model": modelo, "storage_gb": gb})[0] == esperado

    def test_o_piso_e_uma_suposicao_declarada(self):
        assert "capacidade" in IPHONE.build_keys({"model": "iphone_17", "storage_gb": 128})[2]

    @pytest.mark.parametrize(
        "modelo,gb",
        [
            ("iphone_17", 256),
            ("iphone_17", 512),
            ("iphone_13", 128),
            ("iphone_16_e", 128),
            ("iphone_air", 256),
        ],
    )
    def test_capacidade_que_existe_passa_intacta(self, modelo, gb):
        chave, _, assumidos = IPHONE.build_keys({"model": modelo, "storage_gb": gb})
        assert chave == f"{modelo}_{gb}"
        assert "capacidade" not in assumidos

    def test_capacidade_acima_do_maior_degrau_vira_desconhecido_contavel(self):
        data = {"model": "iphone_13", "storage_gb": 4096}

        assert IPHONE.build_keys(data) == (None, None, [])
        assert IPHONE.unknown_spec(data) is not None


class TestLabel:
    def test_rotulos(self):
        assert IPHONE.label("iphone_13_128") == "iPhone 13 128GB"
        assert IPHONE.label("iphone_13_pro_max_256") == "iPhone 13 Pro Max 256GB"
        assert IPHONE.label("iphone_16_e_256") == "iPhone 16e 256GB"
        assert IPHONE.label("iphone_air_256") == "iPhone Air 256GB"

    def test_fallback_key_nao_confunde_modelo_com_capacidade(self):
        assert IPHONE.label("iphone_13") == "iPhone 13"

    def test_sem_chave(self):
        assert "iPhone" in IPHONE.label(None)


class TestCorroboracao:
    """Modelo exige eco; capacidade sem eco cai para a base do modelo. O campo
    `storage_capacity` do Wallapop e valor exato, nao faixa como na OLX, mas
    continua auto-preenchivel e mentiroso, entao o eco continua obrigatorio."""

    def test_modelo_com_eco_no_texto_forte(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13_pro"}, "vendo iphone 13 pro impecable", ""
        )
        assert eff.get("model") == "iphone_13_pro"
        assert ev.get("model") == "text"

    def test_modelo_com_eco_so_nos_campos_limita_a_confianca(self):
        eff, ev = IPHONE.corroborate({"model": "iphone_13_pro"}, "movil apple", "13 pro")
        assert eff.get("model") == "iphone_13_pro"
        assert ev.get("model") == "props"
        assert ev.get("confidence_cap") == 0.4

    def test_modelo_sem_eco_cai(self):
        eff, ev = IPHONE.corroborate({"model": "iphone_13_pro"}, "movil apple impecable", "")
        assert eff.get("model") is None
        assert ev.get("model") == "none"

    def test_storage_sem_eco_cai_para_a_base(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13", "storage_gb": 512}, "iphone 13 impecable", ""
        )
        assert eff.get("storage_gb") is None
        assert ev.get("storage_gb") == "none"
        vk, _, assumed = IPHONE.build_keys(eff)
        assert vk == "iphone_13_128"
        assert assumed == ["capacidade"]

    def test_storage_com_eco_passa(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13", "storage_gb": 128}, "iphone 13 128gb precintado", ""
        )
        assert eff.get("storage_gb") == 128
        assert ev.get("storage_gb") is None

    def test_storage_contraditorio_entre_texto_e_campo_mantem_o_modelo(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13", "storage_gb": 128},
            "iphone 13 128gb precintado",
            "256gb",
        )

        assert ev.get("storage_gb") == "conflict"
        # A capacidade e duvida, o modelo nao (A5, 09/12/2026).
        assert IPHONE.build_keys(eff) == (None, "iphone_13", [])
        assert IPHONE.unknown_spec(eff) is not None

    def test_cambio_por_outra_capacidade_mantem_o_modelo(self):
        eff, _ = IPHONE.corroborate(
            {"model": "iphone_16_pro", "storage_gb": 256},
            "iphone 16 pro 256gb cambio por 128gb + dinero",
            "",
        )
        assert IPHONE.build_keys(eff)[1] == "iphone_16_pro"

    def test_dois_tera_no_texto_prova_a_capacidade(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_17_pro_max", "storage_gb": 2048},
            "iphone 17 pro max 2 tb precintado",
            "",
        )
        assert eff.get("storage_gb") == 2048
        assert ev.get("storage_gb") is None

    def test_tera_arredondado_pelo_llm_tambem_prova(self):
        # A IA escreve 2000 para "2TB"; o eco tem que ser procurado no degrau
        # CANONICO, senao 2000 // 1024 da 1 e a busca vira "1 tb", que nao
        # existe no anuncio.
        eff, _ = IPHONE.corroborate(
            {"model": "iphone_17_pro_max", "storage_gb": 2000},
            "iphone 17 pro max 2tb",
            "",
        )
        assert IPHONE.build_keys(eff)[0] == "iphone_17_pro_max_2048"

    def test_um_tera_continua_provando(self):
        eff, _ = IPHONE.corroborate(
            {"model": "iphone_15_pro_max", "storage_gb": 1024},
            "iphone 15 pro max 1tb",
            "",
        )
        assert eff.get("storage_gb") == 1024

    def test_capacidade_arredondada_pelo_llm_prova_pelo_eco_em_gb(self):
        # O vendedor escreve o degrau real ("512 gb") e a IA devolve 500.
        eff, _ = IPHONE.corroborate(
            {"model": "iphone_15_pro_max", "storage_gb": 500},
            "iphone 15 pro max 512 gb",
            "",
        )
        assert IPHONE.build_keys(eff)[0] == "iphone_15_pro_max_512"


class TestEcoDeModeloSemSufixoExigeIphoneColado:
    """Fix pos-decisao do dono (T1.7): modelo sem sufixo (iphone_13, iphone_14,
    ...) degenerava para regex de numero solto (`\\b13\\b`), e qualquer numero
    avulso do anuncio (garantia, fotos, meses) corroborava o modelo. Provado
    pelos tres probes da revisao; a correcao exige "iphone" colado ao numero e
    nega o eco quando o numero e seguido de um sufixo conhecido (evidencia de
    OUTRO modelo, nao do base)."""

    def test_numero_solto_em_outro_contexto_nao_corrobora(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13"},
            "iphone 15 pro con 13 meses de garantia",
            "",
        )
        assert eff.get("model") is None
        assert ev.get("model") == "none"

    def test_numero_solto_apos_outro_modelo_nao_corrobora(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_14"},
            "iphone 16 pro, 14 fotos reales",
            "",
        )
        assert eff.get("model") is None
        assert ev.get("model") == "none"

    def test_numero_seguido_de_sufixo_nao_corrobora_o_base(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13"},
            "iphone 13 pro max impecable",
            "",
        )
        assert eff.get("model") is None
        assert ev.get("model") == "none"

    def test_iphone_colado_ao_numero_com_espaco_corrobora(self):
        eff, ev = IPHONE.corroborate({"model": "iphone_13"}, "iphone 13 con caja", "")
        assert eff.get("model") == "iphone_13"
        assert ev.get("model") == "text"

    def test_iphone_colado_ao_numero_sem_espaco_corrobora(self):
        eff, ev = IPHONE.corroborate({"model": "iphone_13"}, "iphone13 128gb", "")
        assert eff.get("model") == "iphone_13"
        assert ev.get("model") == "text"

    def test_modelo_com_sufixo_continua_ecoando_normal(self):
        eff, ev = IPHONE.corroborate(
            {"model": "iphone_13_pro"}, "vendo iphone 13 pro impecable", ""
        )
        assert eff.get("model") == "iphone_13_pro"
        assert ev.get("model") == "text"

    def test_modelo_com_sufixo_sem_eco_continua_caindo(self):
        eff, ev = IPHONE.corroborate({"model": "iphone_13_pro"}, "movil apple impecable", "")
        assert eff.get("model") is None
        assert ev.get("model") == "none"


class TestForaDeEscopoPeloTitulo:
    @pytest.mark.parametrize(
        "titulo",
        [
            "iPhone 11 128GB seminuevo",
            "iphone 12 64gb",
            "iPhone XR 64gb",
            "IPHONE X 256",
            "iPhone 8 Plus impecable",
            "iPhone SE 2020",
            "iphone se",
            "iphone 6s funcionando",
        ],
    )
    def test_titulo_explicito_de_modelo_antigo_pula(self, titulo):
        assert _out_of_scope(titulo) is True

    @pytest.mark.parametrize(
        "titulo",
        [
            "iPhone 13 128GB",
            "iPhone 13 Pro Max 256",
            "iPhone 17e nuevo",
            "iPhone Air precintado",
            "iPhone 18 Pro",
        ],
    )
    def test_modelo_no_escopo_segue(self, titulo):
        assert _out_of_scope(titulo) is False

    def test_seminuevo_nao_casa_o_ramo_do_se(self):
        # O `\b` depois do "se" continua vital: "seminuevo" e das palavras mais
        # comuns do Wallapop, e sem a fronteira o anuncio morreria em silencio.
        assert _out_of_scope("iPhone seminuevo con caja") is False

    @pytest.mark.parametrize(
        "titulo",
        ["iPhone seminuevo barato", "Apple iPhone con factura", "iPhone impecable"],
    )
    def test_titulo_sem_modelo_segue_o_caminho_normal(self, titulo):
        # Na duvida, gasta: e mais barato que perder o negocio.
        assert _out_of_scope(titulo) is False

    def test_dois_modelos_no_titulo_segue(self):
        # "Cambio por iPhone 11" num anuncio de 13 e comum, e pular descartaria
        # o anuncio do 13.
        assert _out_of_scope("iPhone 13, cambio por iphone 11") is False

    def test_numero_solto_nao_confunde(self):
        assert _out_of_scope("iPhone 13 con 11 meses de uso") is False

    def test_titulo_vazio(self):
        assert _out_of_scope("") is False
        assert _out_of_scope(None) is False


class TestSilencioDoEscopo:
    """Modelo antigo (ate a 12, e todo SE) e reconhecido e calado; so o que o
    catalogo NAO reconhece dispara o aviso de catalogo incompleto."""

    @pytest.mark.parametrize(
        "antigo",
        [
            "iphone_12",
            "iphone 12 pro max",
            "iPhone XR",
            "iphone 8 plus",
            "iPhone SE",
            "iphone se 2",
            "iPhone SE 3",
            "iphone_11_pro",
        ],
    )
    def test_modelo_antigo_sai_calado(self, antigo):
        assert IPHONE.unknown_spec({"model": antigo}) is None

    @pytest.mark.parametrize("lixo", ["galaxy s24", "iphone_quantum", "pixel 9"])
    def test_modelo_irreconhecivel_avisa(self, lixo):
        aviso = IPHONE.unknown_spec({"model": lixo})
        assert aviso is not None and lixo.lower() in aviso.lower()

    def test_geracao_futura_nao_avisa_porque_vira_chave(self):
        assert IPHONE.unknown_spec({"model": "iPhone 19 Pro"}) is None
        assert IPHONE.build_keys({"model": "iPhone 19 Pro"})[0] == "iphone_19_pro_256"

    def test_sem_modelo_nao_avisa(self):
        assert IPHONE.unknown_spec({}) is None
        assert IPHONE.unknown_spec({"model": ""}) is None


class TestFrase:
    def test_afirma_a_linha_que_a_ia_nao_conhece(self):
        frase = _frase_modelos_reais()
        for modelo in ("iPhone 17", "iPhone 17 Pro Max", "iPhone 17e", "iPhone Air", "iPhone 16e"):
            assert modelo in frase, modelo

    def test_traz_o_ano_de_lancamento(self):
        frase = _frase_modelos_reais()
        assert "2025" in frase and "2026" in frase

    def test_nao_afirma_modelo_fora_do_corte(self):
        frase = _frase_modelos_reais()
        assert "iPhone 12" not in frase
        assert "iPhone SE" not in frase
        assert "iPhone 11" not in frase

    def test_modelo_novo_aparece_sozinho(self):
        # O ponto da derivacao: ninguem precisa editar prosa.
        frase = _frase_modelos_reais({18: 2026}, {})
        assert "iPhone 18 Pro Max (2026)" in frase

    def test_toda_geracao_conhecida_tem_ano(self):
        assert set(range(_GEN_MIN, _GEN_MAX_CONHECIDA + 1)) == set(_ANO_POR_GERACAO)


class TestPrompt:
    def test_avisa_que_geracao_futura_e_real(self):
        t = _PROMPT_RULES.lower()
        assert "todo ano" in t
        assert "nao recuse" in t

    def test_declara_o_escopo_e_o_idioma(self):
        assert str(_GEN_MIN) in _PROMPT_RULES
        assert "ESPANHOL" in _PROMPT_RULES

    def test_ensina_os_sinais_de_desvalorizacao(self):
        t = _PROMPT_RULES.lower()
        for termo in ("face id", "icloud", "pieza desconocida", "true tone", "imei", "bateria"):
            assert termo in t, termo


class TestRecusaContraditoria:
    def test_devolve_o_modelo_que_a_ia_negou_em_espanhol(self):
        # O contrato do brief: negacao a 20 caracteres do modelo devolve a chave.
        data = {
            "is_target": False,
            "model": "iphone_17",
            "inconsistencies": ["el iphone 17 no existe, modelo inventado"],
        }
        assert _denied_spec(data) == "iphone_17"

    def test_negacao_em_portugues_tambem_conta(self):
        # O prompt e escrito em pt-BR, entao a IA pode responder na mesma lingua.
        data = {
            "is_target": False,
            "model": "iphone_17_pro",
            "inconsistencies": ["iPhone 17 Pro nao existe, nao foi lancado"],
        }
        assert _denied_spec(data) == "iphone_17_pro"

    def test_geracao_futura_tambem_protegida(self):
        futura = _GEN_MAX_CONHECIDA + 1
        data = {
            "is_target": False,
            "model": f"iphone_{futura}",
            "inconsistencies": [f"el iphone {futura} no fue lanzado"],
        }
        assert _denied_spec(data) == f"iphone_{futura}"

    def test_recusa_legitima_passa(self):
        # "Galaxy S24 no es un iPhone" esta certo, e proteger isso
        # transformaria a trava em defensora de clone.
        data = {
            "is_target": False,
            "model": "galaxy_s24",
            "inconsistencies": ["no es un iphone, es un samsung"],
        }
        assert _denied_spec(data) is None

    def test_modelo_fora_do_corte_nao_e_protegido(self):
        # Recusar um iPhone 12 nao e contradicao: ele esta fora por decisao, e
        # devolver a fila so queimaria tentativa.
        data = {
            "is_target": False,
            "model": "iphone_12",
            "inconsistencies": ["el iphone 12 no existe"],
        }
        assert _denied_spec(data) is None

    def test_negacao_longe_do_modelo_nao_conta(self):
        data = {
            "is_target": False,
            "model": "iphone_17",
            "inconsistencies": [
                "el numero de serie indicado no existe en la base de apple, y "
                "ademas de eso el vendedor afirma que el aparato es un iphone 17"
            ],
        }
        assert _denied_spec(data) is None

    def test_anuncio_aceito_nunca_e_contradicao(self):
        data = {
            "is_target": True,
            "model": "iphone_17",
            "inconsistencies": ["el iphone 17 no existe"],
        }
        assert _denied_spec(data) is None

    def test_perfil_expoe_a_funcao(self):
        data = {
            "is_target": False,
            "model": "iphone_17e",
            "inconsistencies": ["el iphone 17e no existe"],
        }
        assert IPHONE.denied_spec(data) == "iphone_17_e"


class TestModeloOmitidoPelaIA:
    """Producao, 12/2026: a IA devolvia so `storage_gb` e o anuncio "iPhone 15
    Pro Max 256GB" caia como fora da variante (508 iPhones em 7 dias)."""

    @pytest.mark.parametrize(
        "texto,esperado",
        [
            ("iphone 15 pro max 256gb", "iphone_15_pro_max"),
            ("iphone 15 pro max negro", "iphone_15_pro_max"),
            ("iphone16promax blanco", "iphone_16_pro_max"),
            ("256gb iphone 15 pro 100%", "iphone_15_pro"),
            ("iphone 17 pro azul marino", "iphone_17_pro"),
            ("iphone 13 mini rosa", "iphone_13_mini"),
        ],
    )
    def test_titulo_preenche_o_modelo(self, texto, esperado):
        eff, ev = IPHONE.corroborate({"storage_gb": 256}, texto, "")
        assert eff.get("model") == esperado
        assert ev.get("model_inferido") is True

    @pytest.mark.parametrize(
        "texto",
        [
            "iphone 13 pro max y iphone 15 (piezas)",
            "iphone 16 pro max. cambio por iphone 15 pro",
            "movil apple impecable",
        ],
    )
    def test_dois_modelos_ou_nenhum_nao_decide(self, texto):
        eff, _ev = IPHONE.corroborate({"storage_gb": 256}, texto, "")
        assert not eff.get("model")

    def test_modelo_da_ia_continua_valendo(self):
        eff, ev = IPHONE.corroborate({"model": "iphone_15_pro"}, "iphone 15 pro max 256gb", "")
        assert "model_inferido" not in ev
