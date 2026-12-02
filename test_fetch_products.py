import logging
import os
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx  # type: ignore
import psycopg
import pytest  # type: ignore
from psycopg import sql
from psycopg.conninfo import make_conninfo

import fetch_products
import products_api
from products_db import store_products

VALID_PRODUCT = {"id": 1, "title": "Sample product", "price": 19.99, "stock": 5}


@pytest.fixture
def mock_api(monkeypatch):
    client_class = httpx.Client

    def install(handler):
        def create_client(**kwargs):
            return client_class(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(httpx, "Client", create_client)

    return install


@pytest.fixture
def postgres(monkeypatch):
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to run the PostgreSQL tests")

    schema = f"test_products_{uuid4().hex}"
    schema_name = sql.Identifier(schema)
    isolated_url = make_conninfo(database_url, options=f"-c search_path={schema}")
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema_name))
        try:
            with psycopg.connect(isolated_url) as connection:
                connection.execute(Path(__file__).with_name("schema.sql").read_text())
                connection.commit()
                monkeypatch.setenv("DATABASE_URL", isolated_url)
                yield connection
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema_name))


def test_fetches_all_pages_and_logs_total(mock_api, caplog):
    api_products = [dict(VALID_PRODUCT, id=product_id) for product_id in range(1, 66)]
    offsets = []

    def handler(request):
        offset = int(request.url.params["skip"])
        offsets.append(offset)
        assert request.method == "GET"
        assert request.url.path == "/products"
        assert request.url.params["limit"] == "30"
        assert set(request.extensions["timeout"].values()) == {10.0}
        return httpx.Response(
            200, json={"products": api_products[offset : offset + 30], "total": 65}
        )

    mock_api(handler)
    with caplog.at_level(logging.INFO, logger="fetch_products"):
        assert fetch_products.fetch_products() == [
            dict(product, price=Decimal("19.99")) for product in api_products
        ]

    assert offsets == [0, 30, 60]
    assert caplog.messages == ["Fetched 65 products"]


def test_continues_past_page_with_only_invalid_products(mock_api, caplog):
    valid_product = dict(VALID_PRODUCT, price=0, stock=0, tags=["sample"])
    pages = {0: [dict(VALID_PRODUCT, id=0)], 1: [valid_product]}

    def handler(request):
        offset = int(request.url.params["skip"])
        return httpx.Response(200, json={"products": pages.pop(offset), "total": 2})

    mock_api(handler)
    with caplog.at_level(logging.INFO, logger="fetch_products"):
        products = fetch_products.fetch_products()

    assert products == [dict(valid_product, price=Decimal("0"))]
    assert isinstance(products[0]["price"], Decimal)
    assert pages == {}
    assert caplog.messages == ["Skipping invalid product at position 1 (id)", "Fetched 2 products"]


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("id", -1),
        ("id", 1.5),
        ("id", "1"),
        ("id", True),
        ("title", ""),
        ("title", " \t\n"),
        ("title", 123),
        ("price", -0.01),
        ("price", "invalid"),
        ("price", "Infinity"),
        ("stock", -1),
        ("stock", 1.5),
        ("stock", False),
    ],
)
def test_skips_and_logs_invalid_product(mock_api, caplog, field, invalid_value):
    invalid_product = dict(VALID_PRODUCT, **{field: invalid_value})
    mock_api(lambda request: httpx.Response(200, json={"products": [invalid_product], "total": 1}))

    assert fetch_products.fetch_products() == []

    assert caplog.record_tuples == [
        ("fetch_products", logging.WARNING, f"Skipping invalid product at position 1 ({field})")
    ]


def test_empty_catalog_returns_empty_list_and_logs_zero(mock_api, caplog):
    offsets = []

    def handler(request):
        offset = int(request.url.params["skip"])
        assert offset == 0
        offsets.append(offset)
        return httpx.Response(200, json={"products": [], "total": 0})

    mock_api(handler)
    with caplog.at_level(logging.INFO, logger="fetch_products"):
        assert fetch_products.fetch_products() == []

    assert offsets == [0]
    assert caplog.messages == ["Fetched 0 products"]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (httpx.Response(500), "HTTP 500"),
        (httpx.ReadTimeout("read timed out"), "request timed out"),
        (httpx.ConnectError("connection failed"), "request failed"),
        (httpx.Response(200, json={"products": [], "total": 2}), "empty page"),
    ],
    ids=["http-500", "timeout", "network-error", "incomplete-results"],
)
def test_cli_reports_failure_after_first_page(mock_api, caplog, failure, message):
    def handler(request):
        if request.url.params["skip"] == "0":
            return httpx.Response(200, json={"products": [VALID_PRODUCT], "total": 2})
        if isinstance(failure, httpx.RequestError):
            raise type(failure)(str(failure), request=request)
        return failure

    mock_api(handler)
    with caplog.at_level(logging.INFO, logger="fetch_products"):
        assert fetch_products.main() == 1

    errors = [record.message for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert message in errors[0]
    assert caplog.messages[-1].startswith("Ingestion duration ")


def test_ingestion_upserts_only_valid_products(mock_api, postgres, caplog):
    api_products = [dict(VALID_PRODUCT), dict(VALID_PRODUCT, id=2, stock=-1)]
    mock_api(lambda request: httpx.Response(200, json={"products": api_products, "total": 2}))
    caplog.set_level(logging.INFO, logger="fetch_products")

    assert fetch_products.main() == 0
    assert postgres.execute("SELECT id, title, price, stock FROM products").fetchall() == [
        (1, "Sample product", Decimal("19.99"), 5)
    ]

    api_products[0].update(title="Updated product", price="12.340000000000000001", stock=0)
    assert fetch_products.main() == 0
    assert fetch_products.main() == 0
    assert postgres.execute(
        "SELECT id, title, price, stock, pg_typeof(price)::text FROM products"
    ).fetchall() == [(1, "Updated product", Decimal("12.340000000000000001"), 0, "numeric")]
    assert [message for message in caplog.messages if "inserted=" in message] == [
        "Saved products to PostgreSQL (inserted=1, updated=0)",
        "Saved products to PostgreSQL (inserted=0, updated=1)",
        "Saved products to PostgreSQL (inserted=0, updated=1)",
    ]
    assert sum(message.startswith("Ingestion duration ") for message in caplog.messages) == 3


def test_database_error_rolls_back_the_entire_batch(postgres):
    original = dict(VALID_PRODUCT, price=Decimal("19.99"))
    store_products([original])

    with pytest.raises(psycopg.errors.CheckViolation):
        store_products([
            dict(original, title="Uncommitted update"),
            dict(original, id=2),
            dict(original, id=3, price=Decimal("-1")),
        ])

    assert postgres.execute("SELECT id, title FROM products").fetchall() == [(1, "Sample product")]


def test_products_endpoint_lists_database_rows_in_id_order(postgres):
    transport = httpx.WSGITransport(app=products_api.application)
    with httpx.Client(transport=transport, base_url="http://test") as client:
        empty = client.get("/products")
        assert empty.status_code == 200
        assert empty.json() == []

        store_products([
            dict(VALID_PRODUCT, id=2, price=Decimal("0")),
            dict(VALID_PRODUCT, price=Decimal("12.340000000000000001")),
        ])
        response = client.get("/products")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == [
        dict(VALID_PRODUCT, price="12.340000000000000001"),
        dict(VALID_PRODUCT, id=2, price="0"),
    ]


def test_inventory_analytics_aggregates_values_and_ranks_products(postgres):
    prices_and_stock = [
        ("100", 0),
        ("23.000000000000000001", 9),
        ("17", 10),
        ("5", 40),
        ("20", 10),
        ("2.999999999999999999", 50),
        ("1", 149),
        ("7", 1),
    ]
    store_products([
        {"id": product_id, "title": f"Product {product_id}", "price": Decimal(price), "stock": stock}
        for product_id, (price, stock) in enumerate(prices_and_stock, start=1)
    ])

    transport = httpx.WSGITransport(app=products_api.application)
    with httpx.Client(transport=transport, base_url="http://test") as client:
        response = client.get("/analytics/inventory")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    data = response.json()
    assert data["total_products"] == 8
    assert data["total_inventory_value"] == "1082.999999999999999959"
    assert Decimal(data["average_product_price"]) == Decimal("22")
    assert data["low_stock_products"] == 3
    assert data["top_products"] == [
        {
            "id": 2,
            "title": "Product 2",
            "price": "23.000000000000000001",
            "stock": 9,
            "inventory_value": "207.000000000000000009",
        },
        {"id": 4, "title": "Product 4", "price": "5", "stock": 40, "inventory_value": "200"},
        {"id": 5, "title": "Product 5", "price": "20", "stock": 10, "inventory_value": "200"},
        {"id": 3, "title": "Product 3", "price": "17", "stock": 10, "inventory_value": "170"},
        {
            "id": 6,
            "title": "Product 6",
            "price": "2.999999999999999999",
            "stock": 50,
            "inventory_value": "149.999999999999999950",
        },
    ]


def test_inventory_analytics_handles_an_empty_database(postgres):
    transport = httpx.WSGITransport(app=products_api.application)
    with httpx.Client(transport=transport, base_url="http://test") as client:
        response = client.get("/analytics/inventory")

    assert response.status_code == 200
    assert response.json() == {
        "total_products": 0,
        "total_inventory_value": "0",
        "average_product_price": None,
        "low_stock_products": 0,
        "top_products": [],
    }


@pytest.mark.parametrize(
    ("path", "read_function"),
    [("/products", "list_products"), ("/analytics/inventory", "get_inventory_analytics")],
)
def test_endpoints_handle_routes_and_database_failure(monkeypatch, path, read_function):
    def database_unavailable():
        raise psycopg.OperationalError()

    monkeypatch.setattr(products_api, read_function, database_unavailable)
    transport = httpx.WSGITransport(app=products_api.application)
    with httpx.Client(transport=transport, base_url="http://test") as client:
        assert client.get("/unknown").status_code == 404
        unsupported = client.post(path)
        assert unsupported.status_code == 405
        assert unsupported.headers["allow"] == "GET"
        unavailable = client.get(path)

    assert unavailable.status_code == 503
    assert unavailable.json() == {"error": "Database unavailable"}
