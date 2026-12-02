# DummyJSON products API

The service fetches products from DummyJSON, validates them, and saves them in PostgreSQL. FastAPI serves the saved products and inventory analytics.

### Project structure

```text
src/ai_practice/
├── api/
│   ├── main.py         # FastAPI app, error handlers, server command
│   ├── routes.py       # GET /products and GET /analytics/inventory
│   └── schemas.py      # JSON response models
├── db/
│   ├── connection.py   # PostgreSQL configuration and SQLAlchemy engine
│   ├── tables.py       # Product table and constraints
│   └── products.py     # UPSERT, product listing, and analytics query
└── ingestion/
    ├── fetcher.py      # Fetch pages, validate products, save the batch
    └── scheduler.py    # Run ingestion every 10 minutes
migrations/             # Alembic environment and versioned schema changes
tests/
├── conftest.py         # Shared HTTP client and mocked DummyJSON fixtures
├── unit/               # Fetching, API errors, and scheduler tests
└── integration/        # PostgreSQL, migrations, and endpoint tests
```

Start with `api/routes.py` to follow an HTTP request into `db/products.py`. Start with `ingestion/fetcher.py` to follow the import process.

### Start the database

From the project root, create a local database password once and start PostgreSQL in Docker.

```sh
test -f .env || (umask 077 && printf 'PGPASSWORD=%s\n' "$(openssl rand -hex 24)" > .env)
docker compose up -d --wait db
uv run --env-file .env alembic upgrade head
```

Alembic manages the schema. The first migration also works with an existing Compose volume and keeps its product rows. Set `DATABASE_URL` in `.env` to use a different PostgreSQL database.

Run ingestion with the local database settings.

```sh
uv run --env-file .env ingest-products
```

The command logs the duration and the number of distinct product IDs inserted or updated. An existing ID counts as updated even when its values are identical. Invalid products are skipped with a warning. Each run saves `id`, `title`, `price`, and `stock` in a single transaction and updates existing IDs. The Docker volume keeps rows across container restarts.

Inspect the database after ingestion. The second query shows a sample of the saved rows.

```sh
docker compose exec db psql -U products -d products -c 'SELECT count(*) FROM products;'
docker compose exec db psql -U products -d products -c 'SELECT * FROM products ORDER BY id LIMIT 5;'
```

### Run scheduled ingestion

With PostgreSQL running, start a single scheduler process.

```sh
uv run --env-file .env schedule-ingestion
```

Ingestion starts immediately and runs every 10 minutes while the process is running. The scheduler skips a tick if its previous run is still active. A failed run is logged and the next tick stays scheduled. Press Ctrl+C to stop the scheduler.

### Read saved products over HTTP

Start FastAPI with PostgreSQL running and migrations applied.

```sh
uv run --env-file .env ai-practice
```

Open [API docs](http://127.0.0.1:8000/docs) to try both routes in your browser.

In another terminal, request the saved products.

```sh
curl -fsS http://127.0.0.1:8000/products
```

`GET /products` returns a JSON array ordered by product ID. Prices are decimal strings to preserve PostgreSQL `NUMERIC` precision. An empty table returns `[]`.

### Read inventory analytics

```sh
curl -fsS http://127.0.0.1:8000/analytics/inventory
```

The response includes `total_products`, `total_inventory_value` (the sum of price × stock), `average_product_price`, `low_stock_products` (stock below 10), and `top_products`. The top list contains up to five products with their ID, title, price, stock, and inventory value. It sorts by inventory value from highest to lowest, then by ID for ties.

Monetary values are decimal strings. For an empty table, the counts are zero, total inventory value is `"0"`, average product price is `null`, and the top list is `[]`.

### Use the fetcher from Python

The fetch function is also available on its own. It returns full product records with prices as Python `Decimal` values.

```sh
uv run python -c 'from ai_practice.ingestion.fetcher import fetch_products; print(fetch_products()[0])'
```

The three Python scripts at the project root also launch the API, ingestion, and scheduler using their previous commands.

### Run tests

Install Docker, uv, and make, then run the full suite from the project root.

```sh
make test
```

This starts PostgreSQL for tests on port 55433, installs locked dependencies through uv, and runs pytest. The test database uses temporary storage. Each integration test creates its own schema and applies the Alembic migrations. DummyJSON responses are mocked.

Choose a smaller suite or pass pytest options.

```sh
make test-unit
make test-integration
make test ARGS="-x"
make test-integration ARGS="-k inventory -v"
```

Unit tests run without Docker. Use `make` to list the commands.

The test container stays running for faster repeat runs. Remove it and its temporary data when finished.

```sh
make test-db-down
```

You can also run pytest directly. Set `TEST_DATABASE_URL` to use an existing PostgreSQL test database. Without it, pytest reports the database tests as skipped.
