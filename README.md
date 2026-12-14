**Español** · [Português](README.pt-BR.md) · [English](README.en.md)

# Wallapop Bot

Aplicación que vigila tus búsquedas de Wallapop España, guarda los anuncios en una base de datos propia, puntúa cada uno como oportunidad de compra para revender y te avisa por Telegram solo cuando merece la pena. Se instala en tu ordenador o en un servidor tuyo, se configura desde el navegador y es para una sola persona. El panel y las alertas están en español, portugués e inglés.

> Proyecto independiente, sin vínculo con Wallapop. Lee el [aviso legal](#aviso-legal) antes de usarlo.

![Asistente de primer uso](docs/imagens/asistente.gif)

| Búsquedas | Anuncio con nota |
|---|---|
| ![Lista de búsquedas](docs/imagens/busquedas.png) | ![Detalle de un anuncio](docs/imagens/anuncio.png) |

| Anuncios | Sistema |
|---|---|
| ![Lista de anuncios](docs/imagens/anuncios.png) | ![Página Sistema](docs/imagens/sistema.png) |

## Instalación

Necesitas [Git](https://git-scm.com/) y [Docker](https://docs.docker.com/get-docker/) con Compose 2.24 o posterior.

```bash
git clone https://github.com/brunombs/wallapop-bot.git wallapop-bot
```

```bash
cd wallapop-bot
```

```bash
docker compose up -d
```

La primera vez tarda un poco porque construye la imagen. No hace falta editar ningún archivo. El panel queda en <http://localhost:8000>, accesible solo desde la propia máquina.

## Primer acceso

1. Mira el token de instalación en el log, en la línea `INSTALL TOKEN:`:

   ```bash
   docker compose logs bot
   ```

2. Abre <http://localhost:8000> y crea tu cuenta con ese token. Mientras no haya cuenta, cada reinicio genera un token nuevo: usa el último.
3. El asistente te lleva por cuatro pasos, y cualquiera se puede saltar:

| Paso | Qué pide |
|---|---|
| Región | idioma y ciudad de referencia (para las distancias) |
| IA | una clave de [Google AI Studio](https://aistudio.google.com/apikey) (Gemini tiene cuota gratuita) |
| Telegram | el token de un bot creado con [@BotFather](https://t.me/BotFather) y el grupo donde llegan las alertas |
| Búsqueda | la dirección de una búsqueda hecha en es.wallapop.com, con sus filtros |

Sin clave de IA el bot recoge anuncios pero no los puntúa. Sin Telegram, todo se ve en el panel.

## Cómo funciona

```mermaid
flowchart LR
    A[Barrido de la búsqueda] --> B[La IA extrae<br>atributos]
    B --> C[Nota<br>determinista]
    C --> D{Filtro<br>de avisos}
    D -->|pasa| E[Telegram]
    D -->|no pasa| F[Queda en el panel]
```

- **Barrido.** La primera lectura de una búsqueda guarda todo sin avisar: es el historial de precios. Después se revisan los anuncios nuevos cada pocos minutos, y una vez al día todo, para detectar bajadas y ventas.
- **Extracción.** El modelo de IA solo lee el anuncio y devuelve datos (modelo, capacidad, defectos). No pone la nota.
- **Nota.** Se calcula con reglas, comparando el precio con la mediana recortada de los anuncios parecidos que ya están en tu base de datos.
- **Filtro.** Sin IA: descarta lo que se vende para piezas, los anuncios de solo foto, quien busca comprar, pantallas con problemas en iPhone, iPad, Watch y MacBook, y lo que no cumple tus reglas (precio máximo, distancia).
- **Aviso.** A tu grupo de Telegram, con foto, precio frente a la referencia, defectos y datos del vendedor.

Hay perfiles para iPhone, iPad, MacBook, Apple Watch, Ray-Ban Meta y vehículos, y uno genérico para el resto.

Por dentro es un solo proceso en Python: FastAPI y plantillas Jinja para el panel, varios hilos para la recogida, la IA y Telegram, y SQLite como base de datos.

## Configuración

Casi todo se configura en el panel (**Sistema** y cada búsqueda) y se guarda en tu base de datos. El archivo `.env` es opcional y solo tiene infraestructura: copia [`.env.example`](.env.example) a `.env` si quieres cambiar algo.

| Variable | Para qué | Por defecto |
|---|---|---|
| `PORT` | puerto del panel en tu máquina | `8000` |
| `TZ` | zona horaria | `Europe/Madrid` |
| `AUTH` | `off` quita el inicio de sesión (solo tras una VPN o en localhost) | `on` |
| `SECRET_KEY` | firma la cookie de sesión | se genera en `data/secret_key` |
| `LOG_LEVEL` | detalle del log | `INFO` |
| `WALLAPOP_PROXY` | proxy HTTP para las peticiones a Wallapop | vacío |

Tras cambiar `.env`, ejecuta `docker compose up -d`.

La lista de municipios (`app/data/municipios_es.csv`) sale de [GeoNames](https://www.geonames.org/), con licencia [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## Acceso desde fuera (HTTPS)

El puerto solo escucha en `127.0.0.1`, y así debe seguir: el bot habla HTTP y no trae HTTPS. Para entrar desde el móvil u otro equipo, pon delante una de estas opciones:

- **Tailscale** (red privada, la más sencilla): `tailscale serve --bg 8000`.
- **Caddy** (dominio propio, certificado automático):

  ```
  bot.example.com {
      reverse_proxy 127.0.0.1:8000
  }
  ```

- **Cloudflare Tunnel** (sin abrir puertos): crea un túnel cuyo nombre público apunte a `http://localhost:8000`.

No publiques el puerto en `0.0.0.0` en un servidor con IP pública: la contraseña y la cookie viajarían sin cifrar.

## Actualizar y hacer copias de seguridad

Actualizar (las migraciones de la base de datos se aplican solas, con una copia previa):

```bash
git pull
```

```bash
docker compose up -d --build
```

Todo lo tuyo está en la carpeta `data/`: base de datos, fotos, copias y la clave de sesión. **Es información sensible**, porque las claves de Gemini y Telegram se guardan ahí sin cifrar.

- El bot hace una copia diaria en `data/backups` (conserva las últimas 3); también hay un botón en **Sistema**.
- Para restaurar: `docker compose down`, copia el archivo elegido sobre `data/wallapop.db`, borra `data/wallapop.db-wal` y `data/wallapop.db-shm` si existen, y `docker compose up -d`.
- En Linux los archivos de `data/` pertenecen a `root`: puede que necesites `sudo`.

## Solución de problemas

| Síntoma | Qué pasa y qué hacer |
|---|---|
| Wallapop responde 403 y no entra ningún anuncio | Suele pasar en servidores de centros de datos: Wallapop bloquea sus direcciones IP. Ejecuta el bot en una conexión doméstica o envía su tráfico por un proxy tuyo con `WALLAPOP_PROXY`. |
| Aviso de bloqueo (403 o 429) | El bot pausa la recogida, espera cada vez más y vuelve solo. No reduzcas los intervalos. |
| Contraseña olvidada | `docker compose exec bot python -m app.cli redefinir-senha` |
| No llegan alertas | Revisa en **Sistema** la clave de IA, el token y el grupo. La primera lectura de una búsqueda nunca avisa. |
| La cola de IA crece | Se acabó la cuota diaria. Se procesa sola cuando se renueva; no se pierde nada. |
| El contenedor sale como `unhealthy` | Mira `docker compose logs bot`. Si el proceso se atasca más de 10 minutos, se cierra y Docker lo vuelve a arrancar. |

## Contribuir

Las contribuciones son bienvenidas: traducciones, perfiles de producto nuevos y correcciones. Lee [CONTRIBUTING.md](CONTRIBUTING.md); las tareas para empezar llevan la etiqueta `good first issue`.

## Aviso legal

Este proyecto no está afiliado, patrocinado ni aprobado por Wallapop. Usa una API no oficial que puede cambiar o dejar de funcionar. Automatizar consultas puede ir contra los términos de uso del sitio: léelos y decide tú. **Lo usas bajo tu propia cuenta y riesgo.** Respeta los datos de las personas que anuncian: son para tu uso, no para republicarlos.

## Licencia

[MIT](LICENSE) © 2026 Bruno Barreto.
