# Runs the server over stdio (for MCP directories that inspect servers in a container).
# The hosted version needs no install: https://mcp.zhukovskyi.space/<slug>/mcp
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -r app && chown -R app /app
USER app
CMD ["python", "server.py", "--stdio"]
