FROM python:3.12-bookworm@sha256:1881c05f01b230414fa4b1fc23f0ac4890a34d1ebdfddbf8e06324dc0bf02ff3
WORKDIR /opt/automation
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.11.18 && uv sync --locked --no-dev --no-install-project --no-cache
COPY server.py smoke.py ./
ENV HOME=/tmp OPENHANDS_SUPPRESS_BANNER=1 LITELLM_LOCAL_MODEL_COST_MAP=True PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
ENTRYPOINT ["/opt/automation/.venv/bin/python", "server.py"]
