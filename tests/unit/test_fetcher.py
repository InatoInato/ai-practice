import logging
from decimal import Decimal

import httpx
import pytest

from ai_practice.ingestion import fetcher

VALID_PRODUCT = {"id": 1, "title": "Sample product", "price": 19.99, "stock": 5}
INVALID_FIELDS = [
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
]
FETCH_FAILURES = [
    pytest.param(httpx.Response(500), "HTTP 500", id="http-500"),
    pytest.param(httpx.ReadTimeout("read timed out"), "request timed out", id="timeout"),
    pytest.param(httpx.ConnectError("connection failed"), "request failed", id="network-error"),
    pytest.param(httpx.Response(200, json={"products": [], "total": 2}), "empty page", id="incomplete-results"),
]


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
    with caplog.at_level(logging.INFO, logger=fetcher.__name__):
        assert fetcher.fetch_products() == [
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
    with caplog.at_level(logging.INFO, logger=fetcher.__name__):
        products = fetcher.fetch_products()

    assert products == [dict(valid_product, price=Decimal("0"))]
    assert isinstance(products[0]["price"], Decimal)
    assert pages == {}
    assert caplog.messages == ["Skipping invalid product at position 1 (id)", "Fetched 2 products"]


@pytest.mark.parametrize(("field", "invalid_value"), INVALID_FIELDS)
def test_skips_and_logs_invalid_product(mock_api, caplog, field, invalid_value):
    invalid_product = dict(VALID_PRODUCT, **{field: invalid_value})
    mock_api(lambda request: httpx.Response(200, json={"products": [invalid_product], "total": 1}))

    assert fetcher.fetch_products() == []

    assert caplog.record_tuples == [
        (fetcher.__name__, logging.WARNING, f"Skipping invalid product at position 1 ({field})")
    ]


def test_empty_catalog_returns_empty_list_and_logs_zero(mock_api, caplog):
    offsets = []

    def handler(request):
        offset = int(request.url.params["skip"])
        assert offset == 0
        offsets.append(offset)
        return httpx.Response(200, json={"products": [], "total": 0})

    mock_api(handler)
    with caplog.at_level(logging.INFO, logger=fetcher.__name__):
        assert fetcher.fetch_products() == []

    assert offsets == [0]
    assert caplog.messages == ["Fetched 0 products"]


@pytest.mark.parametrize(("failure", "message"), FETCH_FAILURES)
def test_cli_reports_failure_after_first_page(mock_api, caplog, failure, message):
    def handler(request):
        if request.url.params["skip"] == "0":
            return httpx.Response(200, json={"products": [VALID_PRODUCT], "total": 2})
        if isinstance(failure, httpx.RequestError):
            raise type(failure)(str(failure), request=request)
        return failure

    mock_api(handler)
    with caplog.at_level(logging.INFO, logger=fetcher.__name__):
        assert fetcher.main() == 1

    errors = [record.message for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert message in errors[0]
    assert caplog.messages[-1].startswith("Ingestion duration ")
