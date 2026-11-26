"""Perfil de produto criado pelo painel, sem uma linha de codigo novo.

Um perfil de air fryer nao precisa de funcao nenhuma. O motor
(`app/products/motor.py`) ja sabe montar chave, corroborar contra o texto do
vendedor e limpar a variante; o que distingue um produto do outro e DADO: o
vocabulario (sinonimos, ruido), o texto de regras que vai ao prompt e o piso de
preco. E isso que a tabela `custom_profiles` (migracao 011) guarda.

O que este modulo NAO faz, e nao vai fazer: executar nada que venha do
formulario. As regras de defeito, escopo e pontuacao sao as do perfil generico
(`app/products/generico.py`), importadas daqui, porque sao conhecimento sobre
anuncio de produto usado em geral, no ESPANHOL do Wallapop, nao sobre o produto
que o dono escolheu monitorar. Um campo de texto que virasse codigo executado
no servidor entregaria a chave da API, o token do Telegram e o banco a quem
alcancasse o painel.

Consequencia disso, e e uma limitacao real: perfil que precise de comportamento
genuinamente novo continua sendo codigo (iPhone e MacBook derivam o catalogo
por regra, Ray-Ban Meta tem regra propria de geracao). Esses nao sairiam daqui.

Porte do `app/products/declarativo.py` da OLX (ver notas internas
task-1.20-brief.md`), adaptado ao motor declarativo desta base (T1.5) e ao
vocabulario espanhol do perfil generico (T1.6).
"""
from __future__ import annotations

import json
import re

from app.products.base import ProductProfile
from app.products.canon import Vocabulario, bruto
from app.products.motor import Motor

# A chave do perfil vira o prefixo de toda chave de produto dele
# (`watch2` -> `watch2_apple_watch_series_9`). Curta por necessidade, nao por
# gosto: o prefixo come espaco do limite da coluna (60 caracteres na chave
# grossa, `Motor.max_grossa`), e o que for cortado sai do MODELO, que e o que
# identifica o produto. O mesmo limite ja vale para `Search.profile_key` e
# `Analysis.profile_key` (`String(12)` em app/models.py).
MAX_KEY = 12
KEY_RX = re.compile(r"^[a-z][a-z0-9_]{1,%d}$" % (MAX_KEY - 1))

# As chaves que o codigo ja usa. Um perfil do painel nao pode toma-las: os
# anuncios ja coletados apontam para elas, e o registro (`app/products/base.py`)
# e um dicionario, entao uma chave repetida sequestraria o perfil de codigo.
KEYS_RESERVADAS = frozenset(
    {"generico", "iphone", "macbook", "ipad", "watch", "rayban", "veiculo"})


def key_invalida(key: str) -> str | None:
    """Devolve o motivo de a chave nao servir, ou None se ela serve."""
    if not KEY_RX.match(key or ""):
        return (
            f"Use de 2 a {MAX_KEY} caracteres, so letras minusculas, numeros e "
            "_, comecando por letra."
        )
    if key in KEYS_RESERVADAS:
        return f"'{key}' ja e um perfil do sistema."
    return None


def tokens(valor: object) -> list[str]:
    """Lista bruta (de formulario ou de JSON) -> lista de TOKENS.

    Ruido e "acompanha" sao comparados token a token contra o texto ja
    canonizado (`Vocabulario.canon` e `Motor._limpar_variante`), onde o
    separador e `_`. Uma entrada com espaco ("sin lector", "cable usb-c") nao
    casa com token nenhum e fica morta, sem erro e sem log, e e exatamente o
    que a IA escreve quando ninguem lhe diz o formato.

    Por isso a frase e SEPARADA em vez de recusada: "cable usb-c" vira "cable"
    e "usb". Separar e seguro aqui porque a lista e de UM perfil (ela e somada
    ao vocabulario global, nunca o substitui) e porque o resultado fica visivel
    no formulario, onde o dono apaga o que nao quiser antes de criar.

    Token de 1 caractere sai: ele e o resto de "usb-c" e de "1.0", e casaria
    com qualquer letra solta do texto do vendedor.
    """
    if not isinstance(valor, list):
        return []
    saida: list[str] = []
    for item in valor:
        if not isinstance(item, str):
            continue
        for token in bruto(item).split("_"):
            if len(token) > 1 and token not in saida:
                saida.append(token)
    return saida


def mapa_de_sinonimos(valor: object) -> dict[str, str]:
    """Dicionario bruto (de formulario ou de JSON) -> sinonimos na forma canonica.

    A regex de sinonimos e montada com `re.escape` sobre as chaves
    (`compilar_sinonimos`, app/products/canon.py), entao uma chave com espaco
    nao da erro: ela apenas nunca encontra nada. Sinonimo e a trava contra
    fragmentacao (duas grafias do mesmo produto viram duas chaves, nenhuma
    junta os 5 comparaveis minimos e as duas ficam mudas), e uma trava que nao
    dispara e pior que nenhuma, porque o painel a mostra como se estivesse
    valendo.

    Ao contrario do ruido, a chave PODE ter varios tokens: `bruto` ja produz a
    forma que o texto canonizado tem ("reloj apple" -> "reloj_apple"), e o
    generico usa isso desde sempre ("reloj_apple_watch": "apple_watch").
    """
    if not isinstance(valor, dict):
        return {}
    saida = {}
    for k, v in valor.items():
        de, para = bruto(k), bruto(v)
        # Par que vira identico depois de canonizar nao e sinonimo, e ruido no
        # meio da lista: a IA devolve "mx keys mini" -> "mx keys mini" com
        # alguma frequencia.
        if de and para and de != para:
            saida[de] = para
    return saida


def _carga_dict(bruto_json: str | None) -> dict:
    """Coluna Text (JSON de objeto) -> dict. Coluna torta ou vazia vira {}."""
    if not bruto_json:
        return {}
    try:
        dados = json.loads(bruto_json)
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _carga_lista(bruto_json: str | None) -> list:
    """Coluna Text (JSON de lista) -> list. Coluna torta ou vazia vira []."""
    if not bruto_json:
        return []
    try:
        dados = json.loads(bruto_json)
    except (TypeError, ValueError):
        return []
    return dados if isinstance(dados, list) else []


def montar(linha) -> ProductProfile:  # noqa: ANN001
    """Uma linha de `custom_profiles` -> um `ProductProfile` pronto para uso.

    `linha` e qualquer objeto com os atributos da tabela (a linha do ORM em
    producao, um `SimpleNamespace` em teste): este modulo nao importa
    `app.models`, para o pacote `app.products` continuar sem depender do banco.

    As regras de vocabulario do perfil sao SOMADAS as do generico, nunca
    substituem: o dono que cadastra "air fryer" nao deveria ter que redigitar
    que "nuevo", "usado" e "precintado" sao ruido, nem que 1 TB e 1024 GB sao o
    mesmo degrau. Ele acrescenta o que e especifico do produto dele.

    As colunas `sinonimos`, `ruido` e `acompanha` guardam JSON como TEXTO
    (`custom_profiles`, migracao 011): a diferenca com a OLX, que usa JSONB.
    `tokens`/`mapa_de_sinonimos` rodam de novo aqui, sobre o que a leitura do
    JSON devolveu, e essa segunda passada e o que cura o que ja esta gravado
    torto (com espaco) por uma escrita anterior a uma regra nova.
    """
    from app.products import generico as g

    vocab = Vocabulario(
        {**g._SINONIMOS, **mapa_de_sinonimos(_carga_dict(linha.sinonimos))},
        g._REGRAS,
        frozenset({*g._RUIDO, *tokens(_carga_lista(linha.ruido))}),
    )
    motor = Motor(
        prefixo=f"{linha.key}_",
        vocabulario=vocab,
        acompanha=frozenset({*g._ACOMPANHA, *tokens(_carga_lista(linha.acompanha))}),
    )
    return ProductProfile(
        key=linha.key,
        display_name=linha.display_name or linha.key,
        display_name_plural=linha.display_name_plural or "",
        noun=linha.noun or "produto",
        prompt_rules=linha.prompt_rules or g._PROMPT_RULES,
        extra_fields=g.PROFILE.extra_fields,
        build_keys=motor.build_keys,
        label=motor.label,
        corroborate=motor.corroborate,
        # Defeito, escopo e pontuacao sao conhecimento sobre ANUNCIO de produto
        # usado em espanhol, nao sobre o produto: valem igual para uma air
        # fryer e para um teclado, e reusa-los e o que impede cada perfil novo
        # de nascer sem as travas que custaram caro para ficar de pe.
        grave_defect_rx=g.PROFILE.grave_defect_rx,
        text_flags=g.PROFILE.text_flags,
        score_penalty=g.PROFILE.score_penalty,
        out_of_scope=g.PROFILE.out_of_scope,
        spec_props=(),
        # Sem catalogo fechado, a IA reinventa a grafia a cada lote e a chave
        # se fragmenta em silencio. Ver `afirma_chaves_conhecidas` em
        # app/products/base.py e `chaves_conhecidas` em app/ai/extract.py.
        afirma_chaves_conhecidas=True,
        ref_price_floor_eur=(
            linha.ref_price_floor_eur
            if linha.ref_price_floor_eur is not None
            else g.PROFILE.ref_price_floor_eur
        ),
        example_url=linha.example_url or "",
    )
