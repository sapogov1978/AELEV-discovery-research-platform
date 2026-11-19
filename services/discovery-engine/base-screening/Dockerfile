FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS python-bookworm

RUN apt-get update \
    && apt-get upgrade --yes \
    && rm -rf /var/lib/apt/lists/*

FROM python-bookworm AS sqlite-builder
RUN apt-get update && apt-get install --yes --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:0e9483900e92cd5de8fd48d16bf9200145a61f7fd5be542a5ac81d8a9516eb9c https://sqlite.org/2026/sqlite-autoconf-3530400.tar.gz /sqlite.tar.gz
RUN mkdir /sqlite-source /sqlite \
    && tar -xzf /sqlite.tar.gz --strip-components=1 -C /sqlite-source \
    && python -c 'import hashlib; from pathlib import Path; assert hashlib.sha3_256(Path("/sqlite-source/sqlite3.c").read_bytes()).hexdigest() == "67f423e9ebbbdc473cbc4772c872ee6b89f31fde4ed0279a5c25d5f65c043a16"' \
    && gcc -shared -fPIC -O1 -DSQLITE_THREADSAFE=1 \
       -DSQLITE_ENABLE_COLUMN_METADATA -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_RTREE \
       -Wl,-soname,libsqlite3.so.0 /sqlite-source/sqlite3.c \
       -o /sqlite/libsqlite3.so.0 -lpthread -ldl -lm

FROM python-bookworm AS swagger-assets
# Official immutable Swagger UI release; no browser-time CDN dependency.
ADD --checksum=sha256:050bc415ee7048dcd881682678f720264e7da5e373f7461d7c58c755305255f7 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/dist/swagger-ui-bundle.js /assets/swagger-ui-bundle.js
ADD --checksum=sha256:1ac324f7dcd27e4b9386b4bd6421271ec147e922a22c05ba24b11515e9aa6321 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/dist/swagger-ui.css /assets/swagger-ui.css
ADD --checksum=sha256:cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/LICENSE /assets/LICENSE
RUN chmod 644 /assets/swagger-ui-bundle.js /assets/swagger-ui.css /assets/LICENSE

FROM python-bookworm AS poetry-main
ENV POETRY_VERSION=2.2.1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=1
WORKDIR /opt/aelev
RUN --mount=type=cache,id=aelev-base-screening-pip,target=/root/.cache/pip \
    pip install "poetry==${POETRY_VERSION}"
COPY pyproject.toml poetry.lock ./
COPY vendor ./vendor
RUN --mount=type=cache,id=aelev-base-screening-poetry,target=/root/.cache/pypoetry \
    poetry install --only main --no-root --no-ansi

FROM poetry-main AS poetry-test
RUN --mount=type=cache,id=aelev-base-screening-poetry,target=/root/.cache/pypoetry \
    poetry install --only main,dev --no-root --no-ansi

FROM python-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/aelev/src \
    VIRTUAL_ENV=/opt/aelev/.venv \
    PATH=/opt/aelev/.venv/bin:$PATH \
    LD_LIBRARY_PATH=/opt/aelev/sqlite
RUN groupadd --system --gid 10001 aelev \
    && useradd --system --uid 10001 --gid aelev --home-dir /nonexistent aelev
WORKDIR /opt/aelev
COPY --from=poetry-main /opt/aelev/.venv ./.venv
COPY --from=sqlite-builder /sqlite /opt/aelev/sqlite
RUN python -S -c 'import sqlite3; assert sqlite3.sqlite_version == "3.53.4"'

FROM base AS runtime
LABEL org.opencontainers.image.title="DRP Base Screening" \
    org.opencontainers.image.description="Durable public-Web base screening" \
    org.opencontainers.image.source="https://github.com/sapogov1978/AELEV-discovery-research-platform"
COPY src ./src
COPY --from=poetry-main /opt/aelev/.venv/lib/python3.13/site-packages/aelev_platform_ui_client/health.py ./publisher-health.py
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY observability ./observability
COPY contracts ./contracts
COPY --from=swagger-assets /assets ./swagger-assets
RUN cd /opt/aelev/contracts \
    && printf '%s  manifest.json\n' "$(cat manifest.sha256)" | sha256sum -c - \
    && install -d --owner=10001 --group=10001 /var/lib/aelev-status /var/lib/aelev/base-screening \
    && python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip/_bundled
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "base_screening.runtime"]
CMD ["api"]

FROM node:22.18.0-bookworm-slim@sha256:752ea8a2f758c34002a0461bd9f1cee4f9a3c36d48494586f60ffce1fc708e0e AS pyright-node

FROM base AS test
USER root
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libatomic1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=pyright-node /usr/local/bin/node /usr/local/bin/node
ENV HOME=/tmp/aelev-home \
    XDG_CACHE_HOME=/tmp/aelev-cache
COPY --from=poetry-test /opt/aelev/.venv ./.venv
RUN node --version && pyright --version
COPY pyproject.toml ./pyproject.toml
COPY poetry.lock ./poetry.lock
COPY Dockerfile ./Dockerfile
COPY compose.yml .env.example ./
COPY vendor ./vendor
COPY src ./src
COPY test ./test
COPY typings ./typings
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY observability ./observability
COPY contracts ./contracts
COPY deployment ./deployment
COPY README.md SPEC.md USER_MANUAL.md TASKS.md ENDPOINTS.md index.md CHANGELOG.md ./
COPY ui/Dockerfile ./ui/Dockerfile
COPY ui/package.json ./ui/package.json
COPY ui/vite.config.ts ./ui/vite.config.ts
COPY ui/nginx.conf ui/api-proxy.conf ui/ui-listener.conf ./ui/
COPY --from=swagger-assets /assets ./swagger-assets
RUN install -d --owner=10001 --group=10001 \
    /tmp/aelev-home /tmp/aelev-cache /opt/aelev/.pytest_cache /opt/aelev/.ruff_cache
USER 10001:10001
CMD ["python", "-m", "pytest", "test"]
