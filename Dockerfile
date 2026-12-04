FROM python:3.14-slim

RUN python -m pip install --no-cache-dir uv==0.13.5
ENV UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ ./src/
COPY alembic.ini ./
COPY migrations/ ./migrations/
RUN uv sync --locked --no-dev --no-editable

USER 10001:10001
CMD ["uvicorn", "ai_practice.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
