"""O motor de chaves dos perfis SEM catálogo fechado.

Portado da OLX, onde nasceu dentro do perfil genérico e depois virou motor
próprio: a lógica deixou de ler globais de módulo e passou a RECEBER a
configuração (prefixo, vocabulário, o que acompanha a venda). Com isso o mesmo
motor serve qualquer perfil sem catálogo, os deste repositório e os que o
painel venha a criar, sem duplicar uma linha do que custou caro para ficar de
pé.

Quem continua dono do VOCABULÁRIO (sinônimos, ruído, regras) e dos textos é
cada perfil, porque o vocabulário de um iPad não é o de uma bicicleta. Os
perfis do Wallapop chegam nas tarefas seguintes, em espanhol; o que mora aqui é
o MECANISMO, que é o mesmo em qualquer idioma e em qualquer plataforma.

O risco único destes perfis é a FRAGMENTAÇÃO: duas grafias do mesmo produto
viram duas chaves, cada uma junta 3 anúncios, nenhuma chega aos 5 mínimos, e as
duas ficam mudas para sempre, sem erro e sem log. Tudo que parece excesso de
zelo aqui existe contra isso.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.products.canon import (
    Vocabulario,
    bruto,
    cortar_cauda,
    cortar_com_prioridade,
    tem_eco,
)

# --- Famílias em que a MARCA não é a identidade do produto -------------------
#
# O desenho destes perfis assume que marca+modelo identificam a coisa, e isso
# quebra em toda família onde quem MONTA não é quem DEFINE. A placa de vídeo é
# o caso puro: a mesma RX 580 é vendida por ASRock, Gigabyte, Sapphire, XFX e
# outros, com preços que não se distinguem, e a marca na chave grossa
# transformava um produto em cinco. Cada um juntava três anúncios, nenhum
# chegava aos cinco mínimos, e os cinco ficavam mudos.
#
# O que separa preço numa GPU é a MEMÓRIA (RX 580 de 4GB contra a de 8GB), e
# essa já é a `variante`.
#
# A correção NÃO pode morar no ruído do vocabulário, que é global: apagar
# "asus" em todo lugar destruiria a chave de um monitor ou de um notebook Asus,
# onde Asus é a marca de verdade. Por isso ela é condicional ao modelo ser
# reconhecidamente uma GPU, e o fabricante do chip sai do PRÓPRIO modelo, não
# do que a IA chamou de marca.
#
# Fica no motor, e não na configuração de cada perfil, porque é conhecimento
# sobre o MUNDO (quem fabrica placa de vídeo), não sobre um produto que o dono
# escolheu monitorar: um perfil novo de componentes de PC herda isso de graça.
_GPU_CHIP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![a-z0-9])(?:rx|radeon)_?\d{3,4}(?![a-z0-9])"), "amd"),
    (re.compile(r"(?<![a-z0-9])(?:rtx|gtx|geforce)_?\d{3,4}(?![a-z0-9])"), "nvidia"),
    (re.compile(r"(?<![a-z0-9])arc_?a\d{3,4}(?![a-z0-9])"), "intel"),
)

# Token de memória já normalizado pelas regras do vocabulário ("8 gb" e "8gb"
# chegam como "8gb", e "1tb" já virou "1024gb").
_MEMORIA_RX = re.compile(r"\d{1,5}gb")

# Preposições que só significam alguma coisa junto do que vem depois delas. Não
# são ruído (são a diferença entre "1tb sin lector" e "1tb con lector", que é o
# PS5 Digital contra o PS5 normal, dois preços distintos), mas sozinhas não
# dizem nada.
_PREPOSICOES = ("con", "sin")


@dataclass(frozen=True)
class Motor:
    """A configuração que distingue um perfil sem catálogo de outro.

    Só isto varia. `build_keys`, `corroborate` e a limpeza da variante são as
    mesmas para todos, porque são regras sobre COMO montar chave, não sobre
    qual produto.
    """

    # Prefixo da chave ("gen_"). Existe para uma chave nunca colidir com a de
    # outro perfil, e é o que `_label` remove para exibir.
    prefixo: str
    vocabulario: Vocabulario
    # O que ACOMPANHA a venda, barrado só na variante. Ver `_limpar_variante`.
    acompanha: frozenset[str]
    # Limites das colunas em `app/models.py`. Postgres ERRA em vez de truncar, e
    # o erro sobe do commit da extração, derrubando o LOTE inteiro (15 a 20
    # anúncios) por causa de um nome comprido. Truncar aqui é barato.
    max_fina: int = 80
    max_grossa: int = 60

    # --- canonização --------------------------------------------------------

    def bruto(self, texto: object) -> str:
        return bruto(texto)

    def canon(self, texto: object, ordenar: bool = False) -> str:
        return self.vocabulario.canon(texto, ordenar)

    def _cortar_grossa(self, marca_tokens: list[str], modelo_tokens: list[str]) -> str:
        return cortar_com_prioridade(
            self.prefixo.rstrip("_"), marca_tokens, modelo_tokens, self.max_grossa
        )

    # --- limpeza da variante ------------------------------------------------

    def _chip_de_gpu(self, modelo: str) -> str | None:
        """Modelo já canonizado -> fabricante do chip, ou None se não for GPU."""
        for padrao, chip in _GPU_CHIP:
            if padrao.search(modelo):
                return chip
        return None

    def _resto_do_modelo(self, token: str, tokens_da_grossa: set[str]) -> bool:
        """O token é um pedaço NUMÉRICO do nome do modelo que sobrou na variante?

        Caso real: um anúncio de MX Master 3S trouxe a variante "mx master 3
        grafite" (a grafia do modelo ANTERIOR). O descarte por igualdade tira
        "mx" e "master", mas o "3" sobra e fabrica `..._3s_3_grafite`, uma chave
        que não descreve produto nenhum.

        A regra é estreita de propósito: só dígitos puros, e só quando o token é
        PREFIXO de algo que a chave grossa já tem ("3" contra "3s"). Capacidade
        e medida não são atingidas, porque carregam unidade ("256gb", "45mm").
        """
        if not token.isdigit():
            return False
        return any(t != token and t.startswith(token) for t in tokens_da_grossa)

    def _limpar_variante(self, variante: str, tokens_da_grossa: set[str]) -> str:
        """A variante, sem o que não é configuração, e então ordenada.

        Ordenar por último (e não na canonização) é o que permite a regra de
        "con"/"sin": num anúncio real de mouse, "gris con caja y factura"
        perdia caja/factura e sobrava `con_gris`, uma chave diferente do `gris`
        do vizinho (o mesmo produto em duas medianas).

        A preposição só sobrevive se o token que ela introduz sobreviveu.
        """
        tokens = variante.split("_")
        mantidos = [
            t not in tokens_da_grossa
            and t not in self.acompanha
            and not self._resto_do_modelo(t, tokens_da_grossa)
            for t in tokens
        ]
        for i, token in enumerate(tokens):
            if token in _PREPOSICOES and not any(mantidos[i + 1 : i + 2]):
                mantidos[i] = False
        # `sorted(set(...))` reproduz o que `ordenar=True` faria: "256gb wifi" e
        # "wifi 256gb" continuam produzindo a mesma chave.
        return "_".join(sorted({t for t, ok in zip(tokens, mantidos, strict=True) if ok}))

    # --- chaves -------------------------------------------------------------

    def build_keys(self, data: dict) -> tuple[str | None, str | None, list[str]]:
        """Payload extraído -> (chave fina, chave grossa, specs assumidas).

        Sem modelo não há chave nenhuma: marca sozinha ("Apple") descreveria
        desde um cabo até um MacBook, e uma mediana dessas é pior que mediana
        nenhuma.
        """
        marca = self.canon(data.get("marca"))
        modelo = self.canon(data.get("modelo"))
        if not modelo:
            return None, None, []

        # A marca entra na chave só pelo seu PRIMEIRO token. O prompt já pede "o
        # fabricante, uma palavra quando possível", e limitar aqui é o que torna
        # a chave estável mesmo quando a IA devolve a razão social inteira
        # ("Samsung Eletronica da Amazonia Limitada Loja Oficial") ou o nome da
        # loja: o primeiro token bate com "Samsung" sozinho e as duas grafias
        # caem na mesma chave grossa.
        #
        # Risco residual conhecido, que este corte NÃO resolve: produto de marca
        # dupla (Ray-Ban Meta) pode ter a marca extraída ora como "Meta" ora
        # como "Ray-Ban", e aí o primeiro token diverge e as duas grafias
        # fragmentam. Mesmo assim, manter a marca na chave é escolha
        # deliberada: tirá-la abriria COLISÃO entre modelos de nome genérico
        # ("smart tv 55") de fabricantes diferentes, e colisão (mediana errada,
        # alerta falso) custa mais caro que fragmentação (silêncio).
        chip = self._chip_de_gpu(modelo)
        memoria_do_modelo: list[str] = []
        if chip is not None:
            # Família em que a marca extraída é o MONTADOR, não o produto: ela é
            # descartada e o fabricante do chip, derivado do próprio modelo,
            # entra no lugar.
            marca = chip
            # E a memória sai do MODELO para a VARIANTE. O bloco de prompt já
            # pede isso, mas prompt é sugestão: uma IA que escreve modelo="rx
            # 580 8gb" poria a memória na chave GROSSA e refragmentaria o
            # produto justamente no nível que precisa ser estável.
            #
            # O token não passa pela corroboração (que já rodou, e só olha a
            # `variante`), e mesmo assim mover é estritamente melhor que
            # deixar: hoje ele entraria na grossa sem eco nenhum. Na fina, o
            # pior caso de uma memória inventada é a variante não reunir
            # comparáveis e o anúncio cair no nível grosso, que é o
            # comportamento seguro já existente.
            memoria_do_modelo = [t for t in modelo.split("_") if _MEMORIA_RX.fullmatch(t)]
            if memoria_do_modelo:
                resto = [t for t in modelo.split("_") if not _MEMORIA_RX.fullmatch(t)]
                # Só move se sobrar modelo: "8gb" sozinho não identifica placa
                # nenhuma, e uma chave grossa `gen_amd` juntaria todas as GPUs
                # da AMD numa mediana só, que é colisão, o erro mais caro.
                if resto:
                    modelo = "_".join(resto)
                else:
                    memoria_do_modelo = []
        marca_tokens = marca.split("_")[:1] if marca else []

        grossa = self._cortar_grossa(marca_tokens, modelo.split("_"))
        assumidas = ["variante"] if data.get("_variante_parcial") else []

        # ordenar=False aqui, e a ordenação só no fim: `_limpar_variante`
        # precisa da ADJACÊNCIA original para decidir sobre "con"/"sin".
        variante = self.canon(data.get("variante"), ordenar=False)
        # A variante não pode repetir o que a chave grossa já diz. Medido em
        # 02/08/2026: a IA vinha devolvendo a CHAVE INTEIRA no campo, e `fina =
        # grossa + variante` duplicava marca e modelo dentro da própria chave. O
        # MX Master 3S tinha 29 anúncios repartidos em 7 variantes, seis delas
        # com 1 a 3 anúncios e TODAS mudas.
        #
        # A causa provável é a própria trava anti-fragmentação: o prompt afirma
        # as chaves já produzidas e pede para "reproduzir EXATAMENTE a mesma
        # chave", e o modelo copia a chave em vez de descrever os atributos
        # dela. O texto do prompt foi ajustado, mas prompt é sugestão: esta é a
        # garantia.
        if variante and self.prefixo.rstrip("_") in variante.split("_"):
            # A variante trouxe o prefixo do perfil, então ela É uma chave
            # copiada, não um atributo (nenhum vendedor descreve produto assim).
            #
            # Descartada INTEIRA, e não só depurada dos tokens da grossa, porque
            # a chave copiada pode ser a de OUTRA variante: um anúncio de MX
            # Master 3S recebeu a chave do 3 (sem o "s"), e limpar só o que
            # coincidia deixava um "3" órfão fabricando `..._3s_3_grafite`. Cair
            # no nível grosso perde a cor, mas junta o anúncio aos comparáveis
            # reais em vez de criar uma variante de um item só.
            variante = ""
        if variante:
            variante = self._limpar_variante(variante, set(grossa.split("_")))
        if memoria_do_modelo:
            variante = "_".join(
                sorted({*memoria_do_modelo, *(variante.split("_") if variante else [])})
            )
        if not variante:
            # Não existe nível acima de marca_modelo. Sem variante o anúncio
            # nasce no nível grosso, que `compute_reference` já sabe usar.
            return None, grossa, assumidas

        fina = cortar_cauda([*grossa.split("_"), *variante.split("_")], self.max_fina)
        if fina == grossa:
            # A truncagem comeu TODOS os tokens da variante: a chave fina ficou
            # idêntica à grossa, que é a mesma semântica de "sem variante".
            # Devolver a fina igual à grossa esconderia isso.
            return None, grossa, assumidas
        return fina, grossa, assumidas

    def label(self, vk: str | None) -> str:
        if not vk:
            return "sem chave"
        return vk.removeprefix(self.prefixo).replace("_", " ")

    # --- corroboração (ADR 0008 da OLX) -------------------------------------

    def corroborate(self, data: dict, strong: str, weak: str) -> tuple[dict, dict]:
        """Só entra na chave o pedaço da variante que ECOA na palavra do vendedor.

        A IA afirma variante a partir de nada, com convicção: "iPad Air" vira
        "256gb wifi" com confiança 1,0. Sem esta trava, a variante inventada
        cria uma chave fantasma que nunca junta comparáveis e nunca alerta, em
        silêncio.

        Só o texto FORTE (título mais descrição, a palavra do vendedor) serve de
        eco. Os atributos estruturados do Wallapop são auto-preenchidos e já
        mentiram chip no MacBook (ADR 0022 da OLX), então `weak` é ignorado de
        propósito: aceitá-lo tornaria a checagem circular, que é a falha que
        fabricou a variante fantasma daquele ADR.

        A evidência usa a chave `variante`. NUNCA usar a chave `chip`: ela é o
        gatilho da curva paciente em `app/ai/score.py`, e um perfil sem catálogo
        não merece aquela tolerância a desconto.
        """
        eff = dict(data)
        ev: dict = {}
        # ordenar=False, e a ordenação fica por conta de `_limpar_variante`: o
        # que sai daqui no eco parcial é gravado em `eff["variante"]` e volta a
        # `build_keys`, que precisa da ADJACÊNCIA original para decidir se
        # "con"/"sin" sobrevive (a preposição só vale junto do token seguinte).
        # Em ordem alfabética o "sin" do PS5 Digital caía depois de "lector",
        # ficava órfão no fim da lista e era descartado: o console sin lector
        # ia parar na chave do console CON lector (colisão, mediana do caro), e
        # a mesma variante gerava chaves diferentes conforme o eco fosse total
        # ou parcial (fragmentação). `veiculo.py` documenta a mesma armadilha.
        variante = self.canon(data.get("variante"), ordenar=False)
        if not variante:
            return eff, ev

        texto = self.canon(strong)
        pedacos = variante.split("_")
        com_eco = [tk for tk in pedacos if tem_eco(tk, texto)]
        if len(com_eco) == len(pedacos):
            ev["variante"] = "text"
            return eff, ev

        eff["variante"] = "_".join(com_eco)
        # Marcador PRIVADO, lido só por `build_keys`. `derive` persiste o `data`
        # bruto, não o `eff`, então ele não vaza para o banco.
        eff["_variante_parcial"] = True
        if com_eco:
            ev["variante"] = "text_parcial"
        else:
            ev["variante"] = "none"
            # Variante inteira inventada é sinal de que a leitura do anúncio não
            # merece confiança alta, e a confiança escala o score no fim da conta.
            ev["confidence_cap"] = 0.5
        return eff, ev
