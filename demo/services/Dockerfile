FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastapi>=0.115.0" \
    "uvicorn>=0.34.0" \
    "httpx>=0.28.0" \
    "opentelemetry-api>=1.30.0" \
    "opentelemetry-sdk>=1.30.0" \
    "opentelemetry-exporter-otlp-proto-http>=1.30.0"

COPY . /app/
