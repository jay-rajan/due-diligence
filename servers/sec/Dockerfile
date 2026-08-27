# Cloud Run image.
#
# The only thing that makes this deployable rather than local-only is the
# transport: stdio has no socket, so a stdio MCP server cannot be deployed
# anywhere. This runs the HTTP transport, on 0.0.0.0 and $PORT as Cloud Run
# requires, with stateless_http so any request can land on any instance.
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY sec_service/ sec_service/
COPY mcp_face/ mcp_face/
COPY config/ config/
RUN pip install --no-cache-dir .[redis]

# Cloud Run injects PORT. SEC_USER_AGENT must be set at deploy time; the
# service refuses to start without it rather than getting 403s from SEC.
ENV PORT=8080
EXPOSE 8080

# REDIS_URL is not optional in production: without it every instance keeps its
# own file cache on ephemeral disk, so N instances means N times the SEC
# traffic and a rate-limit ceiling breached N-fold.
CMD ["python", "-c", "from sec_service.entrypoints import mcp_http; mcp_http()"]
