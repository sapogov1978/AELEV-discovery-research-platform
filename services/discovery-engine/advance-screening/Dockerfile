ARG AELEV_ASC_COMPUTE_BACKEND=cpu
FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS python-bookworm

RUN apt-get update \
    && apt-get upgrade --yes \
    && rm -rf /var/lib/apt/lists/*

FROM python-bookworm AS swagger-assets
# Official immutable Swagger UI release; no browser-time CDN dependency.
ADD --checksum=sha256:050bc415ee7048dcd881682678f720264e7da5e373f7461d7c58c755305255f7 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/dist/swagger-ui-bundle.js /assets/swagger-ui-bundle.js
ADD --checksum=sha256:1ac324f7dcd27e4b9386b4bd6421271ec147e922a22c05ba24b11515e9aa6321 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/dist/swagger-ui.css /assets/swagger-ui.css
ADD --checksum=sha256:cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30 https://raw.githubusercontent.com/swagger-api/swagger-ui/v5.33.1/LICENSE /assets/LICENSE
RUN chmod 644 /assets/swagger-ui-bundle.js /assets/swagger-ui.css /assets/LICENSE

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

FROM python-bookworm AS poetry-main
ENV POETRY_VERSION=2.2.1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=1
WORKDIR /opt/aelev
RUN --mount=type=cache,id=aelev-advance-screening-pip,target=/root/.cache/pip \
    pip install "poetry==${POETRY_VERSION}"
COPY pyproject.toml poetry.lock ./
COPY vendor ./vendor
RUN --mount=type=cache,id=aelev-advance-screening-poetry,target=/root/.cache/pypoetry \
    poetry install --only main --no-root --no-ansi

FROM poetry-main AS poetry-test
RUN --mount=type=cache,id=aelev-advance-screening-poetry,target=/root/.cache/pypoetry \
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
LABEL io.aelev.asc.kafka-topic-check="1"
LABEL org.opencontainers.image.title="DRP Advance Screening" \
    org.opencontainers.image.description="Independent controlled screening service" \
    org.opencontainers.image.source="https://github.com/sapogov1978/discovery-research-platform"
LABEL io.aelev.asc.activation-probe="1"
LABEL io.aelev.asc.control-model-independent="1"
LABEL io.aelev.asc.deployment-workflow="1"
LABEL io.aelev.asc.training-quiescence="1"
LABEL io.aelev.asc.training-writer-handover="1"
LABEL io.aelev.asc.model-bootstrap="1"
LABEL io.aelev.asc.compute-bootstrap="1"
LABEL io.aelev.asc.compute-container="1"
LABEL io.aelev.asc.compute-binding="1"
LABEL io.aelev.asc.state-archive-verifier="1"
LABEL io.aelev.asc.predecessor-retirement="1"
LABEL io.aelev.asc.compose-publication="1"
LABEL io.aelev.asc.egress-delivery="1"
LABEL io.aelev.asc.egress-binding="1"
LABEL io.aelev.asc.egress-native-binding="1"
LABEL io.aelev.asc.egress-staging-refresh="1"
LABEL io.aelev.asc.tls-staging-refresh="1"
LABEL io.aelev.asc.tls-staging-issuers="1"
LABEL io.aelev.certificate-delivery="1"
COPY src ./src
COPY deployment/certificate-delivery.py ./certificate-delivery.py
COPY --from=poetry-main /opt/aelev/.venv/lib/python3.13/site-packages/aelev_platform_ui_client/health.py ./publisher-health.py
COPY alembic ./alembic
COPY observability ./observability
COPY contracts ./contracts
COPY kafka ./kafka
COPY model-lock.json ./model-lock.json
COPY --from=swagger-assets /assets ./swagger-assets
RUN cd /opt/aelev/contracts \
    && printf '%s  manifest.json\n' "$(cat manifest.sha256)" | sha256sum -c - \
    && install -d --owner=10001 --group=10001 /var/lib/aelev-status /var/lib/aelev/advance-screening \
    && python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip/_bundled
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "advance_screening.runtime"]
CMD ["api"]

FROM runtime AS installer
LABEL io.aelev.asc.installation-helper="1"
LABEL io.aelev.asc.sso-initialization="1"
LABEL io.aelev.asc.identity-installation="2"
LABEL io.aelev.asc.identity-import="1"
LABEL io.aelev.asc.configuration-snapshot="1"
LABEL io.aelev.asc.state-archive-helper="1"
USER root
COPY host-runtime ./host-runtime
COPY ui/nginx.conf ./ui/nginx.conf
RUN install -d --owner=10001 --group=10001 \
    /var/lib/aelev-compute /var/lib/aelev-installation /var/lib/aelev-asc-client
USER 10001:10001
ENTRYPOINT ["python", "-m", "advance_screening.installation_pairing"]

FROM docker:28.5.1-cli@sha256:9190b0613792e658a7783cf14b2d5ace5941bb68ede7276922ea36ee457d76ad AS installation-docker-cli

FROM postgres:17.6-bookworm@sha256:f3bd19c606e442c3d7bdfa8002e03fe260a1023351e0ea4598032022b68dd6e3 AS installation-postgresql-client
RUN mkdir -p /opt/aelev/postgresql-client/bin /opt/aelev/postgresql-client/lib \
    && cp /usr/lib/postgresql/17/bin/pg_dump /usr/lib/postgresql/17/bin/pg_restore /opt/aelev/postgresql-client/bin/ \
    && ldd /usr/lib/postgresql/17/bin/pg_dump /usr/lib/postgresql/17/bin/pg_restore \
       | awk '$2 == "=>" && $3 ~ /^\// {print $3} $1 ~ /^\// && $2 ~ /^\(/ {print $1}' \
       | sort -u | while IFS= read -r dependency; do \
           cp -L "$dependency" /opt/aelev/postgresql-client/lib/; \
         done

FROM installer AS backup-helper
LABEL io.aelev.asc.database-generation="1"
COPY --from=installation-postgresql-client /opt/aelev/postgresql-client ./postgresql-client
ENTRYPOINT ["python", "-m", "advance_screening.installation_backup"]

FROM installation-postgresql-client AS restore-helper
LABEL io.aelev.asc.restore-helper="1"
LABEL io.aelev.asc.database-generation="1"
LABEL io.aelev.asc.credential-archives="1"
# Same pinned PostgreSQL 17.6 and Debian Bookworm, used only for an isolated copy.
# This helper never receives network access or the working database identity.
COPY --from=python-bookworm /usr/local /usr/local
COPY --from=runtime /opt/aelev /opt/aelev
COPY host-runtime /opt/aelev/host-runtime
RUN ldconfig \
    && groupadd --system --gid 10001 aelev \
    && useradd --system --uid 10001 --gid aelev --home-dir /nonexistent aelev \
    && install -d --owner=10001 --group=10001 \
       /var/lib/aelev-database-backup /var/lib/aelev-database-restore
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/aelev/src PATH=/opt/aelev/.venv/bin:/usr/lib/postgresql/17/bin:$PATH
WORKDIR /opt/aelev
RUN python -c "import advance_screening.installation_restore; import psycopg" \
    && /usr/lib/postgresql/17/bin/pg_restore --version \
    && /usr/lib/postgresql/17/bin/initdb --version
USER 10001:10001
ENTRYPOINT ["python", "-m", "advance_screening.installation_restore"]

FROM backup-helper AS operator-installer
LABEL io.aelev.asc.recovery-handoff="1"
LABEL io.aelev.asc.credential-archives="1"
USER root
COPY --from=installation-docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=installation-docker-cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY compose.yml compose.source.yml compose.compute-local.yml compose.compute-remote.yml ./
COPY deployment ./deployment
RUN chown 0:0 /var/lib/aelev-installation && chmod 700 /var/lib/aelev-installation
ENTRYPOINT ["python", "-m", "advance_screening.installation_prepare_cli"]

FROM installer AS compute-native
USER root
COPY src/advance_screening/compute_health.py ./compute-health.py
USER 10001:10001
ENTRYPOINT ["python", "-m", "advance_screening.compute_bootstrap"]
CMD ["serve-native"]

FROM python-bookworm AS compute-cpu-toolchain
RUN apt-get update \
    && apt-get install --yes --no-install-recommends build-essential cmake \
    && rm -rf /var/lib/apt/lists/*

FROM compute-cpu-toolchain AS compute-cuda-toolchain
# NVIDIA's Debian 12 repository; no driver installation or host changes.
ADD --checksum=sha256:e7f219eab6fe4819cdb5c15b98233dc3420302d9c00883219cd3d896857cf48d https://developer.download.nvidia.com/compute/cuda/repos/debian12/x86_64/cuda-keyring_1.1-1_all.deb /tmp/cuda-keyring.deb
RUN test "$(dpkg --print-architecture)" = amd64 \
    && dpkg -i /tmp/cuda-keyring.deb \
    && apt-get update \
    && apt-get install --yes --no-install-recommends \
       cuda-nvcc-12-8=12.8.93-1 cuda-cudart-dev-12-8=12.8.90-1 \
       libcublas-dev-12-8=12.8.4.1-1 \
    && rm -rf /var/lib/apt/lists/*

FROM compute-${AELEV_ASC_COMPUTE_BACKEND}-toolchain AS compute-engine
ARG AELEV_ASC_COMPUTE_BACKEND
ARG AELEV_ASC_COMPUTE_ARCHITECTURES=86;89;120
ARG AELEV_ASC_HOST_ENGINE_REVISION
ARG AELEV_ASC_HOST_ENGINE_SHA256
ADD --checksum=sha256:${AELEV_ASC_HOST_ENGINE_SHA256} https://codeload.github.com/ggml-org/llama.cpp/tar.gz/${AELEV_ASC_HOST_ENGINE_REVISION} /tmp/engine.tar.gz
RUN mkdir /build \
    && python -c 'import tarfile; tarfile.open("/tmp/engine.tar.gz").extractall("/build", filter="data")'
RUN engine_source="/build/llama.cpp-${AELEV_ASC_HOST_ENGINE_REVISION}" \
    && case "${AELEV_ASC_COMPUTE_BACKEND}" in cpu) cuda=OFF ;; cuda) cuda=ON ;; *) exit 78 ;; esac \
    && cmake -S "${engine_source}" -B /build/bin \
       -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
       -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_METAL=OFF -DGGML_CUDA="${cuda}" \
       -DCUDAToolkit_ROOT=/usr/local/cuda-12.8 \
       -DCMAKE_CUDA_ARCHITECTURES="${AELEV_ASC_COMPUTE_ARCHITECTURES}" \
       -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TESTS=OFF \
       -DLLAMA_BUILD_UI=OFF -DLLAMA_OPENSSL=OFF \
    && cmake --build /build/bin --target llama-server --parallel 2 \
    && mkdir /build/cuda-libs \
    && if [ "${cuda}" = ON ]; then \
         cp -a /usr/local/cuda-12.8/targets/x86_64-linux/lib/libcudart.so* \
               /usr/local/cuda-12.8/targets/x86_64-linux/lib/libcublas.so* \
               /usr/local/cuda-12.8/targets/x86_64-linux/lib/libcublasLt.so* /build/cuda-libs/; \
       fi \
    && python -c 'import hashlib,json,sys; from pathlib import Path; p=Path("/build/bin/bin/llama-server"); Path("/build/compute-build.json").write_text(json.dumps({"owner":"advance-screening","backend":sys.argv[1],"engine_revision":sys.argv[2],"engine_digest":hashlib.sha256(p.read_bytes()).hexdigest()}))' "${AELEV_ASC_COMPUTE_BACKEND}" "${AELEV_ASC_HOST_ENGINE_REVISION}"

FROM runtime AS compute
USER root
COPY --from=compute-engine /build/bin/bin/llama-server /usr/local/bin/llama-server
COPY --from=compute-engine /build/cuda-libs/ /usr/local/lib/aelev-cuda/
COPY --from=compute-engine /build/compute-build.json ./compute-build.json
COPY src/advance_screening/compute_health.py ./compute-health.py
RUN ldconfig /usr/local/lib/aelev-cuda \
    && install -d --owner=10001 --group=10001 /var/lib/aelev-compute
COPY host-runtime ./host-runtime
USER 10001:10001
ENTRYPOINT ["python", "-m", "advance_screening.compute_bootstrap"]
CMD ["serve"]

FROM base AS test
COPY --from=installation-docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=installation-docker-cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
USER root
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp/aelev-home \
    XDG_CACHE_HOME=/tmp/aelev-cache
COPY --from=poetry-test /opt/aelev/.venv ./.venv
COPY pyproject.toml poetry.lock ./
COPY Dockerfile ./Dockerfile
COPY compose.yml compose.source.yml compose.compute-local.yml compose.compute-remote.yml .env.example .gitignore .dockerignore ./
COPY vendor ./vendor
COPY --chown=10001:10001 src ./src
COPY test ./test
COPY --chown=10001:10001 host-runtime ./host-runtime
COPY deployment ./deployment
COPY training-runtime ./training-runtime
COPY cuda-training-runtime ./cuda-training-runtime
COPY typings ./typings
COPY alembic ./alembic
COPY observability ./observability
COPY contracts ./contracts
COPY kafka ./kafka
COPY model-lock.json ./model-lock.json
COPY README.md SPEC.md USER_MANUAL.md TASKS.md ENDPOINTS.md index.md CHANGELOG.md ./
COPY ui/Dockerfile ./ui/Dockerfile
COPY ui/package.json ./ui/package.json
COPY ui/vite.config.ts ./ui/vite.config.ts
COPY ui/nginx.conf ./ui/nginx.conf
COPY --from=swagger-assets /assets ./swagger-assets
RUN install -d --owner=10001 --group=10001 \
    /tmp/aelev-home /tmp/aelev-cache /opt/aelev/.pytest_cache /opt/aelev/.ruff_cache
USER 10001:10001
CMD ["python", "-m", "pytest", "test"]
