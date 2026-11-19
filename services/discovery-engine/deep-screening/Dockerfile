FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS dependencies

ENV POETRY_VERSION=2.2.1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=1
WORKDIR /opt/aelev
RUN --mount=type=cache,id=aelev-deep-screening-pip,target=/root/.cache/pip \
    pip install "poetry==${POETRY_VERSION}"
COPY pyproject.toml poetry.lock ./
COPY vendor ./vendor
RUN --mount=type=cache,id=aelev-deep-screening-poetry,target=/root/.cache/pypoetry \
    poetry install --only main --no-root --no-ansi

FROM dependencies AS test-dependencies
RUN --mount=type=cache,id=aelev-deep-screening-poetry,target=/root/.cache/pypoetry \
    poetry install --only main,dev --no-root --no-ansi

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/aelev/src \
    VIRTUAL_ENV=/opt/aelev/.venv \
    PATH=/opt/aelev/.venv/bin:$PATH
RUN groupadd --system --gid 10001 aelev \
    && useradd --system --uid 10001 --gid aelev --home-dir /nonexistent aelev
WORKDIR /opt/aelev
COPY --from=dependencies /opt/aelev/.venv ./.venv
COPY src ./src
COPY kafka ./kafka
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini
COPY observability ./observability
COPY --from=dependencies /opt/aelev/.venv/lib/python3.13/site-packages/aelev_platform_ui_client/health.py ./publisher-health.py
RUN install -d --owner=10001 --group=10001 /var/lib/aelev-status
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "deep_screening.runtime"]
CMD ["api"]

FROM runtime AS test
ENV XDG_CACHE_HOME=/tmp/aelev-cache
COPY --from=test-dependencies /opt/aelev/.venv ./.venv
COPY tests ./tests
COPY ui/nginx.conf ./ui/nginx.conf
COPY pyproject.toml poetry.lock model-selection.json compose*.yml .env.example ./
COPY deployment ./deployment
COPY compute-runtime ./compute-runtime
COPY README.md SPEC.md CHANGELOG.md ./
ENTRYPOINT ["python"]
CMD ["-m", "pytest", "-p", "no:cacheprovider"]

FROM runtime AS final
USER 10001:10001
