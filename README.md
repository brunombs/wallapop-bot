**Español** · [Português](docs/README.pt-BR.md) · [English](docs/README.en.md)

# Wallapop Bot

Vigila tus búsquedas de Wallapop España, puntúa cada anuncio como oportunidad de compra para revender y te avisa por Telegram cuando merece la pena. Es para una sola persona, corre en tu máquina o en tu servidor y se configura desde el navegador. Panel y alertas en español, portugués e inglés.

> Proyecto independiente, sin vínculo con Wallapop. Lee el [aviso legal](#aviso-legal).

![Asistente de primer uso](docs/imagens/asistente.gif)

| Búsquedas | Anuncio con nota |
|---|---|
| ![Lista de búsquedas](docs/imagens/busquedas.png) | ![Detalle de un anuncio](docs/imagens/anuncio.png) |

| Anuncios | Sistema |
|---|---|
| ![Lista de anuncios](docs/imagens/anuncios.png) | ![Página Sistema](docs/imagens/sistema.png) |

## Instalación

Requiere Docker con Compose 2.24 o posterior.

```bash
git clone https://github.com/brunombs/wallapop-bot.git
cd wallapop-bot
docker compose up -d
```

El panel queda en <http://localhost:8000>.

## Primeros pasos

Al abrir el panel por primera vez, crea tu cuenta con el token que sale en el log (`docker compose logs bot | grep "INSTALL TOKEN"`; si reinicias antes de crearla, vale el último). Luego un asistente te lleva por cuatro pasos y cada uno se puede saltar y rehacer después en Sistema.

1. **Idioma y ciudad.** La ciudad es el punto desde el que se buscan los anuncios.
2. **IA.** Entra en [Google AI Studio](https://aistudio.google.com/apikey), crea una clave (la cuota gratuita de Gemini basta) y pégala. Con «Probar» se gasta una llamada. Sin clave el bot recoge anuncios pero no los puntúa, así que no llegan alertas.
3. **Telegram.**
   - Habla con [@BotFather](https://t.me/BotFather), envía `/newbot`, elige un nombre y copia el token que te da. Pégalo y pulsa «Probar».
   - Crea un grupo, añade a tu bot y escribe `/start` en el grupo. En el panel, «Detectar el chat» lo encuentra; «Enviar mensaje de prueba» confirma que llega.
   - Opcional: si activas los temas del grupo (Ajustes del grupo → Temas) y haces administrador al bot con permiso para gestionar temas, cada búsqueda tendrá su propio tema. Si no, todo cae en el chat general. Con los temas activados más tarde, cada búsqueda tiene un botón «Crear tema» al editarla.
   - Sin Telegram, todo queda en el panel.
4. **Primera búsqueda.** Escribe lo que buscas (`iphone 13 pro`) o pega la dirección de una búsqueda de es.wallapop.com. «Ver vista previa» muestra los primeros anuncios antes de crearla.

Después no pasa nada a la vista durante un rato: la primera lectura guarda todo lo que ya está en venta sin avisar, para que solo lo nuevo genere alertas. Cuando termina, los anuncios nuevos entran cada pocos minutos y, si la nota y el filtro lo permiten, el aviso llega a Telegram.

Para añadir otra búsqueda basta un campo: escribe lo que buscas o pega la dirección de una búsqueda de es.wallapop.com. El panel propone nombre, tipo de producto y modelos, y puedes corregirlo antes de crear. El filtro de precio de la dirección no se usa al recoger (falsearía el precio de comparación); su máximo queda como tope sugerido. Por ahora solo España.

## Cómo funciona

```mermaid
flowchart LR
    A[Barrido] --> B[IA extrae atributos]
    B --> C[Nota por reglas]
    C --> D{Filtro}
    D -->|pasa| E[Telegram]
    D -->|no pasa| F[Panel]
```

La primera lectura de una búsqueda no avisa: sirve de historial de precios. A partir de ahí entran los anuncios nuevos cada pocos minutos, y una vez al día se revisa todo para ver bajadas y ventas.

La IA solo extrae datos del anuncio (modelo, capacidad, estado, defectos, señales de estafa). La nota sale del código, comparando el precio con la mediana recortada de anuncios parecidos de tu propia base. Antes de avisar, un filtro determinista combina reglas de texto con esos atributos y los filtros configurados en cada búsqueda para descartar piezas, anuncios de solo foto, gente que busca comprar, pantallas dañadas en productos Apple, intentos de contacto fuera de la plataforma y lo que no cumple tus reglas de precio y distancia.

Hay perfiles para iPhone, iPad, MacBook, Apple Watch, Ray-Ban Meta y vehículos, y uno genérico. Por dentro es un único proceso Python con FastAPI, Jinja, varios hilos y SQLite.

## Configuración

Casi todo se ajusta en el panel y se guarda en la base de datos. El `.env` es opcional y solo cubre infraestructura (puerto, zona horaria, login, proxy); las variables están explicadas en [`.env.example`](.env.example).

La lista de municipios viene de [GeoNames](https://www.geonames.org/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).

## Acceso desde fuera

El panel escucha solo en `127.0.0.1` y no trae HTTPS. Para usarlo desde el móvil, pon algo delante: `tailscale serve --bg 8000`, un Caddy con `reverse_proxy 127.0.0.1:8000` o un Cloudflare Tunnel. No lo publiques en `0.0.0.0` en un servidor con IP pública.

## Actualizar y copias de seguridad

```bash
docker compose pull
docker compose up -d
```

Las migraciones se aplican solas al arrancar, con copia previa.

Todo está en `data/`, incluidas las claves de Gemini y Telegram sin cifrar, así que trátala como sensible. Hay una copia diaria en `data/backups` (se guardan 3, y en Sistema puedes cambiar la frecuencia y cuántas conservar) y un botón para hacerla al momento. Para restaurar, para el contenedor, copia el archivo elegido sobre `data/wallapop.db`, borra los `-wal` y `-shm` si existen y vuelve a arrancar.

## Problemas comunes

- **403 desde el primer barrido:** Wallapop bloquea muchas IP de centros de datos. Usa una conexión doméstica o un proxy con `WALLAPOP_PROXY`.
- **Avisos de bloqueo (403/429) de vez en cuando:** el bot pausa y vuelve solo. No bajes los intervalos.
- **No llegan alertas:** revisa IA y Telegram en Sistema. Recuerda que la primera lectura nunca avisa.
- **La cola de IA crece:** se agotó la cuota diaria; sigue cuando se renueva.
- **Contraseña olvidada:** `docker compose exec bot python -m app.cli redefinir-senha`.

Para desarrollar y correr los tests, mira [CONTRIBUTING](.github/CONTRIBUTING.md).

## Aviso legal

Sin afiliación con Wallapop. Usa una API no oficial que puede cambiar en cualquier momento, y automatizar consultas puede ir contra los términos del sitio: léelos y decide tú. Lo usas bajo tu cuenta y riesgo. Los datos de quien anuncia son para tu uso, no para republicarlos.

## Licencia

[MIT](LICENSE) © 2026 Bruno Barreto.
