FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 ENV=prod
WORKDIR /app

RUN useradd --create-home --uid 1000 app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY config ./config.default

RUN mkdir -p /app/config /data/screenshots && chown -R app:app /app /data
USER app

EXPOSE 8000
# Default: API. The scheduler service overrides the command.
CMD ["sh", "-c", "[ -f /app/config/monitoring.yaml ] || cp /app/config.default/monitoring.yaml /app/config/; alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4 --proxy-headers --forwarded-allow-ips='*'"]
