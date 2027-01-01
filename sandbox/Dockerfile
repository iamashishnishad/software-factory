# Checks run with no network, so every dependency they need must be in this image.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv git ca-certificates ripgrep && rm -rf /var/lib/apt/lists/*
RUN npm install -g @anthropic-ai/claude-code@2.1.358
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir \
      fastapi uvicorn httpx pytest ruff bandit sqlalchemy pydantic
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /work
