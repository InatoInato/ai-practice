.DEFAULT_GOAL := help

TEST_DATABASE_URL ?= postgresql://products_test:products_test@127.0.0.1:55433/products_test
GEMINI_MODEL ?= gemini-3.5-flash-lite
ARGS ?=

.PHONY: help run test test-unit test-integration test-db-up test-db-down

help:
	@printf '%s\n' \
		'make run               Start the API with Gemini Flash-Lite' \
		'make test              Run all tests, starting the test database' \
		'make test-unit         Run unit tests without Docker' \
		'make test-integration  Run PostgreSQL integration tests' \
		'make test-db-down      Remove the temporary test database' \
		'Add ARGS="-x -k name" to filter tests or stop on the first failure'

run:
	GEMINI_MODEL="$(GEMINI_MODEL)" uv run --locked --env-file .env ai-practice

test: test-db-up
	TEST_DATABASE_URL="$(TEST_DATABASE_URL)" uv run --locked pytest $(ARGS)

test-unit:
	uv run --locked pytest tests/unit $(ARGS)

test-integration: test-db-up
	TEST_DATABASE_URL="$(TEST_DATABASE_URL)" uv run --locked pytest tests/integration $(ARGS)

test-db-up:
	docker compose -f compose.test.yaml up -d --wait db-test

test-db-down:
	docker compose -f compose.test.yaml down
