"""Panel glossary: the tooltip text behind each "?" icon.

Templates call `dica("key")`. An unknown key raises KeyError so a typo fails
the tests instead of rendering an empty tooltip.
"""

from __future__ import annotations

from markupsafe import Markup

from app.i18n import N_, _, ngettext

DICAS: dict[str, str] = {
    # Searches
    "busca_estado": N_(
        "Ativa: o bot varre esta busca no intervalo configurado. "
        "Pausada: não varre nem alerta até você retomar."
    ),
    "ultima_varredura": N_(
        "Quando o bot olhou esta busca pela última vez "
        "(varredura incremental, a rápida, que lê só o topo "
        "da lista)."
    ),
    "baseline": N_(
        "A primeira leitura da busca: grava tudo o que já está à venda SEM "
        "alertar, para que só anúncios novos, publicados depois, virem alerta. "
        'Enquanto ela não termina, a busca aparece como "primeira leitura em '
        'andamento".'
    ),
    "refazer_baseline": N_(
        "Lê a busca inteira de novo, em silêncio, no próximo ciclo. Use quando "
        "a busca ficou muito tempo parada ou o que já estava à venda ficou "
        "desatualizado. Não apaga nada e não alerta o que já estava à venda."
    ),
    "papel": N_(
        "Alerta: avisa no Telegram. Só coleta preços: varre e alimenta o preço "
        "de comparação, mas nunca avisa. Avisar o que já estava à venda: alerta "
        "também o que a primeira leitura encontrar."
    ),
    "sensor": N_(
        "Busca que nunca avisa no Telegram. Serve para coletar preços de mais "
        "anúncios e deixar o preço de comparação (a mediana, o valor do meio) "
        "mais confiável para as buscas que alertam."
    ),
    "acervo": N_(
        "Normalmente o que já estava à venda quando a busca nasceu fica calado. "
        "Marcado, esses anúncios também são lidos pela IA e podem alertar. "
        "Ligar depois de a primeira leitura terminar não tem efeito sem refazer "
        "a primeira leitura."
    ),
    "perfil": N_(
        "O tipo de produto (iPhone, MacBook, genérico...). Define o que "
        "a IA extrai do anúncio (modelo, capacidade, estado) e como a "
        "variante é montada para comparar preços."
    ),
    "score_min": N_(
        "Nota mínima (0 a 100) para alertar. A nota mede o quanto o preço está "
        "abaixo do preço de comparação (o valor do meio dos anúncios iguais). "
        "Sem teto, só a nota decide."
    ),
    "teto": N_(
        "O máximo que você pagaria, em euros. Anúncio abaixo do teto "
        "alerta mesmo sem nota (vale desde o primeiro dia). Vazio = sem "
        "teto, só a nota decide. Preço abaixo de 10% do teto é "
        "tratado como simbólico e não alerta."
    ),
    "regras": N_(
        "Descartes e pontos aplicados ao anúncio desta busca (carro: "
        "importado, volante à direita, 3 portas, embreagem, ITV, km, "
        "distância). Só soma o que o anúncio afirma."
    ),
    "margem": N_(
        "Folga de negociação acima do teto, em %. Entre o teto e teto + margem "
        "o anúncio só alerta se estiver abaixo do preço de comparação. Só vale "
        "quando há teto."
    ),
    "busca_local": N_(
        "Além da busca normal (só anúncios com envio), procura também anúncios "
        "sem envio a até X km da sua cidade, para comprar em mãos. O mesmo "
        "anúncio avisa uma vez só."
    ),
    "raio": N_("Distância máxima, em km, a partir da cidade da busca."),
    "cidade": N_(
        "Município de onde se mede a distância. Na busca, vazio usa o do Sistema. "
        "Nomes repetidos levam a província entre parênteses."
    ),
    "intervalo": N_(
        "De quantos em quantos minutos o bot olha esta busca. Menor = "
        "alerta mais rápido, mas gasta mais páginas da cota diária."
    ),
    "queda": N_(
        "Queda mínima de preço, em %, para avisar de novo sobre um "
        "anúncio que já foi analisado ou alertado."
    ),
    "modelos": N_(
        "O Wallapop busca por texto: procurar iphone 12 pro já traz o 12 Pro e o "
        "12 Pro Max. Os botões só decidem quais modelos podem gerar alerta. "
        "Nenhum marcado = todos do tipo de produto."
    ),
    "vendedor_suspeito": N_(
        "Marcado (o padrão), cala anúncio de conta suspeita: "
        "menos de 7 dias, ou menos de 30 dias e nenhuma "
        "venda, contando a idade no dia do anúncio. "
        "Desmarcado, o alerta sai com o aviso de vendedor "
        "suspeito."
    ),
    "grupo": N_(
        "O chat do Telegram desta busca (o número -100... do grupo). "
        "Vazio = usa o fórum principal configurado em Sistema."
    ),
    "topico": N_(
        "O tópico do fórum onde os alertas desta busca caem. Vazio = "
        "herda o tópico global. 0 = raiz do grupo, fora de tópicos."
    ),
    "url_busca": N_(
        "Escreva o que procura (iphone 13 pro) ou cole o endereço de uma busca do "
        "es.wallapop.com. O endereço não muda depois: para outros filtros, "
        "arquive e crie de novo. O filtro de preço do endereço não vale na "
        "busca, e o máximo vira o teto sugerido."
    ),
    # Listings
    "score": N_(
        "Nota de 0 a 100: o quanto o preço está abaixo do preço de comparação "
        "(o valor do meio dos anúncios iguais). Desconto exagerado baixa a "
        "nota, porque costuma ser golpe ou defeito."
    ),
    "queda_preco": N_("O preço deste anúncio já mudou desde que o bot o viu pela primeira vez."),
    "referencia": N_(
        "O preço de comparação: o valor do meio (mediana) dos preços dos "
        "anúncios da mesma variante, que é a régua da nota. n = quantos "
        "anúncios entraram na conta."
    ),
    "variante": N_(
        "A chave que identifica o modelo exato (ex.: "
        "iphone_13_pro_128). Só anúncios da mesma variante são "
        "comparados entre si."
    ),
    "enviados": N_(
        "Alertas que o bot mandou no Telegram, do mais recente ao "
        "mais antigo. Comente os que acertaram ou erraram: alerta "
        "sem comentário conta como não revisado, nunca como acerto."
    ),
    "calados": N_(
        "Anúncios abaixo do teto (ou na banda) desta busca que o bot "
        "NÃO avisou, com o motivo. Marque 'devia ter avisado' quando "
        "o motivo estiver errado. Outro modelo (variante fora da "
        "lista) fica escondido até você pedir."
    ),
    "revisao": N_(
        "Resumo dos seus comentários por busca e por motivo, e o "
        "export em JSON para analisar fora do painel."
    ),
    # System
    "fila_ia": N_(
        "Anúncios esperando a IA analisar. Cresce quando a cota do dia "
        "acaba ou chegam muitos anúncios de uma vez."
    ),
    "falhas_ia": N_("Análises que deram erro em todas as tentativas e foram abandonadas."),
    "cota_vendedores": N_("Consultas ao perfil do vendedor feitas hoje / limite do dia."),
    "reserva_alertas": N_(
        "Parte da cota de vendedores guardada só para checar o "
        "vendedor de anúncios que vão virar alerta."
    ),
    "aguardando_vendedor": N_(
        "Alertas prontos, esperando a checagem do vendedor antes de sair no Telegram."
    ),
    "pendente_antigo": N_(
        "Há quanto tempo o alerta mais velho espera para ser enviado. Alto = algo travou o envio."
    ),
    "envios_incertos": N_(
        "O Telegram não confirmou se a mensagem chegou. O bot "
        "não reenvia sozinho, para não duplicar: você decide."
    ),
    "uso_ia": N_(
        "Chamadas de IA feitas hoje por modelo, contra o limite diário "
        "(requisições por dia). A cota do Gemini vira à meia-noite da "
        "Califórnia."
    ),
    "uso_resultado": N_(
        "O que as requisições de hoje renderam: quantas "
        "responderam (ok, com o tempo médio e o máximo) e por que as outras "
        "falharam. Tempo esgotado = o bot desistiu de esperar, mas "
        "o Google conta a requisição igual. A última falha mostra "
        "a mensagem do provedor."
    ),
    "uso_tokens": N_(
        "Tokens de hoje: entrada (o prompt) → saída (a resposta), e "
        "o raciocínio à parte. No nível gratuito o limite que aperta "
        "é o de requisições, não o de tokens."
    ),
    "cadeia": N_(
        "Lista de modelos de IA em ordem de preferência. Quando um esgota a "
        "cota ou falha, o bot passa para o próximo."
    ),
    "cadeia_analise": N_(
        "Modelos baratos que leem o anúncio e extraem os dados "
        "(modelo, estado, defeitos). Formato de cada linha: "
        "modelo:req_por_dia:segundos[:raciocinio]."
    ),
    "centro": N_("Sua cidade: vira o ponto (latitude e longitude) das buscas do Wallapop."),
    "origem": N_(
        "De onde vem o valor que vale agora: gravado pelo painel (no "
        "banco), do .env do servidor, ou o padrão escrito no código. O "
        "que foi gravado pelo painel vence o .env."
    ),
    "proxy_wallapop": N_(
        "Por onde saem as requisições ao Wallapop (API e fotos). "
        "Direta usa a internet deste servidor; com proxy, saem pela internet de outra "
        "máquina. Vem de WALLAPOP_PROXY e só muda ao reiniciar o bot."
    ),
    "token_bot": N_("A senha do bot do Telegram, criada no BotFather. Sem ela nada é enviado."),
    "chat_principal": N_(
        "O grupo (fórum) onde caem os alertas das buscas que não têm grupo próprio."
    ),
    "topico_global": N_(
        "Tópico do fórum principal usado por quem não escolheu "
        "tópico próprio. Vazio = raiz do grupo."
    ),
    "chat_ops": N_(
        "Grupo onde o bot avisa problemas dele mesmo: bloqueio do Wallapop, cota esgotada, erro."
    ),
    "topico_alarmes": N_("Tópico do chat de ops para avisos urgentes (erro, bloqueio)."),
    "topico_rotina": N_(
        "Tópico do chat de ops para avisos de rotina (faxina do banco, fila de IA)."
    ),
    "espaco": N_(
        "Limites do banco de dados: teto de tamanho, quando avisar, e "
        "por quantos dias guardar anúncios e dados brutos."
    ),
    "backups": N_(
        "Cópias do banco feitas pelo bot, na frequência que você escolher. Ficam só as mais recentes."
    ),
    "avisos_ops": N_("Os últimos avisos que o bot mandou (ou tentou mandar) ao chat de ops."),
    # Status
    "heartbeat": N_(
        "Há quanto tempo o worker (o laço que varre e analisa) deu "
        "sinal de vida. Passou de 10 min, o processo é reiniciado."
    ),
    "worker": N_("O processo que faz o trabalho: varre buscas, chama a IA e envia alertas."),
    "fila_telegram": N_("Alertas esperando para sair no Telegram."),
    "autofreio": N_(
        "Depois de bloqueios do Wallapop, o bot reduz sozinho as "
        "páginas por dia. 100% = sem redução. Ele volta aos poucos."
    ),
    "ultima_incremental": N_(
        "Última varredura rápida (só o topo da lista, para achar anúncios novos)."
    ),
    "ultima_completa": N_(
        "Última varredura completa (a lista inteira, uma vez "
        "por dia). É ela que descobre anúncios vendidos."
    ),
    "bloqueio": N_(
        "Se o Wallapop recusou a busca (erro 403). A busca pausa 5, "
        "15 ou 60 min conforme o nível; as outras seguem."
    ),
    "total_remoto": N_(
        "Quantos anúncios o Wallapop diz ter nesta busca (lido na "
        "última varredura completa). ? = ainda não sabe."
    ),
    "retomada": N_(
        "A varredura completa parou no meio (por limite) e continua de onde parou no próximo ciclo."
    ),
    "vazias_seguidas": N_(
        "Varreduras seguidas sem nenhum anúncio. Número alto = "
        "a busca pode estar quebrada (URL ou filtro)."
    ),
    "silencio": N_(
        "Anúncios que o bot viu e decidiu NÃO alertar, contados por "
        "motivo, para nada sumir sem explicação."
    ),
    "recusas": N_(
        "A IA disse que o anúncio não é o produto do perfil (acessório, outro modelo, peça)."
    ),
    "fora_catalogo": N_(
        "A IA reconheceu o tipo de produto, mas o modelo ou a capacidade não "
        "está na lista do perfil."
    ),
    "sem_chave": N_(
        "A IA reconheceu o produto mas não conseguiu identificar o modelo exato "
        "(variante). Sem variante não há preço de comparação, então não há "
        "nota."
    ),
    "banco": N_(
        "Tamanho do banco de dados contra o teto. Faixa: ok, atenção "
        "(passou do aviso) ou alerta (passou do teto, o bot faz faxina)."
    ),
    # Profiles
    "saude_perfil": N_(
        "Anúncios vistos: os das buscas do perfil. Lidos pela IA: os que "
        "passaram por ela. Modelo reconhecido: a IA identificou o modelo exato. "
        "Com preço de comparação: já dá para calcular a nota. Descartados pelo "
        "título: nem foram à IA. Mudo: leu muito e nunca reconheceu o modelo "
        "(perfil mal configurado)."
    ),
}


def dica(chave: str) -> Markup:
    """The "?" icon for `chave`.

    The "?" itself comes from CSS (`.dica::before`) so it stays out of the
    page text (copy, screen readers, tests).
    """
    texto = _(DICAS[chave])
    return Markup(
        '<span class="dica" tabindex="0" role="note" aria-label="{}" data-dica="{}"></span>'
    ).format(texto, texto)


def ha(quando) -> str:
    """Relative time such as 'ha 3 min'; None becomes 'nunca'."""
    from app.db import utcnow

    if quando is None:
        return _("nunca")
    segundos = max(0, int((utcnow() - quando).total_seconds()))
    if segundos < 60:
        return _("agora")
    if segundos < 3600:
        return _("há %(n)s min", n=segundos // 60)
    if segundos < 86400:
        return _("há %(n)s h", n=segundos // 3600)
    dias = segundos // 86400
    return ngettext("há %(num)s dia", "há %(num)s dias", dias)
