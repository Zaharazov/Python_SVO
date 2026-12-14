FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml ./
COPY src/ ./src/
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 school_lab

COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY data/assignments.json ./data/assignments.json

USER school_lab
EXPOSE 8000
ENTRYPOINT ["python", "-m", "school_lab.api.entrypoint"]