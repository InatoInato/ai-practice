# DummyJSON product ingestion

From the project root, create a local database password once and start PostgreSQL in Docker.

```sh
test -f .env || (umask 077 && printf 'PGPASSWORD=%s\n' "$(openssl rand -hex 24)" > .env)
docker compose up -d --wait db
```

Run ingestion with the local database settings.

```sh
uv run --env-file .env fetch_products.py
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
uv run --env-file .env schedule_ingestion.py
```

Ingestion starts immediately and runs every 10 minutes while the process is running. The scheduler skips a tick if its previous run is still active. A failed run is logged and the next tick stays scheduled. Press Ctrl+C to stop the scheduler.

### Read saved products over HTTP

Start the local API with PostgreSQL running.

```sh
uv run --env-file .env products_api.py
```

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

### Run the fetcher and tests

The fetch function is also available on its own. It returns full product records with prices as Python `Decimal` values.

```sh
uv run python -c 'from fetch_products import fetch_products; print(fetch_products()[0])'
```

Run pytest with mocked HTTP responses.

```sh
uv run pytest -q
```

With PostgreSQL running, enable the PostgreSQL tests. They use temporary schemas and mock the external API.

```sh
TEST_DATABASE_URL='host=127.0.0.1 port=55432 dbname=products user=products' uv run --env-file .env pytest -q
```
