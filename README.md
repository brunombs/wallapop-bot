# Wallapop Bot: garimpo de oportunidades na Espanha

Bot que monitora buscas do Wallapop 24/7, salva os anúncios em SQLite,
analisa cada um com IA (score de oportunidade de compra para revenda) e
avisa no Telegram somente quando vale a pena. Dashboard web simples para
gerenciar tudo, sem login (feito para rodar atrás de Tailscale).

## Como funciona

1. Você cadastra uma busca colando a URL do site (es.wallapop.com/search?...).
2. Baseline: o bot percorre todas as páginas e salva tudo em silêncio
   (vira o histórico de preços para a mediana).
3. A cada 5 minutos ele olha os mais recentes e para ao encontrar
   anúncios conhecidos. Anúncio novo passa pela IA: mediana calculada do
   próprio banco, leitura da descrição em busca de defeitos e golpes,
   score de 0 a 100 confirmado por um segundo modelo quando promete.
4. Score acima do limiar da busca: alerta no grupo do Telegram daquela
   busca, com foto, preço vs mediana e defeitos encontrados.
   O alerta carrega uma linha sobre o **vendedor**: há quanto tempo a conta
   existe e quantas vendas ela concluiu. Conta com menos de 30 dias e nenhuma
   venda leva ⚠️ — o padrão de golpe mais comum no Wallapop. Por padrão o
   anúncio chega mesmo assim (suspeita não é prova); a caixa "calar vendedor
   suspeito", por busca, silencia esses anúncios quando você quiser. Vendedor
   suspeito também fica de fora da amostra da mediana, para o anúncio-isca não
   puxar a régua de preço para baixo. Essa consulta tem orçamento separado do
   detalhe do anúncio; se o Wallapop não responder, a mensagem informa
   explicitamente que não foi possível consultar, em vez de omitir a linha.
5. Uma vez por dia ele revisita tudo: registra quedas de preço (pode
   virar alerta), marca vendidos e faz backup do banco.

## Subir em 5 minutos (local)

    cp .env.example .env       # preencha GEMINI_API_KEY
    docker compose up -d --build
    open http://localhost:8000

Sem Docker (desenvolvimento):

    python3 -m venv .venv
    .venv/bin/pip install -r requirements-dev.txt
    .venv/bin/uvicorn app.api.main:app --port 8000

### Testes isolados

Execute toda a suíte local não-live em Python 3.12, sem credenciais e sem rede:

```bash
./scripts/test-docker.sh
```

Para um arquivo específico, acrescente o caminho, por exemplo
`./scripts/test-docker.sh tests/test_migrate.py -q`.

## Sua cidade

Na página Sistema, em "Centro regional", escolha a sua cidade (sem isso vale
Madrid). É dali que saem as distâncias dos avisos e o ponto das buscas locais.
Cada busca pode ter outra cidade, em "Avançado".

A lista de municípios fica em `app/data/municipios_es.csv`, gerada por
`scripts/gerar_municipios.py` a partir de dados do
[GeoNames](https://www.geonames.org/), licença
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## Telegram (uma vez só)

1. No @BotFather: /newbot, guarde o token.
2. Crie um grupo para ERROS e um grupo por assunto de alertas
   (ex: "Wallapop iPhones"). Adicione o bot em todos.
3. Descubra o chat id de cada grupo: mande uma mensagem qualquer no grupo
   e abra https://api.telegram.org/bot<TOKEN>/getUpdates no navegador;
   o id do grupo aparece em "chat":{"id":-100...}.
4. No dashboard, página Sistema: cole o token e o chat id do grupo de
   erros, salve e use "Enviar mensagem de teste".
5. Ao criar cada busca, informe o chat id do grupo que recebe os alertas
   daquela busca (buscas podem compartilhar grupo).

## Criar uma busca

1. No site do Wallapop, monte a busca com os filtros que quiser
   (palavras, preço mínimo e máximo, envio) e copie a URL inteira.
2. Dashboard, página Buscas: nome, URL, chat id, score mínimo (70 é um
   bom começo), intervalo e queda de preço. O bot valida na hora e conta
   os anúncios da primeira página.
3. A baseline começa no próximo ciclo (até 1 minuto). Nada é notificado
   durante a baseline.

## Deploy na VPS (Tailscale)

    git clone <seu-repo> && cd <pasta>
    cp .env.example .env   # preencha as chaves
    docker compose up -d --build

O compose publica a porta em 127.0.0.1. Para acessar pelo Tailscale, edite
o ports do docker-compose.yml para "IP_DO_TAILSCALE:8000:8000" (ip do
comando `tailscale ip -4`), ou mantenha 127.0.0.1 e rode
`tailscale serve 8000`. Nunca publique "0.0.0.0" numa VPS com IP público
sem um proxy com HTTPS na frente: a senha e o cookie iriam em claro.

## Login

No primeiro acesso o painel pede para criar a conta do dono, com um token
de instalação que sai no log (`docker compose logs bot`). É uma conta só.

- Esqueceu a senha: `docker compose exec bot python -m app.cli redefinir-senha`.
  Trocar a senha encerra as sessões abertas. A sessão dura 30 dias.
- `AUTH=off` no `.env` desliga o login (o painel mostra um aviso). Use só
  atrás de VPN ou em localhost.
- As chaves salvas no painel não voltam para o navegador (aparece só o final).
  No disco elas ficam em texto puro: trate a pasta `data/` (banco, backups e
  `secret_key`) como sensível.

## IA e cotas

- Chave gratuita do Gemini em aistudio.google.com/apikey. Use uma chave
  EXCLUSIVA deste projeto: cota é compartilhada por projeto, outro bot no
  mesmo projeto rouba a sua. (O Groq saiu em 25/11/2026.)
- GEMINI_ANALYZE_MODELS: modelos baratos que analisam tudo. Se todos
  falharem, o lote volta para a fila e é refeito no ciclo seguinte.
- Formato: modelo:req_por_dia:segundos_entre_chamadas[:raciocinio] (igual ao
  .env.example). Raciocínio é opcional: minimal, low, medium ou high. No
  painel, um modelo por linha.
- Lixo (para peças, conserto, só foto, quem quer comprar) e tela com
  problema são barrados por regra de texto (`app/lixo.py`, `app/tela.py`),
  sem IA. O juiz premium saiu em 11/2026.
- A página Sistema mostra o uso do dia e a fila pendente.

## Backup e restauração

- Automático: 1 por dia em data/backups (mantém 7), mais o botão na
  página Sistema.
- Restaurar: docker compose down, copie o arquivo de backup para
  data/wallapop.db, docker compose up -d.

## Operação

    docker compose logs -f          # ver o que está acontecendo
    docker compose up -d --build    # atualizar depois de um git pull
    .venv/bin/python -m pytest      # suite de testes
    .venv/bin/python -m pytest -m smoke   # valida a API real do Wallapop

Os tetos diários padrão são 5.000 páginas, 2.000 detalhes e **1.200 consultas
de vendedor**. Destas, 400 ficam reservadas para alertas novos: o preenchimento
do histórico só usa a sobra, para não deixar uma boa oportunidade sem retrato
do vendedor. O grupo de erros recebe avisos únicos ao atingir 80% e 100% dos
dois últimos. Um 403/429 do Wallapop também avisa imediatamente, reduz o ritmo
e não repete o alerta durante o mesmo episódio, mesmo que o container reinicie.

### Filas e recuperação de alertas

Quando um alerta precisa consultar o vendedor, ele percorre
`waiting_seller -> pending -> sending -> sent`: espera o retrato do vendedor,
fica pronto para envio, reserva o envio antes de falar com o Telegram e só
então é confirmado como enviado. A espera não passa de dois minutos; falha
temporária, conta removida e cota esgotada aparecem com um motivo claro na
mensagem.

Se o Telegram pode ter aceitado a mensagem, mas o bot não conseguiu gravar a
confirmação, a linha fica em `delivery_unknown`. Esse estado nunca é reenviado
automaticamente, porque duplicar um alerta é pior que pedir conferência. Na
página Sistema, revise o caso e escolha **Marcar como enviado** (não faz novo
envio) ou **Tentar enviar novamente** (volta a `pending` para uma tentativa
explícita).

Análises sem preço de referência não entram em repontuação contínua: depois de
uma tentativa, aguardam seis horas. Análises ainda sem nota e versões novas da
regra de score continuam tendo prioridade.

## Perguntas frequentes

- "Wallapop está bloqueando": o bot espera com backoff (5, 15, 60 min),
  reduz os tetos temporariamente e avisa uma vez no grupo de erros; ele se
  recupera sozinho e rearma o alerta quando o ritmo voltar a 100%.
- "Wallapop mudou o formato da API": alerta no grupo de erros; rode
  `.venv/bin/python -m pytest -m smoke` para ver o que mudou e ajuste
  app/wallapop/client.py.
- Fila de IA crescendo: cotas do dia esgotaram; ela processa sozinha
  quando renovar (meia-noite em Madri). Nada se perde.
- Se o worker travar por mais de 10 minutos, um watchdog interno encerra
  o processo e o restart always do Docker sobe o container de novo; o
  healthcheck do Docker mostra unhealthy no docker ps enquanto isso.
