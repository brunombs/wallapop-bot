[Español](../README.md) · **Português** · [English](README.en.md)

# Wallapop Bot

Acompanha suas buscas do Wallapop Espanha, dá uma nota a cada anúncio como oportunidade de compra para revenda e avisa no Telegram quando vale a pena. É para uma pessoa só, roda no seu computador ou servidor e se configura pelo navegador. Painel e alertas em espanhol, português e inglês.

> Projeto independente, sem vínculo com o Wallapop. Leia o [aviso legal](#aviso-legal).

![Assistente de primeiro uso](imagens/asistente.gif)

| Buscas | Anúncio com nota |
|---|---|
| ![Lista de buscas](imagens/busquedas.png) | ![Detalhe de um anúncio](imagens/anuncio.png) |

| Anúncios | Sistema |
|---|---|
| ![Lista de anúncios](imagens/anuncios.png) | ![Página Sistema](imagens/sistema.png) |

## Instalação

Precisa de Docker com Compose 2.24 ou mais novo.

```bash
git clone https://github.com/brunombs/wallapop-bot.git
cd wallapop-bot
docker compose up -d
```

O painel fica em <http://localhost:8000>.

## Primeiros passos

Ao abrir o painel pela primeira vez, crie sua conta com o token que aparece no log (`docker compose logs bot | grep "INSTALL TOKEN"`; se reiniciar antes de criar, vale o último). Depois um assistente leva você por quatro passos, e cada um pode ser pulado e refeito depois em Sistema.

1. **Idioma e cidade.** A cidade é o ponto de onde os anúncios são buscados.
2. **IA.** Entre no [Google AI Studio](https://aistudio.google.com/apikey), crie uma chave (a cota grátis do Gemini basta) e cole. O botão «Testar» gasta uma chamada. Sem chave o bot coleta anúncios mas não dá nota, então não chega alerta.
3. **Telegram.**
   - Fale com o [@BotFather](https://t.me/BotFather), mande `/newbot`, escolha um nome e copie o token que ele dá. Cole e clique em «Testar».
   - Crie um grupo, adicione o seu bot e escreva `/start` no grupo. No painel, «Detectar o chat» acha o grupo; «Enviar mensagem de teste» confirma que chega.
   - Opcional: se ativar os tópicos do grupo (Configurações do grupo → Tópicos) e tornar o bot administrador com permissão de gerenciar tópicos, cada busca ganha um tópico próprio. Sem isso, tudo cai no chat geral. Se ativar os tópicos depois, cada busca tem um botão «Criar tópico» ao editá-la.
   - Sem Telegram, tudo fica no painel.
4. **Primeira busca.** Escreva o que procura (`iphone 13 pro`) ou cole o endereço de uma busca do es.wallapop.com. «Ver a prévia» mostra os primeiros anúncios antes de criar.

Depois, nada aparece por um tempo: a primeira leitura guarda tudo o que já está à venda sem avisar, para que só o novo gere alerta. Quando ela termina, os anúncios novos entram a cada poucos minutos e, se a nota e o filtro permitirem, o aviso chega no Telegram.

Para adicionar outra busca basta um campo: escreva o que você procura ou cole o endereço de uma busca do es.wallapop.com. O painel sugere nome, tipo de produto e modelos, e você corrige antes de criar. O filtro de preço do endereço não vale na coleta (distorceria o preço de comparação); o máximo dele vira o teto sugerido. Por enquanto só Espanha.

## Como funciona

```mermaid
flowchart LR
    A[Varredura] --> B[IA extrai atributos]
    B --> C[Nota por regras]
    C --> D{Filtro}
    D -->|passa| E[Telegram]
    D -->|não passa| F[Painel]
```

A primeira leitura de uma busca não avisa: ela vira o histórico de preços. Daí em diante os anúncios novos entram a cada poucos minutos, e uma vez por dia o bot relê tudo para pegar baixas de preço e vendas.

A IA só extrai dados do anúncio (modelo, capacidade, estado, defeitos, sinais de golpe). A nota é calculada no código, comparando o preço com a mediana aparada de anúncios parecidos da sua própria base. Antes de avisar, um filtro determinístico combina regras de texto com esses atributos e os filtros configurados em cada busca para descartar peças, anúncios só de foto, quem quer comprar, telas com defeito em produtos Apple, contato fora da plataforma e o que foge das suas regras de preço e distância.

Há perfis para iPhone, iPad, MacBook, Apple Watch, Ray-Ban Meta e veículos, além de um genérico. Por dentro é um único processo Python com FastAPI, Jinja, algumas threads e SQLite.

## Configuração

Quase tudo se ajusta no painel e fica salvo no banco. O `.env` é opcional e só trata de infraestrutura (porta, fuso, login, proxy); as variáveis estão explicadas no [`.env.example`](../.env.example).

A lista de municípios vem do [GeoNames](https://www.geonames.org/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).

## Acesso de fora

O painel só escuta em `127.0.0.1` e não tem HTTPS. Para usar no celular, coloque algo na frente: `tailscale serve --bg 8000`, um Caddy com `reverse_proxy 127.0.0.1:8000` ou um Cloudflare Tunnel. Não publique em `0.0.0.0` num servidor com IP público.

## Atualizar e backup

```bash
docker compose pull
docker compose up -d
```

As migrações rodam sozinhas no boot, com backup antes.

Tudo fica em `data/`, inclusive as chaves do Gemini e do Telegram sem criptografia, então trate a pasta como sensível. Há um backup diário em `data/backups` (ficam os 3 últimos; em Sistema dá para mudar a frequência e quantos guardar) e um botão para fazer na hora. Para restaurar, pare o contêiner, copie o arquivo escolhido sobre `data/wallapop.db`, apague os `-wal` e `-shm` se existirem e suba de novo.

## Problemas comuns

- **403 já na primeira varredura:** o Wallapop bloqueia muitos IPs de data center. Use uma conexão doméstica ou um proxy em `WALLAPOP_PROXY`.
- **Avisos de bloqueio (403/429) de vez em quando:** o bot pausa e volta sozinho. Não diminua os intervalos.
- **Os alertas não chegam:** confira IA e Telegram em Sistema. A primeira leitura de uma busca nunca avisa.
- **A fila de IA cresce:** acabou a cota do dia; ela continua quando renovar.
- **Esqueci a senha:** `docker compose exec bot python -m app.cli redefinir-senha`.

Para desenvolver e rodar os testes, veja o [CONTRIBUTING](../.github/CONTRIBUTING.md) (em espanhol e inglês).

## Aviso legal

Sem afiliação com o Wallapop. Usa uma API não oficial que pode mudar a qualquer momento, e automatizar consultas pode ir contra os termos do site: leia e decida. O uso é por sua conta e risco. Os dados de quem anuncia são para seu uso, não para republicar.

## Licença

[MIT](../LICENSE) © 2026 Bruno Barreto.
