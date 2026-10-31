FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS dependencies
ENV POETRY_VERSION=2.2.1 POETRY_NO_INTERACTION=1 POETRY_VIRTUALENVS_IN_PROJECT=1
WORKDIR /opt/aelev
RUN test "$(dpkg --print-architecture)" = amd64 \
    && pip install "poetry==${POETRY_VERSION}"
COPY cuda-training-runtime/pyproject.toml cuda-training-runtime/poetry.lock ./
RUN --mount=type=cache,id=aelev-asc-cuda-training-poetry,target=/root/.cache/pypoetry \
    poetry install --only main --no-root --no-ansi

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS writer
ARG AELEV_ASC_HOST_ENGINE_REVISION
ARG AELEV_ASC_HOST_ENGINE_SHA256
ADD --checksum=sha256:${AELEV_ASC_HOST_ENGINE_SHA256} https://codeload.github.com/ggml-org/llama.cpp/tar.gz/${AELEV_ASC_HOST_ENGINE_REVISION} /work/engine.tar.gz
COPY model-lock.json host-runtime/source-lock.json cuda-training-runtime/package_writer.py /work/
RUN python /work/package_writer.py

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS trainer
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/aelev/.venv PATH=/opt/aelev/.venv/bin:$PATH \
    PYTHONPATH=/opt/aelev/src HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HOME=/var/lib/aelev-compute/hub-cache \
    TOKENIZERS_PARALLELISM=false
RUN apt-get update && apt-get upgrade --yes \
    && apt-get install --yes --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 aelev \
    && useradd --system --uid 10001 --gid aelev --home-dir /nonexistent aelev
WORKDIR /opt/aelev
COPY --from=dependencies /opt/aelev/.venv ./.venv
COPY cuda-training-runtime/pyproject.toml cuda-training-runtime/poetry.lock ./cuda-training-runtime/
COPY training-runtime/source-lock.json ./training-runtime/source-lock.json
COPY host-runtime/source-lock.json ./host-runtime/source-lock.json
COPY model-lock.json ./model-lock.json
COPY src/advance_screening/__init__.py src/advance_screening/training_protocol.py src/advance_screening/optimizer_input.py src/advance_screening/cuda_optimizer.py src/advance_screening/cuda_export.py src/advance_screening/lora_gguf.py ./src/advance_screening/
COPY --from=writer /writer ./engine
RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip/_bundled \
    && install -d --owner=10001 --group=10001 /var/lib/aelev-compute
USER 10001:10001
ENTRYPOINT ["python", "-m", "advance_screening.cuda_optimizer"]
