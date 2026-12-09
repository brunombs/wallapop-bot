"""A espinha dos perfis que montam a chave a partir do texto do anúncio.

MacBook e iPhone derivam a chave de um catálogo fechado e daqui só usam as
coerções (`para_inteiro`, `texto_comparavel`), que servem a todos os perfis.
Os perfis SEM catálogo (produtos em geral, veículos) montam a chave com o que a
IA leu, e o modo de falha deles é a FRAGMENTAÇÃO: duas grafias do mesmo produto
viram duas chaves, cada uma junta poucos anúncios, nenhuma chega aos 5
comparáveis mínimos, e as duas ficam mudas para sempre, sem erro e sem log.

Os DADOS (sinônimos, ruído, regras) ficam em cada perfil, porque o vocabulário
de um iPad não é o de um Gol. O que mora aqui é o MECANISMO, e principalmente o
`cortar_com_prioridade`, cujas regras de corte custaram dois achados críticos de
COLISÃO (dois produtos diferentes na mesma chave) para serem descobertas.
"""
from __future__ import annotations

import re
import unicodedata


def bruto(texto: object) -> str:
    """Texto livre -> tokens separados por `_`, sem acento e sem pontuação.

    Sem nenhuma normalização semântica: é a forma que a corroboração precisa
    para procurar eco no texto do vendedor sem perder palavra nenhuma.
    """
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", t)).strip("_")


def para_inteiro(valor) -> int | None:
    """Coercao defensiva: o LLM as vezes devolve numeros como string."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        return int(float(valor))
    except (ValueError, TypeError, OverflowError):
        return None


def texto_comparavel(valor: str | None) -> str:
    """Grafia de anúncio -> texto comparável: sem acento, sem pontuação.

    Uma única normalização serve o parser do modelo E a corroboração, e é por
    isso que "iPad Air 6ª" ecoa o `ipad_air_6`. O NFKD faz o ordinal "2ª" virar
    "2a". Diferente de `bruto`, separa com espaço.
    """
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def compilar_sinonimos(sinonimos: dict[str, str]) -> "re.Pattern[str]":
    """Alternância com a chave mais longa primeiro, para "ps_5" ganhar de "ps".

    As bordas são "não é letra nem dígito", porque o separador já é `_`.
    """
    return re.compile(
        r"(?<![a-z0-9])("
        + "|".join(re.escape(k) for k in sorted(sinonimos, key=len, reverse=True))
        + r")(?![a-z0-9])"
    )


def tem_eco(token: str, texto_canon: str) -> bool:
    """O token aparece INTEIRO no texto canonizado, e não como pedaço de outro.

    As bordas de `_` são o que impede "256gb" de casar dentro de "1256gb".
    """
    return f"_{token}_" in f"_{texto_canon}_"


class Vocabulario:
    """Os sinônimos, as regras e o ruído de UM perfil, mais a regex deles.

    Existe para o perfil não ter que repassar quatro tabelas em cada chamada
    de canonização.
    """

    def __init__(
        self,
        sinonimos: dict[str, str],
        regras: tuple,
        ruido: frozenset[str],
    ) -> None:
        self.sinonimos = dict(sinonimos)
        self.regras = tuple(regras)
        self.ruido = frozenset(ruido)
        self.sin_rx = compilar_sinonimos(self.sinonimos)

    def _aplicar_sinonimos(self, texto: str) -> str:
        """Aplica sinonimos ate o ponto fixo, com limite contra ciclos."""
        t = texto
        for _ in range(3):
            trocado = self.sin_rx.sub(lambda m: self.sinonimos[m.group(1)], t)
            if trocado == t:
                break
            t = trocado
        return t

    def canon(
        self, texto: object, ordenar: bool = False, filtrar_ruido: bool = True
    ) -> str:
        """A forma canônica que entra na chave.

        `ordenar=True` põe os pedaços em ordem alfabética e tira repetição, o
        que faz "256gb wifi" e "wifi 256gb" produzirem a mesma chave de graça.

        Ordene só a parte que descreve CONFIGURAÇÃO (a variante de um produto,
        a versão de um veículo), onde a ordem em que o vendedor escreveu não
        significa nada. NÃO ordene a parte que IDENTIFICA o item, porque ali a
        ordem carrega significado: "air 5" não é "5 air", e "gol 1.0" não é
        "1.0 gol".

        `filtrar_ruido=False` roda o MESMO pipeline (sinônimos, regras,
        ordenação) sem descartar as palavras da lista de ruído. Serve a quem
        canoniza para procurar ECO no texto do vendedor, e não para montar
        chave: um marcador que não identifica o produto (o "km" de "98.000
        km") é ruído na chave e é justamente o que a busca por eco precisa
        encontrar. O padrão continua filtrando, porque montar chave é o uso
        normal; existe aqui, e não copiado dentro de cada perfil, para que
        todo passo novo de canonização valha para os dois usos de uma vez.

        NÃO trunca. Quem trunca é quem monta a chave, porque é quem conhece o
        limite da coluna daquele perfil.
        """
        t = bruto(texto)
        if not t:
            return ""
        # Sinônimos até PONTO FIXO, e não num passe só: a troca de uma entrada
        # pode CRIAR a grafia que outra entrada espera. "oculos rayban meta" só
        # vira "oculos_ray_ban_meta" depois que "rayban" é substituído, e num
        # passe único o varredor já tinha passado pelo começo do texto, então a
        # entrada longa ("oculos_ray_ban_meta" -> "ray_ban_meta") nunca chegava
        # a ser tentada: as duas grafias da MESMA frase nasciam em chaves
        # diferentes, que é a fragmentação que este módulo existe para evitar.
        #
        # O teto de passes existe porque nada impede que alguém escreva duas
        # entradas que se apontem ("a" -> "b" e "b" -> "a"): sem ele o pêndulo
        # travaria a canonização, e com ela a extração do lote inteiro. Três
        # passes cobrem com folga as cadeias reais (a mais longa do vocabulário
        # de hoje tem dois elos) e o `break` faz o caso comum, que converge no
        # segundo passe, não pagar pelo terceiro.
        t = self._aplicar_sinonimos(t)
        for rx, para in self.regras:
            t = rx.sub(para, t)
        tokens = [
            tk for tk in t.split("_")
            if tk and (not filtrar_ruido or tk not in self.ruido)
        ]
        sem_ruido = "_".join(tokens)
        if filtrar_ruido and sem_ruido != t:
            # 03/09/2026: em 21 de 26 titulos BMW com F20/F21, Serie 1 tambem
            # aparece. O ruido entre os dois so sai depois do primeiro passe;
            # reaplicar aqui deixa o sinonimo idempotente sem enumerar frases.
            sem_ruido = self._aplicar_sinonimos(sem_ruido)
            for rx, para in self.regras:
                sem_ruido = rx.sub(para, sem_ruido)
            tokens = [
                tk for tk in sem_ruido.split("_")
                if tk and tk not in self.ruido
            ]
        if ordenar:
            tokens = sorted(set(tokens))
        return "_".join(tokens)


def cortar_cauda(tokens: list[str], limite: int) -> str:
    """Junta os tokens sem passar do limite, cortando pela CAUDA da lista.

    Usada só para montar a chave FINA (a chave grossa mais a configuração):
    ali a configuração é sempre a cauda da lista, então cortar do fim para o
    começo descarta a configuração antes de tocar na chave grossa, que já cabe
    sozinha no limite dela (todo perfil define o teto da grossa menor que o da
    fina, porque a grossa é um prefixo da fina).

    NÃO serve para montar a chave GROSSA (use `cortar_com_prioridade`): lá quem
    fica no fim da lista é o que IDENTIFICA o item, e cortar a cauda o
    descartaria antes do contexto que o precede, que é exatamente o defeito que
    `cortar_com_prioridade` existe para evitar.

    Chave cortada no meio ("...quantu") continuaria estável e ainda serviria de
    chave, mas ficaria ilegível no painel, que é onde eu descubro fragmentação.
    """
    chave = "_".join(tokens)
    while len(chave) > limite and len(tokens) > 1:
        tokens = tokens[:-1]
        chave = "_".join(tokens)
    return chave[:limite].rstrip("_")


def cortar_com_prioridade(
    prefixo: str, cede_primeiro: list[str], protegido: list[str], limite: int
) -> str:
    """Monta a chave grossa (prefixo + o que cede + o protegido) com PRIORIDADE de corte.

    O protegido é a IDENTIDADE do produto; o que cede primeiro é só contexto.
    Uma versão antiga desta função cortava a lista `[prefixo, *cede_primeiro,
    *protegido]` sempre pelo FIM, e como o protegido vem por último ele era o
    primeiro sacrificado: uma marca ruidosa e comprida ("Apple Store Oficial
    Autorizado Revendedor Premium...") comia o modelo inteiro, e iPad, MacBook
    e Watch da mesma marca caíam todos na mesma chave grossa, uma COLISÃO
    (mediana errada, alerta falso). Quebrar o que cede e o protegido em tokens
    antes de cortar NÃO resolvia isso: só mudava a granularidade do descarte,
    porque nada impedia TODOS os tokens do protegido saírem antes de qualquer
    token do que cede. Por isso a ordem de corte virou regra explícita, e não
    mais "o que sobrar no fim da lista":

    1. Tokens de `cede_primeiro` saem primeiro, do fim para o começo.
    2. Tokens do `protegido` saem depois, mas NÃO pela cauda: uma segunda
       COLISÃO (achado crítico) mostrou que a cauda do protegido costuma
       carregar o discriminador real do produto (tamanho de tela, capacidade,
       geração, código de modelo). "Smart TV ... 65 polegadas" e "... 85
       polegadas" cortados pela cauda perdem exatamente o "65"/"85" e colidem
       na mesma chave grossa. Por isso o corte aqui remove do MEIO para trás,
       preservando sempre os 2 últimos tokens do protegido (quando ele tiver 3
       ou mais): a cabeça (que ajuda a reconhecer o produto no painel) encolhe
       primeiro, a cauda (que distingue o produto) só cede depois dela, e
       nunca todos os tokens saem.
    3. Se mesmo com a cabeça zerada a cauda preservada ainda não couber (o que
       cede e o meio já esgotados), o corte de emergência abre mão de tokens de
       cauda um a um, sempre pelo lado mais próximo da cabeça, até sobrar 1.
    4. Se esse último token do protegido sozinho ainda for maior que o espaço
       que sobrou, ele é cortado no comprimento disponível em vez de descartado
       por inteiro. Uma chave grossa truncada ainda distingue produtos entre
       si; uma chave sem nenhum pedaço do protegido (ou reduzida ao prefixo)
       não distingue nada e colide tudo.

    Resíduo conhecido que esta função NÃO fecha: dois modelos com a MESMA
    cabeça e a MESMA cauda, diferindo só no MIOLO que foi removido, ainda
    colidem (ex.: "X Pro Turbo 65 polegadas" e "X Max Turbo 65 polegadas" se
    a cabeça+cauda preservadas forem idênticas e só o miolo descartado
    mudar). Não existe corte que preserve cabeça, cauda E miolo dentro de um
    limite fixo de caracteres; a rede de proteção aqui cobre o caso comum (o
    discriminador mora na cauda), não todo caso possível.
    """
    prefixo_tokens = [prefixo]
    marca = list(cede_primeiro)
    modelo = list(protegido)

    def montar(modelo_atual: list[str]) -> str:
        return "_".join(prefixo_tokens + marca + modelo_atual)

    chave = montar(modelo)
    while len(chave) > limite and marca:
        marca = marca[:-1]
        chave = montar(modelo)

    # Cauda preservada: os 2 últimos tokens do protegido, quando ele tiver 3 ou
    # mais (com 1 ou 2 tokens não existe "meio" a cortar, o protegido inteiro já
    # É a cauda). `meio` é a cabeça descartável, cortada do seu próprio fim
    # (o lado mais perto da cauda) para o começo.
    cauda_n = min(2, len(modelo) - 1) if len(modelo) >= 3 else len(modelo)
    cauda = modelo[len(modelo) - cauda_n:]
    meio = modelo[: len(modelo) - cauda_n]
    while len(chave) > limite and meio:
        meio = meio[:-1]
        chave = montar(meio + cauda)
    modelo = meio + cauda

    while len(chave) > limite and len(modelo) > 1:
        # Corte de emergência: o que cede já zerado, cabeça (meio) já esgotada,
        # e mesmo assim a cauda preservada não cabe. Cede 1 token de cauda pelo
        # lado mais perto da cabeça (o mais à esquerda dos que sobraram),
        # nunca esvaziando o protegido por completo.
        modelo = modelo[1:]
        chave = montar(modelo)

    if len(chave) > limite:
        # Só resta 1 token do protegido (o que cede já foi zerado acima) e
        # mesmo assim não cabe: corta o próprio token no espaço disponível em
        # vez de devolver uma chave sem nenhum pedaço do protegido.
        base = "_".join(prefixo_tokens + marca)
        espaco = max(limite - len(base) - 1, 1)
        chave = (base + "_" + modelo[0][:espaco]).rstrip("_")
    return chave
