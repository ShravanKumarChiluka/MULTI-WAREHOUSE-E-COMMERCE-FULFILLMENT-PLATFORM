# Multi-Warehouse E-Commerce Fulfillment Platform

M1 provides the FastAPI foundation, PostgreSQL/SQLAlchemy/Alembic wiring, and local Compose dependencies for Redis and RabbitMQ.

## Start with Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

The API is available at `http://localhost:8000`, health is `GET /health`, and Swagger is at `http://localhost:8000/docs`. Compose runs `alembic upgrade head` before starting the API.

## Local checks

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pytest
```

M2 and later application features are intentionally not included in this foundation commit.
