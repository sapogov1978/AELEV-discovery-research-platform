FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS package
ARG AELEV_ASC_HOST_ENGINE_REVISION
ARG AELEV_ASC_HOST_ENGINE_SHA256
ADD --checksum=sha256:${AELEV_ASC_HOST_ENGINE_SHA256} https://codeload.github.com/ggml-org/llama.cpp/tar.gz/${AELEV_ASC_HOST_ENGINE_REVISION} /work/engine.tar.gz
COPY host-runtime/asc_host_*.py host-runtime/package.py host-runtime/source-lock.json /work/
COPY model-lock.json /work/model-lock.json
COPY training-runtime/*.py training-runtime/*.json training-runtime/pyproject.toml training-runtime/poetry.lock /work/training-runtime/
COPY src/advance_screening/__init__.py src/advance_screening/training_protocol.py src/advance_screening/optimizer_input.py /work/native-source/advance_screening/
COPY src/advance_screening/installation_scope.py /work/native-source/advance_screening/
COPY src/advance_screening/installation_model_bootstrap.py /work/native-source/advance_screening/
COPY src/advance_screening/native_weights.py /work/native-source/advance_screening/
COPY src/advance_screening/lora_gguf.py /work/native-source/advance_screening/
COPY src/advance_screening/relevance_profile.py src/advance_screening/confidence_profile.py src/advance_screening/binary_profile.py /work/native-source/advance_screening/
RUN python /work/package.py

FROM scratch AS host-package
COPY --from=package /out/ /

FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS client
COPY host-runtime/asc_host_client.py /opt/asc/asc_host_client.py
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python", "/opt/asc/asc_host_client.py"]
