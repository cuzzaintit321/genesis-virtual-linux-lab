FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GENESIS_ENV=production \
    GENESIS_DB=/app/data/genesis.db

WORKDIR /app

RUN groupadd --system --gid 10001 genesis \
    && useradd --system --uid 10001 --gid genesis --home-dir /app --shell /usr/sbin/nologin genesis \
    && mkdir -p /app/data \
    && chown -R genesis:genesis /app

COPY requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=genesis:genesis app /app/app

USER genesis

EXPOSE 8484

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8484/health', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8484"]
