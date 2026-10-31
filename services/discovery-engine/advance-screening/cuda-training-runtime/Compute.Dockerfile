ARG AELEV_ASC_COMPUTE_IMAGE=aelev/advance-screening-compute:UNCONFIGURED
ARG AELEV_ASC_CUDA_TRAINER_IMAGE=aelev/advance-screening-cuda-training:UNCONFIGURED
FROM ${AELEV_ASC_CUDA_TRAINER_IMAGE} AS training-package
FROM ${AELEV_ASC_COMPUTE_IMAGE} AS compute-training
USER root
# Separate locked environment; never pip-install into the inference environment.
COPY --from=training-package /opt/aelev/ /opt/aelev/cuda-training-package/
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && /opt/aelev/cuda-training-package/.venv/bin/python -c 'import sys; assert sys.version_info[:2] == (3, 13)'
USER 10001:10001
