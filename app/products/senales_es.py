"""Sinais de desvalorização dos perfis Apple do Wallapop, em ESPANHOL.

Uma fonte só. As regexes de iCloud, IMEI, "no enciende", mojado, piezas,
réplica, "solo caja" e "solo cambio" são IDÊNTICAS em todo perfil Apple (é o
mesmo vendedor espanhol escrevendo sobre iPhone, iPad, Watch ou Ray-Ban), e
copiá-las de perfil em perfil garante o pior desfecho possível: alguém melhora
a regex do iCloud num arquivo, o histórico daquele produto é repontuado de
graça no rescore seguinte, e os outros três continuam com a versão velha sem
que nada acuse a diferença.

O que MUDA por perfil, e por isso não mora aqui:

- QUAIS sinais valem. Face ID não existe na maioria dos iPads, e a traseira de
  um iPad é alumínio (amassa, não racha): as duas flags simplesmente não são
  produzidas por aquele perfil.
- QUANTO cada um pesa. Num iPad a tela é cara, então `pantalla_rota` (-10) dói
  MAIS que `pantalla_cambiada` (-8); num iPhone é o contrário, porque lá a
  troca de tela é barata e o aparelho trincado é justamente o que se compra
  para revender.

Por isso a interface é `construir_text_flags(nomes)`: cada perfil escolhe o seu
subconjunto e guarda a própria tabela de pesos.

A trilha inteira roda sobre título mais descrição COMPLETA, e é aí que ela ganha
do prompt: a IA só enxerga os primeiros 700 caracteres, e o "ojo: no enciende"
costuma estar depois disso. Sendo código puro, ela ainda roda de novo em cada
rescore de graça (ADR 0001 da OLX).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

# "nunca se ha mojado" / "nunca se a mojado" e elogio (10/12/2026). Lookbehinds
# so colados, para nao apagar "no enciende, se mojo".
_NUNCA = (
    r"(?<!nunca\sse\sa\s)(?<!nunca\sse\sha\s)(?<!nunca\sha\s)"
    r"(?<!jam[áa]s\sse\sha\s)(?<!jam[áa]s\sha\s)"
)
# "nunca se mojo" (sem "ha") continua sinal: test_watch fixa essa escolha.
# "la linterna, que no enciende" e a lanterna, nao o aparelho (10/12/2026).
_NAO_LINTERNA = (
    r"(?<!linterna\s)(?<!linterna,\s)(?<!linterna\sque\s)"
    r"(?<!linterna,\sque\s)(?<!flash\s)(?<!flash\sque\s)"
)

# O que ZERA um produto Apple (score 0, fora da base de referência). Lista curta
# e deliberada: tudo o mais vira DESCONTO, porque na revenda o defeito
# recuperável é oportunidade, não descarte. Tela trincada NÃO entra: é
# justamente o anúncio que se compra abaixo do mercado.
#
# Vale para iPhone e iPad como está. O MacBook tem régua própria (lá a tela
# trincada condena) e por isso não importa esta.
GRAVE_RX = re.compile(
    r"icloud|cuenta\s*(de\s*)?apple|(?<!sin )bloqueo\s*de\s*activaci[óo]n|activaci[óo]n\s*bloquead"
    r"|no\s*tengo\s*la\s*(cuenta|contrase[ñn]a)"
    # `\brobad`: "comprobado"/"probado" nao sao robo. `reportad` solto pegava
    # "bloqueado y reportado" de aviso de golpe; so vale ligado ao aparelho.
    r"|imei\s*(bloquead|reportad|sucio)"
    r"|(?:imei|m[óo]vil|tel[ée]fono|iphone|equipo)\s+(?:est[áa]\s+|fue\s+|ha\s+sido\s+)?reportad[oa]"
    r"|denunciad"
    r"|bloquead[oa]\s*(por\s*)?(la\s*)?operadora|\brobad|sustra[íi]d"
    rf"|{_NAO_LINTERNA}no\s*(enciende|arranca|da\s*imagen)"
    r"|para\s*piezas|solo\s*piezas|despiece"
    # NÚMERO e ACENTO não mudam a classe do defeito, e esta linha é a
    # calibração que a T1.10 deferiu, fechada na T1.11 com o Ray-Ban Meta como
    # gatilho (primeiro produto de nome plural do repositório: "las gafas se
    # mojaron", "se cayeron al agua").
    #
    # O gap era duplo e assimétrico. Aqui só existia `mojad`, que pega "mojado"
    # e "mojada" e não pega verbo nenhum: "se mojó", "se mojo" (sem acento, a
    # grafia que a T1.10 registrou) e "se mojaron" passavam batido. A entrada
    # `mojado` da tabela de flags, logo abaixo, sempre teve o singular, então a
    # MESMA frase produzia flag de desconto de um lado e não zerava do outro,
    # conforme o número e o acento com que o vendedor escreveu.
    rf"|{_NUNCA}(?:mojad|se\s*moj(?:[óo]|aron))|oxidad|da[ñn]o\s*por\s*agua"
    r"|se\s*cay(?:[óo]|eron)\s*al\s*agua"
    r"|r[ée]plica|clon|copia\s*exacta|\b1:1\b"
    r"|solo\s*(la\s*)?caja"
    r"|solo\s*cambio|permuto\s*solo"
)

# Palavras que INVERTEM o sentido do sinal quando aparecem logo antes dele.
# "Pantalla nunca cambiada" é argumento de venda, e lê-la como defeito
# derrubaria justamente o anúncio bom.
NEGACAO_RX = re.compile(r"\b(no|nunca|sin|jam[áa]s|cero)\b")
# "ni" so colado ao sinal ("ni pantalla rota", 10/12/2026): solto na janela de
# 25 caracteres ele apagava "ni cargador original. Salud de bateria al 78%".
NI_COLADO_RX = re.compile(r"\bni\s+(?:(?:la|el|una|un)\s+)?(?:pantalla\s+)?$")
# Janela, em caracteres, para a negação valer sobre o sinal. Sem limite, uma
# negação no começo do anúncio apagaria um defeito declarado três linhas depois.
JANELA_NEGACAO = 25

# nome da flag -> ((padrão, aplica_guarda_de_negação), ...).
#
# A guarda NÃO se aplica quando o defeito É a negação: "sin face id" quer dizer
# que ele não funciona, e "no enciende" idem. Aplicá-la ali apagaria exatamente
# o sinal que se quer pegar.
#
# Uma flag pode ter MAIS DE UM padrão (ver `pantalla_cambiada`), com guardas
# diferentes; ela entra uma vez só, senão o peso sairia em dobro.
#
# A ordem é a de leitura no painel e é estável de propósito.
SINAIS: dict[str, tuple[tuple[re.Pattern[str], bool], ...]] = {
    "icloud_bloqueado": (
        (
            re.compile(
                r"icloud\s*(bloquead|con\s*cuenta)"
                r"|cuenta\s*(del\s*)?(due[ñn]o\s*)?anterior"
                r"|no\s*(tengo|s[ée])\s*la\s*contrase[ñn]a"
            ),
            False,
        ),
        # "sin bloqueo de activacion" e argumento de venda: aqui com guarda.
        (re.compile(r"bloqueo\s*de\s*activaci[óo]n"), True),
    ),
    "imei_bloqueado": (
        (
            re.compile(
                r"imei\s*(bloquead|reportad|sucio)|con\s*informe"
                r"|(?:imei|m[óo]vil|tel[ée]fono|iphone|equipo)\s+(?:est[áa]\s+|fue\s+|ha\s+sido\s+)?reportad[oa]"
                r"|bloquead[oa]\s*(por\s*)?(la\s*)?operadora|\brobad|sustra[íi]d"
                r"|solo\s*(funciona\s*)?(con\s*)?sim\s*(extranjer|de\s*fuera|american)"
            ),
            True,
        ),
    ),
    "no_enciende": (
        (
            re.compile(
                _NAO_LINTERNA + r"no\s*(enciende|arranca|da\s*imagen)"
                r"|sin\s*imagen"
            ),
            False,
        ),
    ),
    "piezas": ((re.compile(r"(para|solo)\s*piezas|despiece"), False),),
    "mojado": (
        # O plural ("se mojaron", "se cayeron al agua") entrou com o Ray-Ban
        # Meta, o primeiro produto de nome plural: é como o vendedor escreve
        # sobre um par de gafas, e sem ele o sinal não disparava. O singular já
        # estava aqui, e é por isso que a calibração desta tarefa foi no
        # `GRAVE_RX` (ver o comentário lá): as duas listas precisam concordar,
        # senão a mesma frase desconta de um lado e não zera do outro.
        #
        # A guarda de negação continua DESLIGADA, como em toda a entrada desde
        # sempre, e não é esquecimento: aqui ela erraria para o lado caro.
        # "No enciende, se mojó" tem uma negação a menos de 25 caracteres do
        # sinal e teria o dano por água apagado justamente no anúncio que mais
        # o declara. Ligá-la seria recalibrar a TABELA, com efeito nos quatro
        # perfis, e não é o que esta tarefa faz.
        (
            re.compile(
                _NUNCA + r"(?:se\s*moj(?:[óo]|aron)|mojad)"
                r"|oxidad|da[ñn]o\s*por\s*agua"
                r"|se\s*cay(?:[óo]|eron)\s*al\s*agua"
            ),
            False,
        ),
    ),
    "face_id_inoperante": (
        (
            re.compile(
                r"face\s*id\s*(no\s*(funciona|va|reconoce)|estropead|desactivad|roto"
                r"|con\s*(fallo|problema))|sin\s*face\s*id"
            ),
            False,
        ),
    ),
    "pantalla_cambiada": (
        (
            re.compile(
                r"pantalla\s*(cambiad|no\s*original|gen[ée]ric|de\s*copia|compatible)"
                r"|pieza\s*desconocida|incell"
            ),
            True,
        ),
        # Segundo padrão da MESMA flag, sem guarda: aqui o defeito É a negação.
        # "sin true tone" é o sintoma clássico de tela não original, e a guarda
        # o apagaria. Já "true tone" sozinho é argumento de venda e não conta.
        (re.compile(r"(sin|no\s*tiene|no\s*funciona\s*el)\s*true\s*tone"), False),
    ),
    "pantalla_rota": (
        (
            re.compile(
                r"(pantalla|cristal\s*frontal)\s*(rot|rajad|agrietad|estallad)"
                r"|grieta\s*en\s*la\s*pantalla"
            ),
            True,
        ),
    ),
    "trasera_rota": (
        (
            re.compile(
                r"(cristal\s*)?traser[oa]\s*(rot|rajad|agrietad)|tapa\s*(rot|rajad|agrietad)"
                # "la parte de atras que el cristal lo tiene algo agrietado"
                # (10/12/2026): lado dito por extenso, sem a palavra "trasera"
                r"|parte\s*(?:de\s*)?(?:atr[áa]s|detr[áa]s)"
                r"(?:(?!pantalla|\bpero\b|\baunque\b)[^.\n]){0,40}?(?:rot[oa]|rajad|agrietad)"
            ),
            True,
        ),
    ),
    "camara_o_audio": (
        (
            re.compile(
                r"c[áa]mara\s*(borros|no\s*funciona|estropead|con\s*(fallo|problema))"
                r"|micr[óo]fono\s*no|altavoz\s*(bajo|no)|auricular\s*no"
            ),
            False,
        ),
    ),
    "bateria_cambiada": ((re.compile(r"bater[íi]a\s*(cambiad|no\s*original|gen[ée]ric)"), True),),
    # Bateria GASTA, que é outra coisa da trocada: nasceu no perfil do Watch,
    # como sinal próprio dele, e MUDOU para cá quando o Ray-Ban Meta passou a
    # precisar dela. É a regra deste módulo em ação (o sinal muda de casa em vez
    # de ser copiado), e o que a torna barata é o rescore: melhorar a regex aqui
    # repontua o histórico dos dois produtos de uma vez.
    #
    # Fica de fora do iPhone de propósito: lá existe `battery_health_pct`, um
    # número, e ele é melhor que qualquer regex.
    "bateria_degradada": (
        (
            re.compile(
                r"bater[íi]a\s*(degradad|agotad|para\s*cambiar|mal)"
                r"|salud\s*(de\s*)?bater[íi]a\s*(baja|al\s*[0-7]\d\s*%)"
            ),
            True,
        ),
    ),
    "precintado_o_garantia": (
        (
            re.compile(
                r"precintad|sin\s*abrir|applecare|garant[íi]a\s*(apple|de\s*\d|hasta)|factura"
            ),
            True,
        ),
    ),
}

# Trinco sem lado declarado. Vale como o PIOR lado disponível no perfil e só
# quando nenhum lado foi citado: descontar demais custa um alerta a menos,
# descontar de menos custa um alerta errado, e o segundo é o caro.
TRINCO_GENERICO_RX = re.compile(r"\brot[oa]s?\b|\brajad[oa]\b|\bagrietad[oa]\b")
# Os lados possíveis, do pior para o menos grave. O trinco genérico cai no
# primeiro que o perfil produzir (num iPad só existe `pantalla_rota`, então a
# traseira amassada de quem escreveu "roto" também desce para a tela, que é o
# pior caso).
LADOS_DO_TRINCO = ("pantalla_rota", "trasera_rota")


# "el cristal de una camara un poco roto": e a lente, nao a tela (10/12/2026).
_VIDRO_DE_CAMERA = re.compile(
    r"(?:cristal|vidrio)\s+(?:de\s+)?(?:la\s+|una\s+|las\s+|el\s+)?"
    r"(?:c[áa]maras?|lentes?|objetivos?)\b[^.\n]{0,25}?(?:rot[oa]|rajad|agrietad)"
)


def afirmado(rx: re.Pattern[str], texto: str, guarda: bool) -> bool:
    """O sinal aparece no texto SEM uma negação logo antes."""
    for m in rx.finditer(texto):
        if not guarda:
            return True
        if not (
            NEGACAO_RX.search(texto[max(0, m.start() - JANELA_NEGACAO) : m.start()])
            or NI_COLADO_RX.search(texto[max(0, m.start() - 25) : m.start()])
        ):
            return True
    return False


def construir_text_flags(nomes: Sequence[str]) -> Callable[[str], list[str]]:
    """Devolve o `text_flags` de um perfil, com o subconjunto de sinais dele.

    Nome que não existe na tabela quebra AQUI, no import do perfil, e é de
    propósito: um erro de digitação num nome de flag produziria um sinal que
    nunca dispara e um peso que nunca desconta, em silêncio, para sempre.
    """
    desconhecidos = [n for n in nomes if n not in SINAIS]
    if desconhecidos:
        raise KeyError(f"sinais inexistentes em senales_es: {desconhecidos}")
    escolhidos = set(nomes)
    # A ordem é a da TABELA, não a do perfil: assim dois perfis com o mesmo
    # sinal o listam na mesma posição.
    tabela = tuple((nome, SINAIS[nome]) for nome in SINAIS if nome in escolhidos)
    lados = tuple(lado for lado in LADOS_DO_TRINCO if lado in escolhidos)

    def text_flags(texto: str) -> list[str]:
        t = (texto or "").lower()
        flags: list[str] = []
        for nome, padroes in tabela:
            if any(afirmado(rx, t, guarda) for rx, guarda in padroes):
                flags.append(nome)
        if (
            lados
            and not any(lado in flags for lado in lados)
            and afirmado(TRINCO_GENERICO_RX, _VIDRO_DE_CAMERA.sub(" ", t), True)
        ):
            flags.append(lados[0])
        return flags

    return text_flags
