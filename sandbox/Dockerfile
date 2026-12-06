FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest ruff \
    && useradd --create-home --shell /bin/bash runner \
    && mkdir -p /workspace \
    && chown runner:runner /workspace

USER runner
WORKDIR /workspace
