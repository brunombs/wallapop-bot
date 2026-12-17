[Español](../README.md) · [Português](README.pt-BR.md) · **English**

# Wallapop Bot

Watches your Wallapop Spain searches, scores each listing as a buy-to-resell opportunity and pings you on Telegram when one is worth it. It is for a single person, runs on your machine or server and is set up from the browser. Panel and alerts in Spanish, Portuguese and English.

> Independent project, not affiliated with Wallapop. Read the [disclaimer](#disclaimer).

![First-run assistant](imagens/asistente.gif)

| Searches | Scored listing |
|---|---|
| ![List of searches](imagens/busquedas.png) | ![Listing detail](imagens/anuncio.png) |

| Listings | System |
|---|---|
| ![List of listings](imagens/anuncios.png) | ![System page](imagens/sistema.png) |

## Install

Needs Docker with Compose 2.24 or later.

```bash
git clone https://github.com/brunombs/wallapop-bot.git
cd wallapop-bot
docker compose up -d
```

The panel is at <http://localhost:8000>.

## Getting started

The first time you open the panel, create your account with the token in the log (`docker compose logs bot | grep "INSTALL TOKEN"`; if you restart before creating it, use the latest). An assistant then walks you through four steps, and each one can be skipped and redone later in System.

1. **Language and city.** The city is the point the listings are searched from.
2. **AI.** Go to [Google AI Studio](https://aistudio.google.com/apikey), create a key (Gemini's free tier is enough) and paste it. "Test" spends one call. Without a key the bot collects listings but does not score them, so no alerts arrive.
3. **Telegram.**
   - Talk to [@BotFather](https://t.me/BotFather), send `/newbot`, pick a name and copy the token it gives you. Paste it and click "Test".
   - Create a group, add your bot and write `/start` in the group. In the panel, "Detect chat" finds it; "Send test message" confirms it arrives.
   - Optional: if you turn on topics in the group (group settings → Topics) and make the bot an admin with the right to manage topics, each search gets its own topic. Otherwise everything goes to the general chat. If you turn topics on later, each search has a "Create topic" button when you edit it.
   - Without Telegram, everything stays in the panel.
4. **First search.** Type what you are looking for (`iphone 13 pro`) or paste the address of a search on es.wallapop.com. "Preview" shows the first listings before you create it.

Then nothing shows for a while: the first read saves everything already for sale without alerting, so only what is new triggers alerts. Once it finishes, new listings come in every few minutes and, if the score and filter allow it, the alert reaches Telegram.

Adding another search takes one field: type what you are looking for or paste the address of a search on es.wallapop.com. The panel suggests a name, product type and models, and you can correct them before creating. The price filter in the address is not used when collecting (it would skew the comparison price); its maximum becomes the suggested cap. Spain only for now.

## How it works

```mermaid
flowchart LR
    A[Sweep] --> B[AI extracts attributes]
    B --> C[Rule-based score]
    C --> D{Filter}
    D -->|passes| E[Telegram]
    D -->|fails| F[Panel]
```

The first read of a search sends no alerts: it becomes the price history. After that, new listings come in every few minutes, and once a day the bot rereads everything to catch price drops and sales.

The AI only pulls data out of the listing (model, storage, condition, defects, scam signals). The score is computed in code, comparing the price with the trimmed median of similar listings in your own database. Before alerting, a deterministic gate combines text rules with those extracted attributes and each search's filters to drop parts-only sales, photo-only listings, buy requests, damaged screens on Apple products, off-platform contact attempts and anything outside your price and distance rules.

There are profiles for iPhone, iPad, MacBook, Apple Watch, Ray-Ban Meta and vehicles, plus a generic one. Under the hood it is one Python process with FastAPI, Jinja, a few threads and SQLite.

## Configuration

Almost everything is set in the panel and stored in the database. The `.env` file is optional and only covers infrastructure (port, time zone, login, proxy); the variables are explained in [`.env.example`](../.env.example).

The list of Spanish towns comes from [GeoNames](https://www.geonames.org/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).

## Remote access

The panel listens on `127.0.0.1` only and has no HTTPS. To use it from your phone, put something in front: `tailscale serve --bg 8000`, Caddy with `reverse_proxy 127.0.0.1:8000`, or a Cloudflare Tunnel. Do not publish it on `0.0.0.0` on a server with a public IP.

## Updates and backups

```bash
docker compose pull
docker compose up -d
```

Migrations run on startup, after a backup.

Everything lives in `data/`, including the Gemini and Telegram keys in plain text, so treat it as sensitive. There is a daily backup in `data/backups` (the last 3 are kept; under System you can change how often it runs and how many to keep) and a button to make one on demand. To restore, stop the container, copy the chosen file over `data/wallapop.db`, delete the `-wal` and `-shm` files if present and start it again.

## Troubleshooting

- **403 from the first sweep:** Wallapop blocks many data center IPs. Run it on a home connection or through a proxy set in `WALLAPOP_PROXY`.
- **Occasional block warnings (403/429):** the bot pauses and resumes on its own. Do not shorten the intervals.
- **No alerts arrive:** check AI and Telegram under System. The first read of a search never alerts.
- **The AI queue keeps growing:** the daily quota ran out; it resumes when it resets.
- **Forgot the password:** `docker compose exec bot python -m app.cli redefinir-senha`.

To develop and run the tests, see [CONTRIBUTING](../.github/CONTRIBUTING.md).

## Disclaimer

Not affiliated with Wallapop. It uses an unofficial API that can change at any time, and automated queries may go against the site's terms: read them and decide for yourself. Use it on your own account and at your own risk. Sellers' data is for your use, not for republishing.

## License

[MIT](../LICENSE) © 2026 Bruno Barreto.
