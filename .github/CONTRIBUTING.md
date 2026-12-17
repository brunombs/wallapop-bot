# Contribuir / Contributing

[Español](#español) · [English](#english)

---

## Español

Para cambios grandes, abre antes una issue.

### Preparar el entorno

Necesitas Docker y, para trabajar fuera de Docker, Python 3.12.

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements-dev.txt
```

Para probar tus cambios en Docker, cambia `image:` por `build: .` en `docker-compose.yml` y ejecuta `docker compose up -d --build`.

Panel sin recogida ni IA, para tocar las pantallas:

```bash
RUN_WORKER=0 .venv/bin/uvicorn app.api.main:app --port 8000
```

### Tests y estilo

```bash
./scripts/test-docker.sh
```

Corre toda la batería en un contenedor sin red. Un archivo o un test concreto: `./scripts/test-docker.sh tests/test_migrate.py -q`. Los tests marcados `smoke` llaman a la API real de Wallapop y no se ejecutan por defecto.

```bash
.venv/bin/ruff check .
```

```bash
.venv/bin/ruff format .
```

La CI exige las dos cosas. Un arreglo de error llega con un test que primero lo reproduce.

### Convenciones

- Los nombres en el código (funciones, variables, tablas) y los textos fuente están en **portugués**.
- Los comentarios y docstrings están en **inglés**, cortos y solo para explicar un porqué que no se ve.
- Todo `<form method="post">` lleva `{{ csrf() }}`, y todo `fetch` que escribe envía `X-CSRF-Token`. No hay scripts en línea (lo bloquea la CSP).
- Toda petición a Wallapop pasa por `RequestGate` (`app/limites.py`). No la esquives ni reduzcas los intervalos.

### Traducciones

El texto fuente va en portugués dentro de `_()`. Los catálogos están en `app/locale/{es,pt_BR,en}`.

1. `scripts/traducoes.sh atualizar` extrae los textos nuevos.
2. Rellena los `msgstr` vacíos de los tres idiomas.
3. `scripts/traducoes.sh compilar`.

### Añadir un perfil de producto

Un perfil dice cómo leer una familia de productos: qué datos pedirle a la IA y con qué clave comparar precios.

1. Crea `app/products/<producto>.py` con un `ProductProfile` (definido en `app/products/base.py`) y regístralo con `register(PROFILE)`. Lo obligatorio es `key`, `display_name`, `noun`, `prompt_rules`, `extra_fields`, `build_keys`, `label` y `spec_props`.
2. Impórtalo en `app/products/__init__.py`. El orden de importación es el orden en la interfaz.
3. La IA solo extrae datos; la nota se calcula en el código. Usa `corroborate` para aceptar únicamente lo que el texto del anuncio demuestra.
4. Escribe `tests/test_<producto>.py` con títulos y descripciones **reales** de anuncios (sin datos del vendedor): qué clave sale, qué queda fuera y qué no debe confundirse.

Como ejemplo corto, mira `app/products/rayban.py` y `tests/test_rayban.py`.

### Commits y pull requests

- Formato `tipo: descripción`, en minúsculas: `feat`, `fix`, `test`, `refactor`, `docs`, `chore`.
- En español, portugués o inglés.
- Un cambio por pull request, con sus tests.
- No incluyas claves, tokens, `data/` ni capturas con datos personales.

---

## English

For larger changes, open an issue first.

### Setup

You need Docker and, to work outside it, Python 3.12.

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements-dev.txt
```

To try your changes in Docker, swap `image:` for `build: .` in `docker-compose.yml` and run `docker compose up -d --build`.

Panel without collection or AI, to work on the screens:

```bash
RUN_WORKER=0 .venv/bin/uvicorn app.api.main:app --port 8000
```

### Tests and style

```bash
./scripts/test-docker.sh
```

Runs the whole suite in a container with no network. A single file or test: `./scripts/test-docker.sh tests/test_migrate.py -q`. Tests marked `smoke` call the real Wallapop API and are skipped by default.

```bash
.venv/bin/ruff check .
```

```bash
.venv/bin/ruff format .
```

CI requires both. A bug fix comes with a test that reproduces it first.

### Conventions

- Names in the code (functions, variables, tables) and source strings are in **Portuguese**.
- Comments and docstrings are in **English**, short, and only for a non-obvious why.
- Every `<form method="post">` carries `{{ csrf() }}`, and every writing `fetch` sends `X-CSRF-Token`. No inline scripts (the CSP blocks them).
- Every request to Wallapop goes through `RequestGate` (`app/limites.py`). Do not bypass it or shorten the intervals.

### Translations

Source strings are Portuguese, wrapped in `_()`. Catalogs live in `app/locale/{es,pt_BR,en}`.

1. `scripts/traducoes.sh atualizar` extracts new strings.
2. Fill in the empty `msgstr` in the three languages.
3. `scripts/traducoes.sh compilar`.

### Adding a product profile

A profile describes how to read one product family: which data to ask the AI for and which key to compare prices by.

1. Create `app/products/<product>.py` with a `ProductProfile` (defined in `app/products/base.py`) and register it with `register(PROFILE)`. The required fields are `key`, `display_name`, `noun`, `prompt_rules`, `extra_fields`, `build_keys`, `label` and `spec_props`.
2. Import it in `app/products/__init__.py`. Import order is the order in the UI.
3. The AI only extracts data; the score is computed in code. Use `corroborate` to accept only what the listing text backs up.
4. Write `tests/test_<product>.py` with **real** listing titles and descriptions (no seller data): which key comes out, what is out of scope and what must not be mixed up.

For a short example, see `app/products/rayban.py` and `tests/test_rayban.py`.

### Commits and pull requests

- Format `type: description`, lowercase: `feat`, `fix`, `test`, `refactor`, `docs`, `chore`.
- In Spanish, Portuguese or English.
- One change per pull request, with its tests.
- Do not include keys, tokens, `data/` or screenshots with personal data.
