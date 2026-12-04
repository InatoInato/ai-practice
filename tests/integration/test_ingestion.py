import logging
from decimal import Decimal

import httpx
import psycopg
import pytest
from sqlalchemy.exc import IntegrityError

from ai_practice.db.products import store_products
from ai_practice.ingestion import fetcher

VALID_PRODUCT = {"id": 1, "title": "Sample product", "price": 19.99, "stock": 5}


def test_ingestion_upserts_only_valid_products(mock_api, postgres, caplog):
    api_products = [dict(VALID_PRODUCT), dict(VALID_PRODUCT, id=2, stock=-1)]
    mock_api(lambda request: httpx.Response(200, json={"products": api_products, "total": 2}))
    caplog.set_level(logging.INFO, logger=fetcher.__name__)

    assert fetcher.main() == 0
    assert postgres.exec_driver_sql("SELECT id, title, price, stock FROM products").all() == [
        (1, "Sample product", Decimal("19.99"), 5)
    ]

    api_products[0].update(title="Updated product", price="12.340000000000000001", stock=0)
    assert fetcher.main() == 0
    assert fetcher.main() == 0
    assert postgres.exec_driver_sql(
        "SELECT id, title, price, stock, pg_typeof(price)::text FROM products"
    ).all() == [(1, "Updated product", Decimal("12.340000000000000001"), 0, "numeric")]
    assert [message for message in caplog.messages if "inserted=" in message] == [
        "Saved products to PostgreSQL (inserted=1, updated=0)",
        "Saved products to PostgreSQL (inserted=0, updated=1)",
        "Saved products to PostgreSQL (inserted=0, updated=1)",
    ]
    assert sum(message.startswith("Ingestion duration ") for message in caplog.messages) == 3


def test_database_error_rolls_back_the_entire_batch(postgres):
    original = dict(VALID_PRODUCT, price=Decimal("19.99"))
    store_products([original])

    with pytest.raises(IntegrityError) as error:
        store_products([
            dict(original, title="Uncommitted update"),
            dict(original, id=2),
            dict(original, id=3, price=Decimal("-1")),
        ])

    assert isinstance(error.value.orig, psycopg.errors.CheckViolation)
    assert postgres.exec_driver_sql("SELECT id, title FROM products").all() == [(1, "Sample product")]


def test_database_upserts_repeated_ids_within_one_batch(postgres):
    first = dict(VALID_PRODUCT, price=Decimal("19.99"), tags=["sample"])
    last = dict(first, title="Last version", stock=3)

    assert store_products([first, last]) == (1, 0)
    assert postgres.exec_driver_sql("SELECT id, title, stock FROM products").all() == [
        (1, "Last version", 3)
    ]


def test_ingestion_stores_category_and_preserves_it_when_omitted(mock_api, postgres):
    api_product = dict(VALID_PRODUCT, category="furniture")
    mock_api(lambda request: httpx.Response(200, json={"products": [api_product], "total": 1}))

    assert fetcher.main() == 0
    assert postgres.exec_driver_sql("SELECT category FROM products").scalar_one() == "furniture"
    api_product["category"] = "Home-Goods"
    assert fetcher.main() == 0
    assert postgres.exec_driver_sql("SELECT category FROM products").scalar_one() == "Home-Goods"
    del api_product["category"]
    assert fetcher.main() == 0
    assert postgres.exec_driver_sql("SELECT category FROM products").scalar_one() == "Home-Goods"
