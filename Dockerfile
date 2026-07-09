# Container for the Cloud Run Service (HTTP entrypoints).
# Python 3.13 — required for Cloud SQL IAM auth (TLSv1.3; the macOS system 3.9
# on LibreSSL can't do it, and 3.13 also retires the 3.9-EOL warnings).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install deps first (better layer caching).
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --upgrade pip && pip install .

# Cloud Run provides $PORT (default 8080). `las serve` honors it.
ENV PORT=8080
EXPOSE 8080

# Auth is via the Cloud Run service account's ADC — no key file baked in.
CMD ["las", "serve"]
