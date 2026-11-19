FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS poetry-main

ENV POETRY_VERSION=2.2.1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=1

WORKDIR /opt/aelev
RUN pip install --no-cache-dir "poetry==${POETRY_VERSION}"
COPY pyproject.toml poetry.lock ./
COPY vendor ./vendor
RUN poetry install --only main --no-root --no-ansi

FROM poetry-main AS poetry-test
RUN poetry install --only main,dev --no-root --no-ansi

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS sqlite-builder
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

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS swagger-assets
# Official immutable Swagger UI release; no browser-time CDN dependency.
ADD --checksum=sha256:050bc415ee7048dcd881682678f720264e7da5e373f7461d7c58c755305255f7 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/dist/swagger-ui-bundle.js /assets/swagger-ui-bundle.js
ADD --checksum=sha256:1ac324f7dcd27e4b9386b4bd6421271ec147e922a22c05ba24b11515e9aa6321 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/dist/swagger-ui.css /assets/swagger-ui.css
ADD --checksum=sha256:cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/LICENSE /assets/LICENSE
RUN chmod 644 /assets/swagger-ui-bundle.js /assets/swagger-ui.css /assets/LICENSE

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS base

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
LABEL org.opencontainers.image.title="DRP Zone Ingestion" \
    org.opencontainers.image.description="Authoritative IANA and ICANN CZDS zone ingestion" \
    org.opencontainers.image.source="https://github.com/sapogov1978/AELEV-discovery-research-platform"
COPY src ./src
COPY --from=poetry-main /opt/aelev/.venv/lib/python3.13/site-packages/aelev_platform_ui_client/health.py ./publisher-health.py
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY observability ./observability
COPY config/operator-ingress.conf ./config/operator-ingress.conf
COPY contracts ./contracts
COPY --from=swagger-assets /assets ./swagger-assets
RUN cd /opt/aelev/contracts \
    && printf '%s  manifest.json\n' "$(cat manifest.sha256)" | sha256sum -c -
RUN install -d --owner=10001 --group=10001 \
    /var/lib/aelev-status /var/lib/aelev/zone-ingestion
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "zone_ingestion.runtime", "api"]

FROM postgres:17.6-bookworm@sha256:f3bd19c606e442c3d7bdfa8002e03fe260a1023351e0ea4598032022b68dd6e3 AS postgresql-backup-client
RUN mkdir -p /opt/aelev/postgresql-client/bin /opt/aelev/postgresql-client/lib \
    && cp /usr/lib/postgresql/17/bin/pg_dump /usr/lib/postgresql/17/bin/pg_restore /opt/aelev/postgresql-client/bin/ \
    && ldd /usr/lib/postgresql/17/bin/pg_dump /usr/lib/postgresql/17/bin/pg_restore \
       | awk '$2 == "=>" && $3 ~ /^\// {print $3} $1 ~ /^\// && $2 ~ /^\(/ {print $1}' \
       | sort -u | while IFS= read -r dependency; do \
           cp -L "$dependency" /opt/aelev/postgresql-client/lib/; \
         done

FROM runtime AS database-backup
COPY --from=postgresql-backup-client /opt/aelev/postgresql-client ./postgresql-client
ENV LD_LIBRARY_PATH=/opt/aelev/sqlite:/opt/aelev/postgresql-client/lib
RUN /opt/aelev/postgresql-client/bin/pg_dump --version \
    && /opt/aelev/postgresql-client/bin/pg_restore --version
ENTRYPOINT ["python"]

FROM docker:28.5.1-cli@sha256:9190b0613792e658a7783cf14b2d5ace5941bb68ede7276922ea36ee457d76ad AS test-compose-cli

FROM base AS test
ENV HOME=/tmp/aelev-home \
    XDG_CACHE_HOME=/tmp/aelev-cache
COPY --from=poetry-test /opt/aelev/.venv ./.venv
COPY pyproject.toml ./pyproject.toml
COPY Dockerfile ./Dockerfile
COPY vendor ./vendor
COPY src ./src
COPY test ./test
COPY compose.yml .env.example ./
COPY --from=test-compose-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=test-compose-cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY typings ./typings
COPY ui ./ui
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY observability ./observability
COPY config/operator-ingress.conf ./config/operator-ingress.conf
COPY contracts ./contracts
COPY --from=swagger-assets /assets ./swagger-assets
RUN install -d --owner=10001 --group=10001 \
    /tmp/aelev-home /tmp/aelev-cache /opt/aelev/.pytest_cache \
    /opt/aelev/.ruff_cache
USER 10001:10001
CMD ["python", "-m", "pytest", "test"]
