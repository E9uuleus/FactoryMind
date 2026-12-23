FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build:check

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 \
    FACTORYMIND_MODE=demo FACTORYMIND_MODEL_MODE=replay FACTORYMIND_DEMO_DB=:memory:
WORKDIR /app
RUN useradd --create-home --uid 10001 fm

FROM base AS test
COPY requirements/dev.lock /tmp/dev.lock
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/dev.lock && python -m pip check
# 上游 MCP 启动策略会验证 npx 是否可用。沿用同一构建阶段的工具，无需联网安装。
COPY --from=web /usr/local/bin/node /usr/local/bin/node
COPY --from=web /usr/local/lib/node_modules/npm/ /usr/local/lib/node_modules/npm/
RUN ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx && npx --version
COPY LICENSE NOTICE.md frontend/THIRD_PARTY_NOTICES.md ./
COPY requirements*.txt ./
COPY scripts/validate_release.py scripts/
COPY backend/ backend/
COPY fixtures/ fixtures/
COPY contracts/ contracts/
COPY evals/ evals/
COPY tests/ tests/
COPY --from=web /web/build/ frontend/build/
RUN chown fm:fm /app
USER fm
ENV PYTEST_ADDOPTS="-p no:cacheprovider" LOGURU_LEVEL=WARNING
CMD ["python", "-m", "pytest", "-q"]

FROM base AS demo
COPY requirements/demo.lock /tmp/demo.lock
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/demo.lock && python -m pip check
# CountBot 的路径模块在导入时确认这些目录存在。只读运行时只需要空目录。
RUN mkdir data workspace config
COPY LICENSE NOTICE.md frontend/THIRD_PARTY_NOTICES.md ./
COPY backend/ backend/
COPY fixtures/FM-001/ fixtures/FM-001/
COPY --from=web /web/build/ frontend/build/
USER fm
ENV FACTORYMIND_VARIANT=auto LOGURU_LEVEL=WARNING
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2).close()"]
CMD ["python", "-m", "uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000", "--http", "h11", "--no-proxy-headers", "--no-access-log"]
