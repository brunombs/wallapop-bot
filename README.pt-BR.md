[Español](README.md) · **Português** · [English](README.en.md)

# Wallapop Bot

Aplicação que monitora suas buscas no Wallapop Espanha, guarda os anúncios em um banco próprio, pontua cada um como oportunidade de compra para revenda e avisa no Telegram só quando vale a pena. Roda no seu computador ou em um servidor seu, é configurada pelo navegador e serve uma única pessoa. O painel e os avisos estão em espanhol, português e inglês.

> Projeto independente, sem vínculo com o Wallapop. Leia o [aviso legal](#aviso-legal) antes de usar.

![Assistente de primeiro uso](docs/imagens/asistente.gif)

| Buscas | Anúncio com nota |
|---|---|
| ![Lista de buscas](docs/imagens/busquedas.png) | ![Detalhe de um anúncio](docs/imagens/anuncio.png) |

| Anúncios | Sistema |
|---|---|
| ![Lista de anúncios](docs/imagens/anuncios.png) | ![Página Sistema](docs/imagens/sistema.png) |

## Instalação

Você precisa de [Git](https://git-scm.com/) e [Docker](https://docs.docker.com/get-docker/) com Compose 2.24 ou mais novo.

```bash
git clone https://github.com/brunombs/wallapop-bot.git wallapop-bot
```

```bash
cd wallapop-bot
```

```bash
docker compose up -d
```

A primeira vez demora um pouco porque constrói a imagem. Não é preciso editar nenhum arquivo. O painel fica em <http://localhost:8000>, acessível só da própria máquina.

## Primeiro acesso

1. Pegue o token de instalação no log, na linha `INSTALL TOKEN:`:

   ```bash
   docker compose logs bot
   ```

2. Abra <http://localhost:8000> e crie sua conta com esse token. Enquanto não houver conta, cada reinício gera um token novo: use o último.
3. O assistente tem quatro passos, e qualquer um pode ser pulado:

| Passo | O que pede |
|---|---|
| Região | idioma e cidade de referência (para as distâncias) |
| IA | uma chave do [Google AI Studio](https://aistudio.google.com/apikey) (o Gemini tem cota gratuita) |
| Telegram | o token de um bot criado no [@BotFather](https://t.me/BotFather) e o grupo que recebe os avisos |
| Busca | o endereço de uma busca feita em es.wallapop.com, com os filtros |

Sem chave de IA o bot coleta os anúncios, mas não dá nota. Sem Telegram, tudo aparece no painel.

## Como funciona

```mermaid
flowchart LR
    A[Varredura da busca] --> B[A IA extrai<br>atributos]
    B --> C[Nota<br>determinística]
    C --> D{Portão<br>de avisos}
    D -->|passa| E[Telegram]
    D -->|não passa| F[Fica no painel]
```

- **Varredura.** A primeira leitura de uma busca salva tudo sem avisar: é o histórico de preços. Depois os anúncios novos são conferidos a cada poucos minutos, e uma vez por dia tudo, para achar quedas e vendidos.
- **Extração.** O modelo de IA só lê o anúncio e devolve dados (modelo, capacidade, defeitos). Ele não dá a nota.
- **Nota.** É calculada por regras, comparando o preço com a mediana aparada dos anúncios parecidos que já estão no seu banco.
- **Portão.** Sem IA: descarta venda para peças, anúncio só de foto, quem quer comprar, tela com problema em iPhone, iPad, Watch e MacBook, e o que não cumpre suas regras (preço máximo, distância).
- **Aviso.** No seu grupo do Telegram, com foto, preço contra a referência, defeitos e dados do vendedor.

Há perfis para iPhone, iPad, MacBook, Apple Watch, Ray-Ban Meta e veículos, e um genérico para o resto.

Por dentro é um único processo em Python: FastAPI e templates Jinja no painel, algumas threads para a coleta, a IA e o Telegram, e SQLite como banco.

## Configuração

Quase tudo é configurado no painel (**Sistema** e cada busca) e fica no seu banco. O arquivo `.env` é opcional e só tem infraestrutura: copie [`.env.example`](.env.example) para `.env` se quiser mudar algo.

| Variável | Para quê | Padrão |
|---|---|---|
| `PORT` | porta do painel na sua máquina | `8000` |
| `TZ` | fuso horário | `Europe/Madrid` |
| `AUTH` | `off` desliga o login (só atrás de VPN ou em localhost) | `on` |
| `SECRET_KEY` | assina o cookie de sessão | gerada em `data/secret_key` |
| `LOG_LEVEL` | detalhe do log | `INFO` |
| `WALLAPOP_PROXY` | proxy HTTP para as requisições ao Wallapop | vazio |

Depois de mudar o `.env`, rode `docker compose up -d`.

A lista de municípios (`app/data/municipios_es.csv`) vem do [GeoNames](https://www.geonames.org/), licença [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## Acesso de fora (HTTPS)

A porta só escuta em `127.0.0.1`, e deve continuar assim: o bot fala HTTP e não traz HTTPS. Para entrar pelo celular ou de outra máquina, coloque na frente uma destas opções:

- **Tailscale** (rede privada, a mais simples): `tailscale serve --bg 8000`.
- **Caddy** (domínio próprio, certificado automático):

  ```
  bot.example.com {
      reverse_proxy 127.0.0.1:8000
  }
  ```

- **Cloudflare Tunnel** (sem abrir portas): crie um túnel cujo nome público aponte para `http://localhost:8000`.

Não publique a porta em `0.0.0.0` num servidor com IP público: a senha e o cookie iriam sem criptografia.

## Atualização e backup

Atualizar (as migrações do banco rodam sozinhas, com um backup antes):

```bash
git pull
```

```bash
docker compose up -d --build
```

Tudo o que é seu está na pasta `data/`: banco, fotos, backups e a chave de sessão. **É informação sensível**, porque as chaves do Gemini e do Telegram ficam ali sem criptografia.

- O bot faz um backup por dia em `data/backups` (guarda os 3 últimos); há também um botão em **Sistema**.
- Para restaurar: `docker compose down`, copie o arquivo escolhido por cima de `data/wallapop.db`, apague `data/wallapop.db-wal` e `data/wallapop.db-shm` se existirem, e `docker compose up -d`.
- No Linux os arquivos de `data/` são do `root`: pode ser preciso usar `sudo`.

## Solução de problemas

| Sintoma | O que é e o que fazer |
|---|---|
| Wallapop responde 403 e não entra anúncio nenhum | Comum em servidores de datacenter: o Wallapop bloqueia esses IPs. Rode o bot numa conexão residencial ou mande o tráfego dele por um proxy seu com `WALLAPOP_PROXY`. |
| Aviso de bloqueio (403 ou 429) | O bot pausa a coleta, espera cada vez mais e volta sozinho. Não diminua os intervalos. |
| Senha esquecida | `docker compose exec bot python -m app.cli redefinir-senha` |
| Não chegam avisos | Confira em **Sistema** a chave de IA, o token e o grupo. A primeira leitura de uma busca nunca avisa. |
| A fila de IA cresce | A cota do dia acabou. Ela é processada quando a cota renova; nada se perde. |
| O contêiner aparece como `unhealthy` | Veja `docker compose logs bot`. Se o processo travar por mais de 10 minutos, ele se encerra e o Docker o sobe de novo. |

## Contribuir

Contribuições são bem-vindas: traduções, perfis de produto novos e correções. Leia o [CONTRIBUTING.md](CONTRIBUTING.md) (em espanhol e inglês); as tarefas para começar têm a etiqueta `good first issue`.

## Aviso legal

Este projeto não é afiliado, patrocinado nem aprovado pelo Wallapop. Ele usa uma API não oficial, que pode mudar ou parar de funcionar. Automatizar consultas pode contrariar os termos de uso do site: leia e decida. **O uso é por sua conta e risco.** Respeite os dados de quem anuncia: são para o seu uso, não para republicar.

## Licença

[MIT](LICENSE) © 2026 Bruno Barreto.
