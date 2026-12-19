FROM python:3.12-slim

LABEL io.modelcontextprotocol.server.name="io.github.demeyer1/api-brain-mcp" \
      org.opencontainers.image.source="https://github.com/demeyer1/autobot-gemini" \
      org.opencontainers.image.description="Budget-capped Gemini 4 MCP router with SQLite WAL daily cap, Flex -50% auto-throttling, async jobs, and checkpoints." \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app

COPY pyproject.toml requirements.lock README.md ./
COPY server.py engine.py ledger.py tools_local.py telemetry.py stop_telemetry_hook.py ./

RUN grep -v '^pytest' requirements.lock > /tmp/runtime-requirements.txt \
    && pip install --no-cache-dir -r /tmp/runtime-requirements.txt \
    && pip install --no-cache-dir --no-deps . \
    && rm -f /tmp/runtime-requirements.txt \
    && mkdir -p /data/checkpoints /data/jobs \
    && chmod 1777 /data /data/checkpoints /data/jobs

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    API_BRAIN_DB_PATH=/data/spend_ledger.db \
    API_BRAIN_CHECKPOINTS_DIR=/data/checkpoints \
    API_BRAIN_JOBS_DIR=/data/jobs

VOLUME ["/data"]

ENTRYPOINT ["autobot-api-brain-mcp"]
