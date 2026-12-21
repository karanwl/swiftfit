# SwiftFit in one container: the built UI and the API, served by one process.
#
#   docker compose up        (see docker-compose.yml)
#
# The container listens on all of ITS interfaces, which is the only way a
# published port reaches it. What keeps SwiftFit private is publishing that
# port on 127.0.0.1 only, as docker-compose.yml does. SwiftFit has no login.

FROM node:22-slim AS ui
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=0 \
    UV_LINK_MODE=copy
RUN pip install --no-cache-dir "uv>=0.5" \
 && useradd --create-home --uid 1000 swiftfit \
 && mkdir -p /data && chown swiftfit:swiftfit /data
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --frozen --no-dev
COPY --from=ui /src/frontend/out /app/ui

ENV PATH=/app/backend/.venv/bin:$PATH \
    SWIFTFIT_UI_DIR=/app/ui \
    SWIFTFIT_DATA_DIR=/data \
    SWIFTFIT_HOST=0.0.0.0 \
    SWIFTFIT_IN_CONTAINER=1 \
    SWIFTFIT_NO_BROWSER=1 \
    SWIFTFIT_NO_TRAY=1
USER swiftfit
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/_health', timeout=4)"
CMD ["swiftfit", "--port", "8000", "--no-browser", "--no-tray"]
