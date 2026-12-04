# DummyJSON products API

The service fetches products from DummyJSON, validates them, and saves them in PostgreSQL. FastAPI serves the saved products and inventory analytics.

### Project structure

```text
src/ai_practice/
├── api/
│   ├── main.py         # FastAPI app, error handlers, server command
│   ├── routes.py       # Product, inventory, and /ask endpoints
│   └── schemas.py      # JSON response models
├── ai/
│   ├── config.py       # Gemini environment settings
│   ├── gemini.py       # SDK calls, manual tool execution, errors, usage logs
│   └── tools.py        # Inventory tool declarations and argument validation
├── db/
│   ├── connection.py   # PostgreSQL configuration and SQLAlchemy engine
│   ├── tables.py       # Product table and constraints
│   └── products.py     # UPSERT, product listing, and analytics query
├── ingestion/
│   ├── fetcher.py      # Fetch pages, validate products, save the batch
│   └── scheduler.py    # Run ingestion every 10 minutes
└── telegram_bot.py     # Long polling and async HTTP calls to /ask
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
make run
```

Open [API docs](http://127.0.0.1:8000/docs) to try the endpoints in your browser.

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

### Ask Gemini

Add these settings to your local `.env` file, using your API key and an available Gemini model ID.

```dotenv
GEMINI_API_KEY=your-api-key
GEMINI_MODEL=your-model-id
GEMINI_TIMEOUT_SECONDS=30
```

The key and model are required for `POST /ask`. The timeout defaults to 30 seconds per Gemini request. A tool question can make two Gemini requests and also wait for PostgreSQL. Restart the API after editing `.env`.

Use `make run` for the tested `gemini-3.5-flash-lite` model. This command sets the model before loading `.env`. To switch models, run `make run GEMINI_MODEL=your-model-id`. The default is defined in `Makefile`.

The direct command `uv run --env-file .env ai-practice` uses `GEMINI_MODEL` from `.env`. `src/ai_practice/ai/config.py` reads the environment setting.

```sh
make run
curl -fsS http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -d '{"question": "Which products are low in stock?"}'
```

The endpoint returns `{"answer": "..."}`. Questions must be nonempty strings. Gemini can answer directly or request one of three inventory tools using the [Google Gen AI SDK](https://googleapis.github.io/python-genai/).

| Tool | Arguments | Result |
| --- | --- | --- |
| `get_inventory_stats` | None | The same totals and top products as `/analytics/inventory`. |
| `search_products` | Optional `name`, `category`, `min_price`, `max_price`, `min_stock`, `max_stock` | All filters are combined. Title matches are literal substrings. Category matches the full slug. Both ignore case. |
| `get_low_stock` | None | Products with fewer than 10 units, ordered by stock, then ID. |

Search returns up to 20 products ordered by ID and a `total_count` covering all matches, even when results are truncated. No matches returns an empty list and a count of zero. Price and stock bounds include the specified number by default. Set the corresponding `*_inclusive` flag to `false` for a strict comparison. For example, prices above 10,000 use `{"min_price":10000,"min_price_inclusive":false}` with no name filter. Low stock results also contain up to 20 products.

Run `alembic upgrade head` on an existing database before running the new code. The category column is nullable so older products are preserved. Run the existing ingestion command to populate categories from DummyJSON for those products.

Python validates and runs the registered read query, then sends its result to Gemini along with the original question and Gemini's original tool request. Gemini uses that result to write the answer. The SDK's automatic function execution is disabled. Each `/ask` request can execute one tool at most, and each Gemini request makes one attempt.

Invalid HTTP input returns 422. Provider rate limits return 429 and timeouts return 504. Invalid tool requests, repeated tool requests, and failed or empty provider responses return 502. Database failures and invalid or missing settings return 503.

Logs record selected registered tools, execution status, tool latency, and overall latency and HTTP status. Request logs include token counts for each returned Gemini turn and totals where counts are available. Logs omit prompts, tool arguments, tool results, provider error bodies, answers, and API keys.

Run the mocked provider tests with `make test-unit ARGS="-k ask -v"`. Run `make test` for the full suite, including real PostgreSQL reads with Gemini mocked.

### Use the Telegram bot

The bot runs separately from FastAPI. It receives updates through Telegram long polling, checks the sender's numeric Telegram user ID, and sends authorized text to `POST /ask` over async HTTP. FastAPI still handles Gemini and PostgreSQL. The bot handles `/start` and `/help` locally, refreshes the typing indicator while it waits, and sends long answers as multiple plain text messages. It accepts private chats only.

Create a bot with [BotFather](https://core.telegram.org/bots/tutorial#obtain-your-bot-token) and set these values in your local `.env` file:

```dotenv
TELEGRAM_BOT_TOKEN=your-bot-token
TELEGRAM_ALLOWED_USER_IDS=123456789,987654321
```

Replace the example IDs with the numeric user IDs you want to allow. Both settings are required. Keep the token private and run only one poller per bot token. `ASK_TIMEOUT_SECONDS` defaults to 75 seconds for the entire `/ask` HTTP request. For a local process, `ASK_API_URL` defaults to `http://127.0.0.1:8000/ask`.

**Local process.** Start PostgreSQL and apply the migrations as shown above. Start FastAPI with `make run` in one terminal, then run the bot in a second terminal:

```sh
uv run --locked --env-file .env telegram-bot
```

**Docker Compose.** Configure the bot variables above plus `PGPASSWORD` and `GEMINI_API_KEY`. The optional `telegram` profile starts FastAPI and the bot alongside PostgreSQL. Apply migrations before starting the services:

```sh
docker compose up -d --wait db
docker compose --profile telegram run --rm --build api alembic upgrade head
docker compose --profile telegram up -d --build telegram-bot
docker compose logs -f telegram-bot
```

The bot container uses `http://api:8000/ask` on the Compose network. The API container does not publish a host port. In Telegram, open a private chat with your bot, send `/start`, then send a question from an allowed account.

Run `make test-unit ARGS="-k telegram_bot"` to test the bot with Telegram and the `/ask` HTTP endpoint mocked. No bot token or Gemini key is required for the tests.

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
