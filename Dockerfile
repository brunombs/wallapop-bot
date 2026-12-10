FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

FROM base AS test
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY alembic.ini pytest.ini ruff.toml ./
COPY migrations ./migrations
COPY app ./app
COPY scripts ./scripts
COPY tests ./tests
CMD ["python", "-m", "pytest"]

FROM base AS production
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=5 \
  CMD ["python", "-c", "import urllib.request, json, sys; data = json.load(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=8)); stale = data.get('seconds_since_last_loop'); sys.exit(0 if data.get('ok') and data.get('worker_alive') and (stale is None or stale < 600) else 1)"]
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
