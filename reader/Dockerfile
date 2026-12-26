FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd --system reader \
    && useradd --system --gid reader --home-dir /app reader

RUN pip install --no-cache-dir "psycopg[binary]>=3.2,<4"

COPY server.py database.py ./
COPY web/ ./web/

RUN mkdir -p /app/data \
    && chown -R reader:reader /app

USER reader

EXPOSE 8080
VOLUME ["/app/data"]

CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8080"]
