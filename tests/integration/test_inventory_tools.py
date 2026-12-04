import json
from decimal import Decimal

import httpx
import pytest

from ai_practice.ai import gemini
from ai_practice.db import products


def product(product_id, title, *, stock=5, price="12.340000000000000001"):
    return {"id": product_id, "title": title, "price": Decimal(price), "stock": stock}


def public_product(row):
    return dict(row, price=format(row["price"], "f"))


def stored_values(row):
    return row["id"], row["title"], row["price"], row["stock"]


def test_search_uses_case_insensitive_substrings_and_returns_exact_prices(postgres):
    first = product(2, "Travel MUG set")
    second = product(8, "Blue mug", price="0.000000000000000007")
    products.store_products([second, product(4, "Travel cup"), first])

    assert products.search_products("mUg") == {
        "products": [public_product(first), public_product(second)],
        "truncated": False,
    }


@pytest.mark.parametrize(
    ("name", "matching_title", "different_title"),
    [
        ("50% off", "Mugs, 50% off", "Mugs, 50 points off"),
        ("part_7", "Spare PART_7", "Spare partA7"),
        (r"shelf\bin", r"Aisle Shelf\Bin", "Aisle Shelfbin"),
        ("rack/bin", "Aisle Rack/Bin", "Aisle Rackbin"),
        ("label='kid's; 50%'", "Mug label='Kid's; 50%'", "Mug label='Kid's; 50 points'"),
    ],
)
def test_search_treats_special_characters_as_literal_input(
    postgres, name, matching_title, different_title,
):
    matching = product(3, matching_title)
    different = product(1, different_title)
    products.store_products([matching, different])

    assert products.search_products(name) == {
        "products": [public_product(matching)],
        "truncated": False,
    }
    assert postgres.exec_driver_sql(
        "SELECT id, title, price, stock FROM products ORDER BY id"
    ).all() == [stored_values(different), stored_values(matching)]


@pytest.mark.parametrize("match_count", [20, 21])
def test_search_caps_ordered_matches_and_reports_an_extra_row(postgres, match_count):
    matches = [product(i, f"Mug {i}") for i in range(2, match_count + 2)]
    products.store_products([*reversed(matches), product(1, "Saucer")])

    assert products.search_products("mug") == {
        "products": [public_product(row) for row in matches[:20]],
        "truncated": match_count > 20,
    }


def test_low_stock_includes_zero_and_nine_and_orders_by_stock_then_id(postgres):
    first = product(5, "Sold out", stock=0, price="0")
    second = product(2, "Almost empty", stock=9)
    third = product(6, "Also almost empty", stock=9)
    stocked = product(1, "Stock at threshold", stock=10)
    over_threshold = product(8, "Well stocked", stock=11)
    products.store_products([third, second, stocked, over_threshold, first])

    assert products.get_low_stock() == {
        "products": [public_product(row) for row in (first, second, third)],
        "truncated": False,
    }
    assert postgres.exec_driver_sql(
        "SELECT id, title, price, stock FROM products ORDER BY id"
    ).all() == [
        stored_values(row) for row in (stocked, second, first, third, over_threshold)
    ]


@pytest.mark.parametrize("match_count", [20, 21])
def test_low_stock_caps_ordered_matches_and_reports_an_extra_row(postgres, match_count):
    matches = [
        product(i, f"Product {i}", stock=9 if i % 2 else 0)
        for i in range(2, match_count + 2)
    ]
    products.store_products([*reversed(matches), product(1, "Stock at threshold", stock=10)])
    expected = sorted(matches, key=lambda row: (row["stock"], row["id"]))[:20]

    assert products.get_low_stock() == {
        "products": [public_product(row) for row in expected],
        "truncated": match_count > 20,
    }


def test_inventory_tools_return_empty_results_when_no_rows_match(postgres):
    empty = {"products": [], "truncated": False}
    assert products.search_products("saucer") == empty
    assert products.get_low_stock() == empty

    products.store_products([product(1, "Travel cup", stock=10)])

    assert products.search_products("saucer") == empty
    assert products.get_low_stock() == empty


def test_ask_sends_real_postgres_search_result_to_gemini(client, postgres, monkeypatch):
    matching = product(11, "Aubergine Enamel Mug", stock=7)
    products.store_products([product(3, "Apricot Enamel Mug", stock=18), matching])
    monkeypatch.setenv("GEMINI_API_KEY", "test-only-key")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "5")
    real_client = gemini.genai.Client
    calls = []
    tool_call = {
        "id": "integration-search",
        "name": "search_products",
        "args": {"name": "AUBERGINE"},
    }

    def handle(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(200, json={"candidates": [{
                "content": {"role": "model", "parts": [{"functionCall": tool_call}]},
            }]})
        assert len(calls) == 2
        response_turn = body["contents"][-1]
        assert response_turn["role"] == "user"
        function_response = response_turn["parts"][0]["functionResponse"]
        assert function_response["name"] == tool_call["name"]
        assert function_response["id"] == tool_call["id"]
        result = function_response["response"]["output"]
        assert result == {"products": [public_product(matching)], "truncated": False}
        row = result["products"][0]
        answer = f"{row['title']} has {row['stock']} units in stock."
        return httpx.Response(200, json={"candidates": [{
            "content": {"role": "model", "parts": [{"text": answer}]},
        }]})

    def create_client(**kwargs):
        kwargs["http_options"].async_client_args = {"transport": httpx.MockTransport(handle)}
        return real_client(**kwargs)

    monkeypatch.setattr(gemini.genai, "Client", create_client)

    response = client.post("/ask", json={"question": "How many aubergine mugs are in stock?"})

    assert response.status_code == 200
    assert response.json() == {"answer": "Aubergine Enamel Mug has 7 units in stock."}
    assert len(calls) == 2
