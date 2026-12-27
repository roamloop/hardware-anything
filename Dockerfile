FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src

RUN pip install --no-cache-dir --no-build-isolation . && \
    useradd --create-home --shell /bin/sh roamloop && \
    chown -R roamloop:roamloop /app

USER roamloop

ENTRYPOINT ["hw", "mcp"]
