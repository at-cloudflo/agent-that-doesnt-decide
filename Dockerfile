# Two images, one on each side of the trust boundary.
#   docker build --target trusted-api  -t nexasupply/trusted-api .
#   docker build --target agent-runner -t nexasupply/agent-runner .
FROM python:3.12-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN useradd -m -u 10001 app

# Trusted API: facts, vault, DMN, execution, console. No LLM library, no model key.
FROM base AS trusted-api
RUN pip install "fastapi>=0.110" "uvicorn>=0.29" "httpx>=0.27" "pydantic>=2.6" "cryptography>=42" "pyDMNrules==1.4.5"
COPY src ./src
COPY data ./data
COPY decision-models ./decision-models
COPY policies ./policies
ENV PYTHONPATH=/app/src NEXA_DB_PATH=/app/var/nexasupply.db NEXA_DOCUMENT_DIR=/app/var/documents
RUN mkdir -p /app/var && chown -R app /app/var
USER app
EXPOSE 8080
CMD ["uvicorn", "--factory", "nexasupply.api:get_app", "--host", "0.0.0.0", "--port", "8080"]

# Agent runner: holds the model key. No enterprise data, database or credentials.
FROM base AS agent-runner
RUN pip install "fastapi>=0.110" "uvicorn>=0.29" "httpx>=0.27" "pydantic>=2.6" "google-adk[extensions]>=2.0" "mcp>=1.0"
COPY agent ./agent
ENV PYTHONPATH=/app
USER app
EXPOSE 8090
CMD ["uvicorn", "--factory", "agent.runner_service:get_app", "--host", "0.0.0.0", "--port", "8090"]
