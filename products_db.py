import os

import psycopg
from psycopg.rows import dict_row


DEFAULT_DATABASE_URL = "host=127.0.0.1 port=55432 dbname=products user=products"

UPSERT_PRODUCT = """
    INSERT INTO products (id, title, price, stock)
    VALUES (%(id)s, %(title)s, %(price)s, %(stock)s)
    ON CONFLICT (id) DO UPDATE SET
        title = EXCLUDED.title,
        price = EXCLUDED.price,
        stock = EXCLUDED.stock
"""

INVENTORY_ANALYTICS = """
    WITH most_valuable_products AS (
        SELECT id, title, price, stock, price * stock AS inventory_value
        FROM products
        ORDER BY inventory_value DESC, id
        LIMIT 5
    )
    SELECT
        count(*) AS total_products,
        COALESCE(sum(price * stock), 0)::text AS total_inventory_value,
        avg(price)::text AS average_product_price,
        count(*) FILTER (WHERE stock < 10) AS low_stock_products,
        (
            SELECT COALESCE(jsonb_agg(
                jsonb_build_object(
                    'id', id,
                    'title', title,
                    'price', price::text,
                    'stock', stock,
                    'inventory_value', inventory_value::text
                ) ORDER BY inventory_value DESC, id
            ), '[]'::jsonb)
            FROM most_valuable_products
        ) AS top_products
    FROM products
"""


def connect_db() -> psycopg.Connection:
    database_url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    return psycopg.connect(database_url, connect_timeout=5)


def store_products(products: list[dict]) -> tuple[int, int]:
    """Return the committed counts of distinct inserted and updated product IDs."""
    if not products:
        return 0, 0

    product_ids = list({product["id"] for product in products})
    with connect_db() as connection:
        with connection.cursor() as cursor:
            # Keep other writers from changing which IDs exist before the upserts.
            cursor.execute("LOCK TABLE products IN SHARE ROW EXCLUSIVE MODE")
            cursor.execute(
                "SELECT count(*) FROM products WHERE id = ANY(%s)", (product_ids,)
            )
            updated = cursor.fetchone()[0]
            cursor.executemany(UPSERT_PRODUCT, products)

    return len(product_ids) - updated, updated


def list_products() -> list[dict]:
    with connect_db() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT id, title, price, stock FROM products ORDER BY id")
            return cursor.fetchall()


def get_inventory_analytics() -> dict:
    with connect_db() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(INVENTORY_ANALYTICS)
            return cursor.fetchone()
