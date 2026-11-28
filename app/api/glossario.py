"""Glossario do painel: o texto de cada icone "?" (dica ao passar o mouse).

Fica num lugar so para que o mesmo termo tenha a mesma explicacao em todas as
paginas. O template chama `dica("chave")`; chave inexistente levanta KeyError
de proposito, para um erro de digitacao quebrar o teste e nao virar um "?"
vazio na tela.
"""
from __future__ import annotations

from markupsafe import Markup

DICAS: dict[str, str] = {
    # ------------------------------------------------------------ buscas
    "busca_estado": "Ativa: o bot varre esta busca no intervalo configurado. "
                    "Pausada: não varre nem alerta até você retomar.",
    "ultima_varredura": "Quando o bot olhou esta busca pela última vez "
                        "(varredura incremental, a rápida, que lê só o topo "
                        "da lista).",
    "baseline": "A primeira leitura completa da busca. Ela grava tudo o que "
                "já está à venda SEM alertar, para que só anúncios novos, "
                "publicados depois, virem alerta. Enquanto a baseline não "
                "termina, a busca aparece como \"baseline pendente\".",
    "refazer_baseline": "Lê a busca inteira de novo, em silêncio, no próximo "
                        "ciclo. Use quando a busca ficou muito tempo parada ou "
                        "o acervo ficou desatualizado. Não apaga nada e não "
                        "alerta o que já estava à venda.",
    "papel": "Alerta: avisa no Telegram. Sensor: varre e alimenta o preço de "
             "referência, mas nunca avisa. Acervo: alerta também o que a "
             "baseline encontrar.",
    "sensor": "Busca que nunca avisa no Telegram. Serve para coletar preços "
              "de mais anúncios e deixar a mediana (o preço de referência) "
              "mais confiável para as buscas que alertam.",
    "acervo": "Normalmente o que já estava à venda quando a busca nasceu fica "
              "calado. Marcado, esses anúncios também são analisados e podem "
              "alertar. Ligar depois de a primeira leitura terminar não tem "
              "efeito sem refazer baseline.",
    "perfil": "O tipo de produto (iPhone, MacBook, genérico...). Define o que "
              "a IA extrai do anúncio (modelo, capacidade, estado) e como a "
              "variante é montada para comparar preços.",
    "score_min": "Nota mínima (0 a 100) para alertar. A nota mede o quanto o "
                 "preço está abaixo da mediana de anúncios iguais. Sem teto, "
                 "só a nota decide.",
    "teto": "O máximo que você pagaria, em euros. Anúncio abaixo do teto "
            "alerta mesmo sem nota (vale desde o primeiro dia). Vazio = sem "
            "teto, só a nota decide. Preço abaixo de 10% do teto é "
            "tratado como simbólico e não alerta.",
    "regras": "Descartes e pontos aplicados ao anúncio desta busca (carro: "
              "importado, volante à direita, 3 portas, embreagem, ITV, km, "
              "distância). Só soma o que o anúncio afirma.",
    "margem": "Folga de negociação acima do teto, em %. Entre o teto e "
              "teto + margem o anúncio só alerta se estiver abaixo da mediana. "
              "Só vale quando há teto.",
    "busca_local": "Cria uma busca irmã só perto de casa, com ou sem envio. "
                   "O mesmo anúncio avisa uma vez só entre as duas.",
    "raio": "Distância máxima, em km, a partir do centro regional (Sistema).",
    "intervalo": "De quantos em quantos minutos o bot olha esta busca. Menor = "
                 "alerta mais rápido, mas gasta mais páginas da cota diária.",
    "queda": "Queda mínima de preço, em %, para avisar de novo sobre um "
             "anúncio que já foi analisado ou alertado.",
    "variantes": "Filtro de modelos aceitos, pela chave da variante. * é "
                 "curinga e ! exclui. Ex.: iphone_13_pro*, !*mini*. Vazio = "
                 "qualquer variante.",
    "vendedor_suspeito": "Marcado (o padrão), cala anúncio de conta suspeita: "
                         "menos de 7 dias, ou menos de 30 dias e nenhuma "
                         "venda, contando a idade no dia do anúncio. "
                         "Desmarcado, o alerta sai com o aviso de vendedor "
                         "suspeito.",
    "grupo": "O chat do Telegram desta busca (o número -100... do grupo). "
             "Vazio = usa o fórum principal configurado em Sistema.",
    "topico": "O tópico do fórum onde os alertas desta busca caem. Vazio = "
              "herda o tópico global. 0 = raiz do grupo, fora de tópicos.",
    "url_busca": "A URL da busca no es.wallapop.com, com os filtros (preço, "
                 "envio, palavras). Ela não muda depois: para outros filtros, "
                 "arquive e crie de novo.",
    # ---------------------------------------------------------- anuncios
    "score": "Nota de 0 a 100: o quanto o preço está abaixo da mediana de "
             "anúncios iguais. Desconto exagerado baixa a nota, porque costuma "
             "ser golpe ou defeito.",
    "nao_conf": "O juiz premium (modelo de IA melhor) ainda não confirmou este "
                "negócio, ou vetou.",
    "queda_preco": "O preço deste anúncio já mudou desde que o bot o viu pela "
                   "primeira vez.",
    "referencia": "A mediana de preço dos anúncios da mesma variante, que é a "
                  "régua da nota. n = quantos anúncios entraram na conta.",
    "variante": "A chave que identifica o modelo exato (ex.: "
                "iphone_13_pro_128). Só anúncios da mesma variante são "
                "comparados entre si.",
    "avaliacao_humana": "Seu veredito (boa ou ruim) sobre a análise da IA. "
                        "Não muda nada agora: serve para medir e calibrar a "
                        "nota depois.",
    "nao_avaliados": "Análises de produto que você ainda não marcou como boa "
                     "ou ruim.",
    "abaixo_corte": "Produtos que a IA analisou mas não passaram no filtro da "
                    "busca (nota, teto ou variante). Bom para ver se o corte "
                    "está perdendo negócios.",
    # ------------------------------------------------------------ sistema
    "fila_ia": "Anúncios esperando a IA analisar. Cresce quando a cota do dia "
               "acaba ou chegam muitos anúncios de uma vez.",
    "falhas_ia": "Análises que deram erro em todas as tentativas e foram "
                 "abandonadas.",
    "cota_vendedores": "Consultas ao perfil do vendedor feitas hoje / limite "
                       "do dia.",
    "reserva_alertas": "Parte da cota de vendedores guardada só para checar o "
                       "vendedor de anúncios que vão virar alerta.",
    "aguardando_vendedor": "Alertas prontos, esperando a checagem do vendedor "
                           "antes de sair no Telegram.",
    "pendente_antigo": "Há quanto tempo o alerta mais velho espera para ser "
                       "enviado. Alto = algo travou o envio.",
    "envios_incertos": "O Telegram não confirmou se a mensagem chegou. O bot "
                       "não reenvia sozinho, para não duplicar: você decide.",
    "uso_ia": "Chamadas de IA feitas hoje por modelo, contra o limite diário "
              "(requisições por dia). A cota do Gemini vira à meia-noite da "
              "Califórnia.",
    "uso_resultado": "O que as requisições de hoje renderam: quantas "
                     "responderam (ok, com o tempo médio e o máximo) e por que as outras "
                     "falharam. Tempo esgotado = o bot desistiu de esperar, mas "
                     "o Google conta a requisição igual. A última falha mostra "
                     "a mensagem do provedor.",
    "uso_tokens": "Tokens de hoje: entrada (o prompt) → saída (a resposta), e "
                  "o raciocínio à parte. No nível gratuito o limite que aperta "
                  "é o de requisições, não o de tokens.",
    "cadeia": "Lista de modelos em ordem de preferência. Quando um esgota a "
              "cota ou falha, o bot passa para o próximo.",
    "cadeia_analise": "Modelos baratos que leem o anúncio e extraem os dados "
                      "(modelo, estado, defeitos). Formato de cada linha: "
                      "modelo:req_por_dia:segundos[:raciocinio].",
    "cadeia_confirmacao": "O juiz premium: modelos melhores que dão a palavra "
                          "final antes de um alerta sair. Mesmo formato.",
    "centro": "Ponto de referência (latitude e longitude) usado nas buscas do "
              "Wallapop.",
    "origem": "De onde vem o valor que vale agora: gravado pelo painel (no "
              "banco), do .env do servidor, ou o padrão escrito no código. O "
              "que foi gravado pelo painel vence o .env.",
    "token_bot": "A senha do bot do Telegram, criada no BotFather. Sem ela "
                 "nada é enviado.",
    "chat_principal": "O grupo (fórum) onde caem os alertas das buscas que "
                      "não têm grupo próprio.",
    "topico_global": "Tópico do fórum principal usado por quem não escolheu "
                     "tópico próprio. Vazio = raiz do grupo.",
    "chat_ops": "Grupo onde o bot avisa problemas dele mesmo: bloqueio do "
                "Wallapop, cota esgotada, erro.",
    "topico_alarmes": "Tópico do chat de ops para avisos urgentes (erro, "
                      "bloqueio).",
    "topico_rotina": "Tópico do chat de ops para avisos de rotina (faxina do "
                     "banco, fila de IA).",
    "espaco": "Limites do banco de dados: teto de tamanho, quando avisar, e "
              "por quantos dias guardar anúncios e dados brutos.",
    "backups": "Cópias do banco feitas pelo bot. Ficam só as mais recentes.",
    "avisos_ops": "Os últimos avisos que o bot mandou (ou tentou mandar) ao "
                  "chat de ops.",
    # ------------------------------------------------------------- status
    "heartbeat": "Há quanto tempo o worker (o laço que varre e analisa) deu "
                 "sinal de vida. Passou de 10 min, o processo é reiniciado.",
    "worker": "O processo que faz o trabalho: varre buscas, chama a IA e "
              "envia alertas.",
    "fila_telegram": "Alertas esperando para sair no Telegram.",
    "autofreio": "Depois de bloqueios do Wallapop, o bot reduz sozinho as "
                 "páginas por dia. 100% = sem redução. Ele volta aos poucos.",
    "ultima_incremental": "Última varredura rápida (só o topo da lista, para "
                          "achar anúncios novos).",
    "ultima_completa": "Última varredura completa (a lista inteira, uma vez "
                       "por dia). É ela que descobre anúncios vendidos.",
    "bloqueio": "Se o Wallapop recusou a busca (erro 403). A busca pausa 5, "
                "15 ou 60 min conforme o nível; as outras seguem.",
    "total_remoto": "Quantos anúncios o Wallapop diz ter nesta busca (lido na "
                    "última varredura completa). ? = ainda não sabe.",
    "retomada": "A varredura completa parou no meio (por limite) e continua "
                "de onde parou no próximo ciclo.",
    "vazias_seguidas": "Varreduras seguidas sem nenhum anúncio. Número alto = "
                       "a busca pode estar quebrada (URL ou filtro).",
    "silencio": "Anúncios que o bot viu e decidiu NÃO alertar, contados por "
                "motivo, para nada sumir sem explicação.",
    "recusas": "A IA disse que o anúncio não é o produto do perfil (acessório, "
               "outro modelo, peça).",
    "fora_catalogo": "Produto reconhecido, mas com um valor (modelo, "
                     "capacidade) que o perfil não conhece.",
    "sem_chave": "A IA reconheceu o produto mas não conseguiu montar a "
                 "variante. Sem variante não há mediana, então não há nota.",
    "juiz": "Com juiz: o modelo premium confirmou antes de enviar. Sem juiz: "
            "saiu sem confirmação porque o juiz estava indisponível.",
    "vetos": "Vezes em que o juiz premium disse que não era bom negócio, por "
             "motivo.",
    "segunda_olhada": "Teste em modo sombra: nada muda nos alertas. Compara "
                      "os alertados que ela teria vetado com os que passaram. "
                      "olhada_perfil (preço 30% ou mais abaixo e conta nova ou sem "
                      "venda) é contado à parte e não entra em teria vetado. "
                      "Um motivo só vira veto com 40 casos medidos ou mais e "
                      "sumiço em 72 h pelo menos 20 pontos abaixo de passou.",
    "banco": "Tamanho do banco de dados contra o teto. Faixa: ok, atenção "
             "(passou do aviso) ou alerta (passou do teto, o bot faz faxina).",
    # ------------------------------------------------------------- perfis
    "saude_perfil": "Coletados: anúncios das buscas do perfil. Analisados: "
                    "passaram pela IA. Com chave: viraram variante. Com "
                    "referência: já têm mediana para dar nota. Cortados pelo "
                    "título: nem foram à IA. Mudo: analisou muito e nunca "
                    "montou chave (perfil mal configurado).",
}


def dica(chave: str) -> Markup:
    """O icone "?" com a explicacao de `chave` (KeyError se nao existir).

    O "?" vem do CSS (`.dica::before`), e nao do texto do elemento: assim o
    icone nao se mistura ao texto da pagina (copiar, leitor de tela, testes).
    """
    return Markup(
        '<span class="dica" tabindex="0" role="note" aria-label="{}" '
        'data-dica="{}"></span>').format(DICAS[chave], DICAS[chave])


def ha(quando) -> str:
    """'ha 3 min', 'ha 2 h', 'ha 4 dias'; None vira 'nunca'."""
    from app.db import utcnow

    if quando is None:
        return "nunca"
    segundos = max(0, int((utcnow() - quando).total_seconds()))
    if segundos < 60:
        return "agora"
    if segundos < 3600:
        return f"há {segundos // 60} min"
    if segundos < 86400:
        return f"há {segundos // 3600} h"
    return f"há {segundos // 86400} dias"
