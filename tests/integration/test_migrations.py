from decimal import Decimal

from alembic import command

LEGACY_PRODUCTS_TABLE = """
    CREATE TABLE products (
        id BIGINT PRIMARY KEY CHECK (id > 0),
        title TEXT NOT NULL,
        price NUMERIC NOT NULL CHECK (price >= 0 AND price < 'Infinity'::NUMERIC),
        stock BIGINT NOT NULL CHECK (stock >= 0)
    )
"""


def test_initial_migration_keeps_existing_products(postgres_engine, migration_config):
    with postgres_engine.begin() as connection:
        connection.exec_driver_sql(LEGACY_PRODUCTS_TABLE)
        connection.exec_driver_sql("INSERT INTO products VALUES (1, 'Saved before Alembic', 19.99, 5)")

    command.upgrade(migration_config, "head")
    command.check(migration_config)

    with postgres_engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id, title, price, stock, category FROM products").one() == (
            1, "Saved before Alembic", Decimal("19.99"), 5, None
        )
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == (
            "0002_product_category"
        )
