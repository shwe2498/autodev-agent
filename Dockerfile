FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ripgrep \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy project files
COPY pyproject.toml .
COPY autodev/ autodev/
COPY agent_card.json .

# Install Python package
RUN pip install --no-cache-dir -e .

# Default environment
ENV AUTODEV_TRANSPORT=sse
ENV AUTODEV_PORT=8080

# Health check
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:${AUTODEV_PORT}/health || exit 1

EXPOSE ${AUTODEV_PORT}

ENTRYPOINT ["autodev-mcp"]
CMD ["--transport", "sse", "--port", "8080"]
