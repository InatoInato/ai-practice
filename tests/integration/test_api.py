from decimal import Decimal


from ai_practice.db.products import store_products

SAMPLE_PRODUCT = {"id": 1, "title": "Sample product", "stock": 5}
INVENTORY_ROWS = [
    ("100", 0),
    ("23.000000000000000001", 9),
    ("17", 10),
    ("5", 40),
    ("20", 10),
    ("2.999999999999999999", 50),
    ("1", 149),
    ("7", 1),
]
TOP_PRODUCTS = [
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


def test_products_endpoint_lists_database_rows_in_id_order(client, postgres):
    empty = client.get("/products")
    assert empty.status_code == 200
    assert empty.json() == []

    store_products([
        dict(SAMPLE_PRODUCT, id=2, price=Decimal("0")),
        dict(SAMPLE_PRODUCT, price=Decimal("12.340000000000000001")),
    ])
    response = client.get("/products")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == [
        dict(SAMPLE_PRODUCT, price="12.340000000000000001"),
        dict(SAMPLE_PRODUCT, id=2, price="0"),
    ]


def test_inventory_analytics_aggregates_values_and_ranks_products(client, postgres):
    store_products([
        {"id": product_id, "title": f"Product {product_id}", "price": Decimal(price), "stock": stock}
        for product_id, (price, stock) in enumerate(INVENTORY_ROWS, start=1)
    ])
    response = client.get("/analytics/inventory")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    data = response.json()
    assert data["total_products"] == 8
    assert data["total_inventory_value"] == "1082.999999999999999959"
    assert Decimal(data["average_product_price"]) == Decimal("22")
    assert data["low_stock_products"] == 3
    assert data["top_products"] == TOP_PRODUCTS


def test_inventory_analytics_handles_an_empty_database(client, postgres):
    response = client.get("/analytics/inventory")

    assert response.status_code == 200
    assert response.json() == {
        "total_products": 0,
        "total_inventory_value": "0",
        "average_product_price": None,
        "low_stock_products": 0,
        "top_products": [],
    }
