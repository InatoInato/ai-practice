import json
import logging
from wsgiref.simple_server import make_server

import psycopg

from products_db import get_inventory_analytics, list_products


logger = logging.getLogger(__name__)


def json_response(start_response, status, payload, extra_headers=()):
    body = json.dumps(payload).encode("utf-8")
    start_response(
        status,
        [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            *extra_headers,
        ],
    )
    return [body]


def application(environ, start_response):
    path = environ["PATH_INFO"]
    if path not in {"/products", "/analytics/inventory"}:
        return json_response(start_response, "404 Not Found", {"error": "Not found"})
    if environ["REQUEST_METHOD"] != "GET":
        return json_response(
            start_response,
            "405 Method Not Allowed",
            {"error": "Method not allowed"},
            extra_headers=[("Allow", "GET")],
        )

    try:
        if path == "/products":
            payload = [
                dict(product, price=format(product["price"], "f")) for product in list_products()
            ]
        else:
            payload = get_inventory_analytics()
    except psycopg.Error as exc:
        logger.error("PostgreSQL read failed (%s)", exc.diag.message_primary or type(exc).__name__)
        return json_response(
            start_response, "503 Service Unavailable", {"error": "Database unavailable"}
        )

    return json_response(start_response, "200 OK", payload)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    with make_server("127.0.0.1", 8000, application) as server:
        logger.info("Serving the API at http://127.0.0.1:8000")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
