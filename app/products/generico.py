"""Perfil de produto: genérico (o PADRÃO).

Existe para o caso OPOSTO ao de um perfil de catálogo fechado. Aqueles nascem de
dedicação: alguém estuda o produto, mapeia as variantes que mexem no preço e
escreve o catálogo. Este serve para apontar o bot a um iPad, a um PS5 ou a um
Ray-Ban Meta do Wallapop sem estudar nada, e é ele que atende todo anúncio cuja
chave de perfil é desconhecida ou nula (`default_profile_key`, em base.py).

Sem catálogo não há chave pronta, e sem chave não há score nem alerta. Aqui a
chave é MONTADA a partir do que a IA leu no anúncio, e o risco único deste
desenho é a FRAGMENTAÇÃO: duas grafias do mesmo produto viram duas chaves, cada
uma junta 3 anúncios, nenhuma chega aos 5 mínimos, e as duas ficam mudas para
sempre, sem erro e sem log. Tudo que parece excesso de zelo neste arquivo
(canonização, sinônimos, ordenação dos pedaços) existe contra isso.

O MECANISMO não mora aqui: mora em `app/products/canon.py` e
`app/products/motor.py`, que são os mesmos para qualquer perfil sem catálogo. O
que este arquivo tem de próprio é o VOCABULÁRIO e os textos, e aqui eles estão
em ESPANHOL, porque o Wallapop é da Espanha e quem escreve o anúncio é um
vendedor espanhol. Traduzir o vocabulário do perfil equivalente da OLX não
serviria: "sin lector" não é "sem leitor" para nenhuma regex.

Os comentários dos catálogos abaixo vêm do brief da tarefa e estão preservados
como foram escritos, sem acento, de propósito: eles são a fonte, e reescrevê-los
tornaria impossível conferir a fidelidade da cópia.
"""

from __future__ import annotations

import re

from app.products.base import ProductProfile, register
from app.products.canon import Vocabulario
from app.products.motor import Motor

# --- Trava 1: canonização determinística ------------------------------------
#
# Palavras que descrevem o ESTADO ou a VENDA, não o produto. Se entrarem na
# chave, o mesmo iPad vira duas chaves só porque um vendedor escreveu "nuevo".
_RUIDO = frozenset(
    {
        # estado e venda, nao o produto
        "nuevo",
        "nueva",
        "usado",
        "usada",
        "seminuevo",
        "seminueva",
        "semi",
        "precintado",
        "precintada",
        "original",
        "impecable",
        "perfecto",
        "perfecta",
        "oferta",
        "rebajado",
        "chollo",
        "ocasion",
        "oportunidad",
        "urge",
        "urgente",
        "barato",
        "barata",
        "economico",
        "economica",
        "negociable",
        "envio",
        "envios",
        "incluido",
        "incluida",
        "completo",
        "completa",
        "unidad",
        "modelo",
        "version",
        "generacion",
        # conectivos
        "de",
        "del",
        "la",
        "el",
        "los",
        "las",
        "en",
        "por",
        "para",
        "y",
        "o",
        # o que acompanha citado em frase ("todos los accesorios")
        "todo",
        "toda",
        "todos",
        "todas",
        "accesorios",
        "accesorio",
        "extras",
    }
)
# "con" e "sin" NAO entram: sao a diferenca entre "1tb con lector" e
# "1tb sin lector" (PS5 normal contra Digital), dois precos distintos.

# --- Trava 2: sinônimos, versionados em código ------------------------------
# Aplicados sobre a forma já sem acento e separada por `_`. A chave pode ter
# mais de um token ("play_5"), e o valor também ("playstation_5"). A lista
# começa pequena de propósito e cresce quando aparecer duplicata no painel.
_SINONIMOS: dict[str, str] = {
    "ps5": "playstation_5",
    "ps_5": "playstation_5",
    "play_5": "playstation_5",
    "playstation5": "playstation_5",
    "ps4": "playstation_4",
    "ps_4": "playstation_4",
    "play_station": "playstation",
    "iwatch": "apple_watch",
    "reloj_apple": "apple_watch",
    "reloj_apple_watch": "apple_watch",
    "watch_apple": "apple_watch",
    "rayban": "ray_ban",
    "gafas_meta": "ray_ban_meta",
    "gafas_meta_ray_ban": "ray_ban_meta",
    "gafas_ray_ban_meta": "ray_ban_meta",
    "gafas_rayban_meta": "ray_ban_meta",
    "movil": "smartphone",
    "telefono": "smartphone",
    "television": "tv",
    "televisor": "tv",
    "smart_tv": "tv",
    "wi_fi": "wifi",
    "portatil": "laptop",
    "ordenador_portatil": "laptop",
}
# Regra de manutencao identica a da OLX (generico.py:51-123): chave de varios
# tokens que seja PREFIXO de frase real precisa da entrada da frase inteira
# tambem, senao a cauda sobra duplicada.
#
# Concretamente: "reloj_apple" é prefixo de "reloj_apple_watch", e sem a entrada
# da frase inteira o "watch" que a chave curta não consome sobraria depois da
# troca, produzindo "apple_watch_watch". A regex de sinônimos (montada em
# `app/products/canon.py`) ordena pela chave mais longa primeiro, então manter as
# duas entradas é seguro: a completa ganha quando as duas casam.
#
# "gafas_meta_ray_ban" entrou por esta regra, e não estava no bloco original: o
# nome comercial aparece nas duas ordens no anúncio espanhol, e sem a entrada
# "Gafas Meta Ray-Ban" virava `ray_ban_meta_ray_ban` enquanto "Gafas Ray-Ban
# Meta" virava `ray_ban_meta`, ou seja, o mesmo produto em duas chaves, que é a
# fragmentação que este arquivo existe para evitar.
#
# A rede de proteção é `test_nenhuma_chave_curta_deixa_cauda_na_frase_longa`
# (tests/test_generico.py), que varre a lista atrás de toda chave que seja
# prefixo de outra e reprova pedaço repetido no resultado. Ela só enxerga o que
# ESTÁ na lista: uma frase real que ninguém cadastrou continua invisível para
# ela, então, ao acrescentar entrada nova de vários tokens, teste à mão as duas
# grafias (com e sem a cauda) antes de confiar que convergem. Resíduo conhecido
# de hoje: "gafas meta rayban" (com "rayban" colado e nesta ordem) ainda produz
# `ray_ban_meta_ray_ban`. Fica assim de propósito, porque a T1.11 traz o perfil
# próprio de Ray-Ban e é lá que essas grafias serão tratadas de uma vez.

# Regras que valem para qualquer produto, escritas como padrão em vez de lista.
_REGRAS: tuple[tuple[re.Pattern[str], object], ...] = (
    # "5a generacion", "generacion 5", "5 gen" -> "5"
    (re.compile(r"(?<![a-z0-9])(\d{1,2})_?a?_(?:generacion|gen)(?![a-z0-9])"), r"\1"),
    (re.compile(r"(?<![a-z0-9])(?:generacion|gen)_(\d{1,2})(?![a-z0-9])"), r"\1"),
    # 1 TB == 1024 GB, um degrau de preco so
    (
        re.compile(r"(?<![a-z0-9])(\d{1,2})_?tb(?![a-z0-9])"),
        lambda m: f"{int(m.group(1)) * 1024}gb",
    ),
    (re.compile(r"(?<![a-z0-9])(\d{1,5})_?gb(?![a-z0-9])"), r"\1gb"),
    (re.compile(r"(?<![a-z0-9])(\d{1,3})_?mm(?![a-z0-9])"), r"\1mm"),
    (re.compile(r"(?<![a-z0-9])(\d{1,3})_?pulgadas?(?![a-z0-9])"), r"\1pulgadas"),
)

# --- O que ACOMPANHA a venda nunca é configuração ---------------------------
#
# Barrado só na VARIANTE, e não no vocabulário global (`_RUIDO`), porque estas
# palavras identificam PRODUTO em outros anúncios ("caja de herramientas",
# "cable HDMI"). Apagá-las em toda parte destruiria a chave grossa desses itens;
# barrá-las aqui só impede que "con caja" vire configuração de um mouse.
#
# Por que importa mais do que parece: anúncio com caja custa mais caro, então
# uma régua própria de `..._caja` nasceria inflada e comparada só com outros que
# têm caja, e o produto nunca mais acusaria oportunidade, sem erro e sem log.
_ACOMPANHA = frozenset(
    {
        "caja",
        "embalaje",
        "precinto",
        "factura",
        "ticket",
        "recibo",
        "manual",
        "garantia",
        "cargador",
        "cable",
        "fuente",
        "funda",
        "protector",
        "pegatina",
        "regalo",
    }
)
# "lector" NAO entra (PS5 Digital); "caja" entra aqui e NAO no ruido, porque
# "caja de herramientas" e produto e "con caja" e acompanhamento.


# --- Chaves -----------------------------------------------------------------
#
# A LÓGICA de montar chave mora em `app/products/motor.py`, parametrizada pela
# configuração acima. O prefixo é o que impede uma chave deste perfil de colidir
# com a de outro, e é o que `label` remove para exibir.
_MOTOR = Motor(
    prefixo="gen_", vocabulario=Vocabulario(_SINONIMOS, _REGRAS, _RUIDO), acompanha=_ACOMPANHA
)


# --- Defeitos, em três camadas ----------------------------------------------
# CAMADA 1, a régua de piso. Determinística, roda sobre a lista `defects` do
# LLM (frases curtas e diretas) e de novo em cada rescore de graça. É
# deliberadamente ampla: um botão que não funciona também cai aqui e condena o
# anúncio inteiro. O erro é aceito porque os dois erros não custam igual, e
# perder um negócio é barato perto de comprar errado.
_GRAVE_RX = re.compile(
    r"no\s*(enciende|arranca|funciona|da\s*imagen)"
    r"|para\s*piezas|solo\s*piezas|despiece"
    r"|mojad|oxidad|da[ñn]o\s*por\s*agua"
    r"|placa\s*(quemad|estropead)"
    r"|r[ée]plica|clon|copia\s*exacta|\b1:1\b"
    r"|solo\s*(la\s*)?caja"  # vende so a caixa: golpe classico
    r"|solo\s*cambio|permuto\s*solo"  # sem venda, o preco anunciado nao e preco
)

# CAMADA 3 (parte 1): sinais lidos direto do TEXTO do vendedor. Complementam o
# `defects` do LLM em vez de substituí-lo, porque a descrição que vai ao prompt é
# cortada em 700 caracteres e o aviso costuma estar depois do corte.
#
# (flag, padrão, aplica_guarda_de_negação). A guarda NÃO se aplica quando o
# defeito É a negação: "sin cargador" quer dizer que ele não vem, e aplicá-la ali
# apagaria exatamente o sinal que se quer pegar.
_SINAIS: tuple[tuple[str, re.Pattern[str], bool], ...] = tuple(
    (nome, re.compile(padrao), guarda)
    for nome, padrao, guarda in (
        ("pantalla_rota", r"(pantalla|cristal)\s*(rot|rajad|agrietad|estallad)|grieta", True),
        (
            "bateria_degradada",
            r"bater[íi]a\s*(degradad|agotad|para\s*cambiar|mal)"
            r"|salud\s*(de\s*)?bater[íi]a\s*(baja|al\s*[0-7]\d\s*%)",
            True,
        ),
        ("no_funciona_algo", r"no\s*funciona|dej[óo]\s*de\s*funcionar|fall[ao]", True),
        ("sin_cargador", r"sin\s*cargador|no\s*incluye\s*cargador", False),
        ("precintado_o_garantia", r"precintad|sin\s*abrir|garant[íi]a|factura", True),
    )
)
# CAMADA 3 (parte 2): a tradução em pontos, que é do CÓDIGO e não da IA. Os
# valores são ponto de partida: recalibrar e subir a versão do score repontua
# todo o histórico de graça.
_PESOS = {
    "pantalla_rota": -10,
    "bateria_degradada": -8,
    "no_funciona_algo": -8,
    "sin_cargador": -2,
    "precintado_o_garantia": 3,
}
# Palavras que INVERTEM o sentido do sinal quando aparecem logo antes dele.
# "Nunca tuvo la pantalla rota" é argumento de venda, e lê-la como defeito
# derrubaria justamente o anúncio bom.
_NEGACAO_RX = re.compile(r"\b(no|nunca|sin|jam[áa]s|cero)\b")
# Janela, em caracteres, para a negação valer sobre o sinal. Sem limite, uma
# negação no começo do anúncio apagaria um defeito declarado três linhas depois.
_JANELA_NEGACAO = 25

# CAMADA 2 traduzida. Perguntar à IA "quão prejudicial é isto" exigiria que ela
# soubesse preço de peça e mão de obra por categoria, e ela chutaria. A pergunta
# que ela responde bem, porque está escrita no anúncio, é se o produto funciona
# por inteiro, com limitação, ou não funciona.
#
# Esta tabela não vem do brief: veio do perfil equivalente da OLX
# (`generico.py`), porque `impacto_funcional` está em `_EXTRA_FIELDS` e é
# explicado no prompt. Sem ela o campo seria extraído, gravado e nunca
# consultado, que é a armadilha do `battery_cycles` registrada em base.py.
_IMPACTO: dict[str, int] = {
    "nenhum": 0,
    "estetico": -4,
    "limita_uso": -12,
    "nao_funciona": -30,
}


def _afirmado(rx: re.Pattern[str], texto: str, guarda: bool) -> bool:
    """O sinal aparece no texto SEM uma negação logo antes."""
    for m in rx.finditer(texto):
        if not guarda:
            return True
        if not _NEGACAO_RX.search(texto[max(0, m.start() - _JANELA_NEGACAO) : m.start()]):
            return True
    return False


def _text_flags(texto: str) -> list[str]:
    """Sinais de desvalorização (e de valor) achados na palavra do vendedor.

    Roda sobre título mais descrição COMPLETA, e é aí que ela ganha do prompt: a
    IA só enxerga os primeiros 700 caracteres, e o "batería degradada" do fim do
    anúncio costuma estar depois disso.
    """
    t = (texto or "").lower()
    flags: list[str] = []
    for nome, rx, guarda in _SINAIS:
        # A mesma flag pode ganhar mais de um padrão depois (é assim no perfil
        # iPhone da OLX, de onde este mecanismo veio), então o `not in` não é
        # enfeite: sem ele a flag entraria duas vezes e o peso seria descontado
        # em dobro.
        if nome not in flags and _afirmado(rx, t, guarda):
            flags.append(nome)
    return flags


def _score_penalty(ext: dict) -> float:
    total = float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))
    return total + _IMPACTO.get(str(ext.get("impacto_funcional") or "").lower(), 0)


# --- Prompt e registro ------------------------------------------------------

_PROMPT_RULES = """\
- Este perfil aceita QUALQUER produto eletronico de consumo (tablet, console, TV, \
relogio, oculos, audio, foto, informatica). `is_target`: false so para acessorio \
vendido sozinho (funda, protector, cable, cargador, mando avulso), peca avulsa, \
servico, veiculo e imovel.
- Os anuncios estao em ESPANHOL. Leia os termos como um comprador espanhol leria.
- `marca`: o fabricante, uma palavra quando possivel (apple, sony, samsung, meta, \
lg, xiaomi). Omita se nao der para saber.
- `modelo`: o produto comercial COM a geracao ou a versao, como o vendedor o chama. \
Ex: "ipad air 5", "playstation 5 slim", "apple watch series 10", "galaxy s24 ultra".
- `variante`: SO a configuracao que muda o preco dentro do MESMO modelo, ex: \
"256gb wifi", "1tb con lector", "46mm gps". Omita se o anuncio nao disser.
- ATENCAO, o erro mais caro deste perfil: a GERACAO pertence ao `modelo`, NUNCA a \
`variante`. "iPad Air 5" e "iPad Air 4" sao produtos de precos diferentes. Escreva \
modelo="ipad air 5" e variante="256gb", jamais modelo="ipad air" e \
variante="5a generacion 256gb".
- NAO invente `variante`. Se o vendedor nao disser a capacidade, o tamanho ou a \
conectividade, OMITA o campo. Os campos estruturados do Wallapop sao preenchidos \
pelo vendedor e PODEM estar errados: titulo e descricao mandam.
- `variante` NAO repete a marca nem o modelo, e NUNCA e uma chave: escreva o \
atributo ("grafito", "256gb"), jamais algo como "gen_sony_playstation_5_1tb".
- O que ACOMPANHA a venda nao e `variante`: caja, factura, garantia, cargador e \
"todos los accesorios" ficam FORA dela. `variante` e o que o produto E.
- RED FLAGS que voce DEVE procurar (em espanhol no anuncio): "no enciende", \
"para piezas", "solo caja" (vende so a caixa), "replica"/"clon", cuenta o iCloud \
bloqueado, IMEI reportado, "solo cambio"/"permuto" (so troca, nao vende), \
"reservado", loja profissional disfarcada de particular.
- `impacto_funcional`: o que os defeitos citados fazem com o USO do produto. \
"nenhum" = nada declarado; "estetico" = so aparencia (aranazo, marca de uso); \
"limita_uso" = funciona com limitacao (um puerto falha, bateria dura pouco); \
"nao_funciona" = no enciende, para piezas, bloqueado em conta que o vendedor \
nao tem. Julgue so pelo que esta escrito, nao estime custo de conserto.
- `defects`: liste com a palavra do vendedor."""

_EXTRA_FIELDS = {
    "marca": {"type": "string"},
    "modelo": {"type": "string"},
    "variante": {"type": "string"},
    "impacto_funcional": {
        "type": "string",
        "enum": ["nenhum", "estetico", "limita_uso", "nao_funciona"],
    },
}

PROFILE = ProductProfile(
    key="generico",
    display_name="Produtos (geral)",
    display_name_plural="Produtos em geral",
    noun="produto",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_MOTOR.build_keys,
    label=_MOTOR.label,
    corroborate=_MOTOR.corroborate,
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    # Sem régua de escopo por título, ao contrário do perfil equivalente da OLX:
    # aquela lista é de palavras PORTUGUESAS ("capa", "película", "só a caixa") e
    # não reconheceria uma "funda" nem um "solo la caja". Traduzi-la aqui seria
    # escrever catálogo novo sem um anúncio real para calibrá-lo, e o erro dessa
    # régua é o caro: descartar um anúncio bom é perda invisível e irreversível,
    # enquanto deixar passar um acessório custa uma requisição de enriquecimento
    # e a IA ainda o recusa depois com `is_target=false`.
    out_of_scope=lambda _t: False,
    # Sem catálogo fechado, a IA reinventa a grafia a cada lote e a chave se
    # fragmenta em silêncio: o prompt recebe as chaves que este perfil já
    # produziu, para ela reutilizar em vez de reinventar.
    afirma_chaves_conhecidas=True,
    # `type_attributes` do detalhe do Wallapop. Ao contrário da OLX, aqui existe
    # um conjunto comum a toda categoria, então a linha de specs do Telegram tem
    # o que mostrar em qualquer produto.
    spec_props=("brand", "model", "storage_capacity", "color", "condition"),
    # O piso padrão (100 EUR) foi calibrado só com produto Apple e vira
    # armadilha aqui: este perfil também cobre fone, ferramenta e instrumento,
    # produto que legitimamente custa 30 EUR. O piso existe contra preço
    # SIMBÓLICO ("1 EUR", o "escríbeme" de quem não anuncia o preço real), não
    # contra produto barato, então ele desce para 10 EUR.
    ref_price_floor_eur=10,
    example_url="https://es.wallapop.com/search?keywords=ipad%20air%205",
)

register(PROFILE)
