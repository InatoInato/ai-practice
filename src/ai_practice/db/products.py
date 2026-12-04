from sqlalchemy import BigInteger, any_, bindparam, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY, insert

from ai_practice.db import connection
from ai_practice.db.tables import products_table

LOW_STOCK_THRESHOLD = 10
TOOL_PRODUCT_LIMIT = 20

insert_product = insert(products_table)
UPSERT_PRODUCT = insert_product.on_conflict_do_update(
    index_elements=[products_table.c.id],
    set_={
        "title": insert_product.excluded.title,
        "price": insert_product.excluded.price,
        "stock": insert_product.excluded.stock,
    },
)

COUNT_EXISTING_PRODUCTS = select(func.count()).where(
    products_table.c.id == any_(bindparam("product_ids", type_=ARRAY(BigInteger)))
)

INVENTORY_ANALYTICS = text("""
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
        count(*) FILTER (WHERE stock < :low_stock_threshold) AS low_stock_products,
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
""")


def store_products(products: list[dict]) -> tuple[int, int]:
    """Return the committed counts of distinct inserted and updated product IDs."""
    if not products:
        return 0, 0

    rows = [
        {column.name: product[column.name] for column in products_table.columns}
        for product in products
    ]
    product_ids = list({row["id"] for row in rows})
    with connection.engine.begin() as database:
        # Keep other writers from changing which IDs exist before the upserts.
        database.execute(text("LOCK TABLE products IN SHARE ROW EXCLUSIVE MODE"))
        updated = database.execute(
            COUNT_EXISTING_PRODUCTS, {"product_ids": product_ids}
        ).scalar_one()
        database.execute(UPSERT_PRODUCT, rows)

    return len(product_ids) - updated, updated


def list_products() -> list[dict]:
    with connection.engine.connect() as database:
        rows = database.execute(select(products_table).order_by(products_table.c.id))
        return [dict(row) for row in rows.mappings()]


def get_inventory_analytics() -> dict:
    with connection.engine.connect() as database:
        row = database.execute(INVENTORY_ANALYTICS, {"low_stock_threshold": LOW_STOCK_THRESHOLD})
        return dict(row.mappings().one())


def search_products(name: str) -> dict:
    statement = (
        select(products_table)
        .where(products_table.c.title.icontains(name, autoescape=True))
        .order_by(products_table.c.id)
    )
    return _read_tool_products(statement)


def get_low_stock() -> dict:
    statement = (
        select(products_table)
        .where(products_table.c.stock < LOW_STOCK_THRESHOLD)
        .order_by(products_table.c.stock, products_table.c.id)
    )
    return _read_tool_products(statement)


def _read_tool_products(statement) -> dict:
    with connection.engine.connect() as database:
        rows = database.execute(statement.limit(TOOL_PRODUCT_LIMIT + 1)).mappings().all()
    return {
        "products": [dict(row, price=format(row["price"], "f")) for row in rows[:TOOL_PRODUCT_LIMIT]],
        "truncated": len(rows) > TOOL_PRODUCT_LIMIT,
    }
