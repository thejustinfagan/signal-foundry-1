FROM python:3.11-slim

# Install system dependencies for Playwright + git for Task 1 (CI/CD skills clone repos)
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    wget gnupg ca-certificates fonts-liberation \
    libnss3 libatk-bridge2.0-0 libdrm2 libxcomposite1 \
    libxdamage1 libxrandr2 libgbm1 libasound2 libpango-1.0-0 \
    libpangocairo-1.0-0 libgtk-3-0 libxshmfence1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright browsers (as root before dropping privileges)
RUN playwright install chromium && playwright install-deps chromium || true

# Copy application code
COPY . .

# Data dirs for SQLite + evidence packs + published artifacts
RUN mkdir -p /app/data/packs /app/data/published \
    && useradd --create-home --uid 10001 --shell /usr/sbin/nologin foundry \
    && chown -R foundry:foundry /app/data

USER foundry

# Expose port
EXPOSE 8080

# Health check (API process only)
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8080/health')" || exit 1

# Default: API process. Worker is a separate process/container:
#   docker run ... python -m src.worker
#   or:        python -m src.foundry.cli worker once
# See docker-compose.yml and docs/production-foundry/RUNBOOK.md
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8080"]
