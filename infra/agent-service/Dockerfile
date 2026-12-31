# The agent service, as Amazon Bedrock AgentCore Runtime expects it: POST /invocations and GET /ping on port 8080.
# Build from the project folder, see infra/README.md. For AgentCore add --platform linux/arm64.
FROM docker.io/library/python:3.13-slim AS packages
RUN pip install --no-cache-dir uv==0.9.4
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Exactly the versions in uv.lock, and only ready-made packages: nothing is compiled.
RUN uv sync --frozen --no-dev --extra bedrock --no-build --no-cache --link-mode copy

FROM docker.io/library/python:3.13-slim
RUN useradd --uid 1000 --create-home app
WORKDIR /app
COPY --from=packages /app/.venv .venv
COPY pyproject.toml ./
COPY backend backend
COPY configs configs
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 AGENT_SERVICE_URL=http://0.0.0.0:8080
USER 1000
EXPOSE 8080
CMD ["python", "-m", "backend.agent_service"]
