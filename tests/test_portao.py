"""O portao de alerta: "este anuncio interessa a ESTA busca?"

Fonte unica da regra. Se estes testes e os de `test_confirm.py` discordarem, o
bot mente no Telegram — e o risco n1 registrado na spec.
"""

from app.ai.portao import (
    MOTIVO_ABAIXO_DO_TETO,
    MOTIVO_ACIMA_DA_BANDA,
    MOTIVO_BANDA_NAO,
    MOTIVO_BANDA_OK,
    MOTIVO_BANDA_SEM_NOTA,
    MOTIVO_FORA_DA_VARIANTE,
    MOTIVO_SEM_PRECO,
    MOTIVO_SEM_TETO_ABAIXO,
    MOTIVO_SUCATA,
    casa_variante,
    explica_alvo,
    no_alvo,
    padroes_de_variante,
)
from app.models import Analysis, Listing, Search


class TestCasaVariante:
    def test_lista_vazia_passa_tudo(self):
        """Vazio = comportamento de hoje. É o que mantém a busca sensor e
        qualquer busca de exploração funcionando sem configuração."""
        assert casa_variante("", "qualquer_coisa", None) is True
        assert casa_variante(None, None, None) is True

    def test_curinga_de_sufixo_casa_a_familia_inteira(self):
        assert casa_variante("iphone_12_pro*", "iphone_12_pro_128", None) is True
        assert casa_variante("iphone_12_pro*", "iphone_12_pro_max_256", None) is True
        assert casa_variante("iphone_12_pro*", "iphone_13_mini_128", None) is False

    def test_virgula_e_quebra_de_linha_sao_o_mesmo_separador(self):
        lista = "iphone_12_pro*\niphone_12_pro_max*"
        assert casa_variante(lista, "iphone_12_pro_max_128", None) is True

    def test_negativo_vence_o_positivo(self):
        """O pedido do dono sobre o PS5: só serve o que tiver leitor; quem NÃO
        declara passa, e só quem DECLAROU ser Digital cai fora."""
        lista = "playstation_5_slim*, !*digital*, !*sin_lector*"
        assert casa_variante(lista, "playstation_5_slim", None) is True
        assert casa_variante(lista, "playstation_5_slim_digital", None) is False
        assert casa_variante(lista, "playstation_5_slim_sin_lector", None) is False

    def test_cai_para_a_chave_grossa_quando_a_fina_e_nula(self):
        """Exigir só a fina calaria para sempre Ray-Ban, Watch e PS5, cuja
        configuração quase nunca é declarada — mesma razão pela qual
        `score_analysis` só desiste quando AS DUAS são nulas."""
        assert casa_variante("rayban_meta_2*", None, "rayban_meta_2") is True

    def test_sem_nenhuma_das_duas_chaves_com_lista_preenchida_cala(self):
        """A lista é a pergunta "é o produto que eu quero?", e um anúncio que o
        catálogo não identificou não sabe responder."""
        assert casa_variante("iphone_12_pro*", None, None) is False

    def test_lista_so_de_exclusoes_aceita_todo_o_resto(self):
        assert casa_variante("!*digital*", "playstation_5_slim", None) is True
        assert casa_variante("!*digital*", "playstation_5_digital", None) is False

    def test_padroes_de_variante_separa_positivos_de_negativos(self):
        pos, neg = padroes_de_variante("A*, !*b*,  , \n c")
        assert pos == ["a*", "c"]
        assert neg == ["*b*"]

    def test_filtro_do_arranque_casa_com_as_chaves_reais_do_ps5_generico(self):
        """A configuração operacional precisa falar o mesmo idioma das
        chaves que o perfil genérico realmente persiste."""
        from app.products.generico import PROFILE
        from scripts.arranque_alvos import ALVOS

        filtro = next(alvo[6] for alvo in ALVOS if alvo[0] == "PS5 Slim")
        com_leitor = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5 Slim",
                "variante": "1TB con lector",
            }
        )
        sem_leitor = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5 Slim",
                "variante": "1TB sin lector",
            }
        )
        digital = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5 Slim Digital",
                "variante": "1TB",
            }
        )
        ps5_original = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5",
                "variante": "1TB con lector",
            }
        )

        assert casa_variante(filtro, com_leitor[0], com_leitor[1]) is True
        assert casa_variante(filtro, sem_leitor[0], sem_leitor[1]) is False
        assert casa_variante(filtro, digital[0], digital[1]) is False
        assert casa_variante(filtro, ps5_original[0], ps5_original[1]) is False


def _cenario(
    preco, score, teto=None, margem=25, variantes="", min_score=70, variant_key="iphone_12_pro_128"
):
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=min_score,
        teto_eur=teto,
        margem_pct=margem,
        variantes_permitidas=variantes,
    )
    listing = Listing(id="x1", title="t", price=preco)
    analysis = Analysis(listing_id="x1", trigger="new", score=score, variant_key=variant_key)
    return search, listing, analysis


class TestOsSeisPassos:
    def test_sem_teto_se_comporta_exatamente_como_hoje(self):
        """NULL preserva o comportamento atual: só o score decide."""
        assert no_alvo(*_cenario(200, 85)) is True
        assert no_alvo(*_cenario(200, 69)) is False
        assert explica_alvo(*_cenario(200, 69))[1] == MOTIVO_SEM_TETO_ABAIXO

    def test_abaixo_do_teto_fala_mesmo_sem_mediana(self):
        """O passo que faz o alvo novo funcionar no dia 1. score=None é
        "não sei o preço de mercado", e o teto responde por ele."""
        ok, motivo = explica_alvo(*_cenario(100, None, teto=120))
        assert ok is True
        assert motivo == MOTIVO_ABAIXO_DO_TETO

    def test_no_teto_exato_ainda_fala(self):
        assert no_alvo(*_cenario(120, None, teto=120)) is True

    def test_na_banda_de_negociacao_o_score_confirma(self):
        """PS5 a 400 EUR com teto 350 e margem 25%: a banda vai até 437,50."""
        assert no_alvo(*_cenario(400, 85, teto=350)) is True
        assert no_alvo(*_cenario(400, 60, teto=350)) is False
        assert explica_alvo(*_cenario(400, 60, teto=350))[1] == MOTIVO_BANDA_NAO

    def test_na_banda_sem_mediana_avisa_sem_nota(self):
        """Regra do dono (07/12/2026): Watch Ultra 1 a 230 EUR, teto 200, sem
        mediana. Calava; "dava para pedir os 200". Chega com "sem nota"."""
        assert explica_alvo(*_cenario(400, None, teto=350)) == (True, MOTIVO_BANDA_SEM_NOTA)

    def test_no_limite_exato_da_banda_ainda_e_banda(self):
        assert no_alvo(*_cenario(437.50, 85, teto=350)) is True
        assert no_alvo(*_cenario(437.51, 85, teto=350)) is False

    def test_acima_da_banda_cala_por_melhor_que_seja_a_nota(self):
        ok, motivo = explica_alvo(*_cenario(600, 99, teto=350))
        assert ok is False
        assert motivo == MOTIVO_ACIMA_DA_BANDA

    def test_sucata_cala_ate_de_graca(self):
        """score 0 é veredito sobre o APARELHO, não sobre o preço: nenhum
        número de anúncios semelhantes transforma um aparelho para peças em
        oportunidade."""
        ok, motivo = explica_alvo(*_cenario(10, 0, teto=120))
        assert ok is False
        assert motivo == MOTIVO_SUCATA

    def test_variante_fora_da_lista_cala_antes_de_tudo(self):
        cenario = _cenario(
            50, 99, teto=120, variantes="iphone_12_pro*", variant_key="iphone_17_pro_max_256"
        )
        ok, motivo = explica_alvo(*cenario)
        assert ok is False
        assert motivo == MOTIVO_FORA_DA_VARIANTE

    def test_preco_zero_nao_e_pechincha(self):
        ok, motivo = explica_alvo(*_cenario(0, None, teto=120))
        assert ok is False
        assert motivo == MOTIVO_SEM_PRECO

    def test_no_alvo_e_explica_alvo_nunca_discordam(self):
        """A garantia estrutural de que o motivo mostrado no portão de
        confiança é o motivo real da decisão."""
        for preco in (0, 50, 120, 300, 400, 437.50, 900):
            for score in (None, 0, 60, 85):
                for teto in (None, 120, 350):
                    c = _cenario(preco, score, teto=teto)
                    assert no_alvo(*c) is explica_alvo(*c)[0]


# --- a banda de negociacao nao pode punir quem esta barato -------------------


def _cenario_banda(preco, score, desconto, teto=150.0, margem=25, min_score=70):
    """Como `_cenario`, mas com `discount_pct`, que e o que a banda passou a ler."""
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=min_score,
        teto_eur=teto,
        margem_pct=margem,
        variantes_permitidas="",
    )
    listing = Listing(id="x1", title="t", price=preco)
    analysis = Analysis(
        listing_id="x1",
        trigger="new",
        score=score,
        discount_pct=desconto,
        variant_key="watch_series_10",
    )
    return search, listing, analysis


class TestBandaNaoInverte:
    """O defeito: na banda, `score >= min_score` rejeitava o anuncio MAIS BARATO.

    A nota vem de uma curva em sino que DESCE depois de ~28% de desconto (o
    braco que existe para desconfiar de golpe). Entre o teto e o teto+margem,
    portanto, quanto melhor o negocio, mais provavel era o bot ficar calado — o
    contrario do que a propria regra dizia querer. Medido no alvo do Apple
    Watch Series 10 (teto 150, margem 25%, mediana ~300): 187 EUR (38% off) dava
    nota 53, e 155 EUR (48% off) dava 27.
    """

    def test_barato_demais_para_a_curva_ainda_alerta(self):
        """48% abaixo da mediana, nota 27: antes calava, agora fala."""
        ok, motivo = explica_alvo(*_cenario_banda(155.0, 27, 0.48))
        assert (ok, motivo) == (True, MOTIVO_BANDA_OK)

    def test_quem_ja_passava_pela_nota_continua_passando(self):
        """A condicao virou OU, nunca E: nada que falava hoje fica calado."""
        ok, motivo = explica_alvo(*_cenario_banda(180.0, 82, -0.05))
        assert (ok, motivo) == (True, MOTIVO_BANDA_OK)

    def test_acima_da_mediana_e_sem_nota_continua_calado(self):
        """A banda nao virou passe livre."""
        ok, motivo = explica_alvo(*_cenario_banda(180.0, 40, -0.05))
        assert (ok, motivo) == (False, MOTIVO_BANDA_NAO)

    def test_sem_mediana_a_banda_ainda_depende_so_da_nota(self):
        """`discount_pct` None nao pode virar "esta barato" por omissao."""
        ok, motivo = explica_alvo(*_cenario_banda(180.0, 40, None))
        assert (ok, motivo) == (False, MOTIVO_BANDA_NAO)

    def test_acima_da_banda_segue_calado_por_mais_barato_que_seja(self):
        """O teto+margem continua sendo teto: 200 EUR nao entra numa banda de 187,50."""
        ok, motivo = explica_alvo(*_cenario_banda(200.0, 27, 0.60))
        assert (ok, motivo) == (False, MOTIVO_ACIMA_DA_BANDA)
