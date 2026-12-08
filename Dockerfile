# Causeway demo server for the jury (TASK-325): python -m causeway.demo_server behind a token.
# Two venvs as in the README: the gateway's (pinned mcp) and the reference network's (agent framework).
FROM python:3.13-slim

WORKDIR /app
COPY requirements-gateway.lock network/requirements.lock /app/locks/
RUN python -m venv /app/.venv \
 && /app/.venv/bin/pip install --no-cache-dir -c /app/locks/requirements-gateway.lock mcp==2.3.0 networkx==3.6.1 \
 && grep -v '^pywin32==' /app/locks/requirements.lock > /app/locks/network.txt \
 && python -m venv /app/network/.venv \
 && /app/network/.venv/bin/pip install --no-cache-dir -r /app/locks/network.txt

COPY src /app/src
COPY network /app/network
COPY faults /app/faults
COPY docs/results/unseen3-2026-12-04.json /app/docs/results/

ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 CAUSEWAY_RUNS=/tmp/causeway-demo-runs
# PORT is set by the host (Render); CAUSEWAY_DEMO_TOKEN must be set as a secret.
CMD ["/app/.venv/bin/python", "-m", "causeway.demo_server", "--host", "0.0.0.0"]
