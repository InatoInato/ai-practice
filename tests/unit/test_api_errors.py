import psycopg
import pytest
from sqlalchemy.exc import OperationalError

from ai_practice.api import routes


@pytest.mark.parametrize(
    ("path", "read_function"),
    [("/products", "list_products"), ("/analytics/inventory", "get_inventory_analytics")],
)
def test_endpoints_handle_routes_and_database_failure(client, monkeypatch, path, read_function):
    def database_unavailable():
        raise OperationalError(None, None, psycopg.OperationalError())

    monkeypatch.setattr(routes, read_function, database_unavailable)
    unknown = client.get("/unknown")
    assert unknown.status_code == 404
    assert unknown.json() == {"error": "Not found"}
    unsupported = client.post(path)
    assert unsupported.status_code == 405
    assert unsupported.headers["allow"] == "GET"
    unavailable = client.get(path)

    assert unavailable.status_code == 503
    assert unavailable.json() == {"error": "Database unavailable"}
