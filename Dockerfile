# FinSoft server image: the API, the built web app and the worker command. Data lives in the /data volume.
#   docker build -t finsoft .
#   see compose.yaml and docs/deployment.md

FROM node:22-slim AS web
WORKDIR /src/frontend
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/backend \
    FINSOFT_DATA_DIR=/data FINSOFT_SECRETS=file FINSOFT_HOST=0.0.0.0 FINSOFT_PORT=8770
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.lock \
 && useradd --system --uid 10001 --home-dir /data finsoft \
 && mkdir -p /data && chown finsoft /data
COPY backend/ backend/
COPY --from=web /src/frontend/dist frontend/dist
USER finsoft
VOLUME ["/data"]
EXPOSE 8770
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8770/api/v1/health', timeout=4).status == 200 else 1)"
ENTRYPOINT ["python", "-m", "finsoft"]
CMD ["serve"]
