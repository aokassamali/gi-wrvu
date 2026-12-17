#!/bin/bash
# Invoked only by the Pod supervisor after the approved upload.
set -euo pipefail
umask 077
test -n "$RUNPOD_POD_ID"
test "$PWD" = "/workspace/m6b2/$1"
export UV_CACHE_DIR=/workspace/.uv-cache UV_PYTHON_INSTALL_DIR=/workspace/.python
export UV_PROJECT_ENVIRONMENT="$PWD/.venv" UV_NO_PROGRESS=1 UV_NO_CONFIG=1
export HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_XET_CHUNK_CACHE_SIZE_BYTES=0
export WANDB_MODE=disabled WANDB_DISABLED=true DISABLE_MLFLOW_INTEGRATION=TRUE DO_NOT_TRACK=1
export PYTORCH_ALLOC_CONF=expandable_segments:True TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
uv=/workspace/.tool/bin/uv
if ! test -x "$uv"; then
    printf '%s\n' 'uv==0.12.1 --hash=sha256:27211df9b277f440dea438a4e525ba40250fb721ad39b8927eefc2d91f9aea15' > /tmp/m6b2-uv.txt
    python3 -m pip --isolated install --disable-pip-version-check --only-binary=:all: \
        --no-deps --no-cache-dir --target /workspace/.tool --require-hashes -r /tmp/m6b2-uv.txt
fi
"$uv" --version | grep '^uv 0\.12\.1'
"$uv" sync --locked --python 3.12.13 --managed-python --only-group ml --no-install-project
export PYTHONPATH="$PWD/src"
.venv/bin/python -u -m scripts.runpod.worker check
exec .venv/bin/python -u -m scripts.runpod.runner "$1" "$2"
