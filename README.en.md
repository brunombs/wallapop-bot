[Español](README.md) · [Português](README.pt-BR.md) · **English**

# Wallapop Bot

An app that watches your Wallapop Spain searches, keeps the listings in its own database, scores each one as a buy-to-resell opportunity and messages you on Telegram only when it is worth a look. It runs on your computer or your own server, is configured from the browser and serves a single person. The panel and the alerts are available in Spanish, Portuguese and English.

> Independent project, not affiliated with Wallapop. Read the [legal notice](#legal-notice) before using it.

![First-run assistant](docs/imagens/asistente.gif)

| Searches | Scored listing |
|---|---|
| ![List of searches](docs/imagens/busquedas.png) | ![Listing detail](docs/imagens/anuncio.png) |

| Listings | System |
|---|---|
| ![List of listings](docs/imagens/anuncios.png) | ![System page](docs/imagens/sistema.png) |

## Installation

You need [Git](https://git-scm.com/) and [Docker](https://docs.docker.com/get-docker/) with Compose 2.24 or later.

```bash
git clone https://github.com/brunombs/wallapop-bot.git wallapop-bot
```

```bash
cd wallapop-bot
```

```bash
docker compose up -d
```

The first run takes a while because it builds the image. You do not have to edit any file. The panel is at <http://localhost:8000>, reachable only from that machine.

## First access

1. Get the installation token from the log, on the line `INSTALL TOKEN:`:

   ```bash
   docker compose logs bot
   ```

2. Open <http://localhost:8000> and create your account with that token. Until an account exists, every restart generates a new token: use the latest one.
3. The assistant has four steps, and any of them can be skipped:

| Step | What it asks for |
|---|---|
| Region | language and reference city (used for distances) |
| AI | a key from [Google AI Studio](https://aistudio.google.com/apikey) (Gemini has a free quota) |
| Telegram | the token of a bot made with [@BotFather](https://t.me/BotFather) and the group that receives alerts |
| Search | the address of a search made on es.wallapop.com, with its filters |

Without an AI key the bot collects listings but does not score them. Without Telegram, everything shows up in the panel.

## How it works

```mermaid
flowchart LR
    A[Search sweep] --> B[AI extracts<br>attributes]
    B --> C[Deterministic<br>score]
    C --> D{Alert<br>gate}
    D -->|passes| E[Telegram]
    D -->|does not| F[Stays in the panel]
```

- **Sweep.** The first read of a search stores everything silently: it becomes the price history. After that, new listings are checked every few minutes, and everything once a day to catch price drops and sales.
- **Extraction.** The AI model only reads the listing and returns data (model, storage, defects). It does not score it.
- **Score.** Computed by rules, comparing the price with the trimmed median of similar listings already in your database.
- **Gate.** No AI involved: it drops items sold for parts, photo-only listings, wanted ads, screen problems on iPhone, iPad, Watch and MacBook, and anything that breaks your rules (maximum price, distance).
- **Alert.** Sent to your Telegram group with photo, price against the reference, defects and seller details.

There are profiles for iPhone, iPad, MacBook, Apple Watch, Ray-Ban Meta and vehicles, plus a generic one for everything else.

Internally it is a single Python process: FastAPI and Jinja templates for the panel, a few threads for collection, AI and Telegram, and SQLite as the database.

## Configuration

Almost everything is set in the panel (**System** and each search) and stored in your database. The `.env` file is optional and holds infrastructure only: copy [`.env.example`](.env.example) to `.env` to change a default.

| Variable | Purpose | Default |
|---|---|---|
| `PORT` | panel port on your machine | `8000` |
| `TZ` | time zone | `Europe/Madrid` |
| `AUTH` | `off` disables the login (only behind a VPN or on localhost) | `on` |
| `SECRET_KEY` | signs the session cookie | generated in `data/secret_key` |
| `LOG_LEVEL` | log detail | `INFO` |
| `WALLAPOP_PROXY` | HTTP proxy for requests to Wallapop | empty |

After changing `.env`, run `docker compose up -d`.

The list of towns (`app/data/municipios_es.csv`) comes from [GeoNames](https://www.geonames.org/), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## Remote access (HTTPS)

The port listens on `127.0.0.1` only, and should stay that way: the bot speaks HTTP and ships no HTTPS. To reach it from a phone or another computer, put one of these in front of it:

- **Tailscale** (private network, the simplest): `tailscale serve --bg 8000`.
- **Caddy** (your own domain, automatic certificate):

  ```
  bot.example.com {
      reverse_proxy 127.0.0.1:8000
  }
  ```

- **Cloudflare Tunnel** (no open ports): create a tunnel whose public hostname points to `http://localhost:8000`.

Do not publish the port on `0.0.0.0` on a server with a public IP: the password and cookie would travel unencrypted.

## Updating and backups

Update (database migrations run automatically, after a backup):

```bash
git pull
```

```bash
docker compose up -d --build
```

Everything that is yours lives in `data/`: database, photos, backups and the session key. **Treat it as sensitive**, because the Gemini and Telegram keys are stored there unencrypted.

- The bot makes a daily backup in `data/backups` (keeps the last 3); there is also a button in **System**.
- To restore: `docker compose down`, copy the chosen file over `data/wallapop.db`, delete `data/wallapop.db-wal` and `data/wallapop.db-shm` if present, then `docker compose up -d`.
- On Linux the files in `data/` belong to `root`: you may need `sudo`.

## Troubleshooting

| Symptom | What it is and what to do |
|---|---|
| Wallapop answers 403 and no listing comes in | Common on datacenter servers: Wallapop blocks those IP addresses. Run the bot on a home connection or route its traffic through a proxy of yours with `WALLAPOP_PROXY`. |
| Block warning (403 or 429) | The bot pauses collection, waits longer each time and recovers on its own. Do not shorten the intervals. |
| Forgotten password | `docker compose exec bot python -m app.cli redefinir-senha` |
| No alerts arrive | Check the AI key, token and group in **System**. The first read of a search never alerts. |
| The AI queue keeps growing | The daily quota ran out. It is processed when the quota renews; nothing is lost. |
| The container shows `unhealthy` | Check `docker compose logs bot`. If the process stalls for more than 10 minutes it exits and Docker starts it again. |

## Contributing

Contributions are welcome: translations, new product profiles and fixes. Read [CONTRIBUTING.md](CONTRIBUTING.md); starter tasks are labelled `good first issue`.

## Legal notice

This project is not affiliated with, sponsored or endorsed by Wallapop. It uses an unofficial API that may change or stop working. Automated queries may breach the site's terms of use: read them and decide for yourself. **You use it at your own risk.** Respect the data of the people who post listings: it is for your own use, not for republishing.

## License

[MIT](LICENSE) © 2026 Bruno Barreto.
