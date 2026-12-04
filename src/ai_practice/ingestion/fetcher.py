import logging
from decimal import Decimal
from time import perf_counter

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import DBAPIError

from ai_practice.db.connection import database_error_message
from ai_practice.db.products import store_products

PRODUCTS_URL = "https://dummyjson.com/products"
PAGE_SIZE = 30
REQUEST_TIMEOUT = 10.0
logger = logging.getLogger(__name__)


class Product(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: int = Field(gt=0, strict=True)
    title: str = Field(pattern=r"\S", strict=True)
    price: Decimal = Field(ge=0, allow_inf_nan=False)
    stock: int = Field(ge=0, strict=True)
    category: str | None = Field(default=None, pattern=r"\S", strict=True)


def validate_product(item: object, position: int) -> dict | None:
    try:
        return Product.model_validate(item).model_dump(exclude_unset=True)
    except ValidationError as exc:
        fields = ", ".join(
            str(error["loc"][0]) if error["loc"] else "record"
            for error in exc.errors(include_input=False)
        )
        logger.warning("Skipping invalid product at position %d (%s)", position, fields)
        return None


def fetch_products() -> list[dict]:
    products = []
    offset = 0

    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        while True:
            response = client.get(
                PRODUCTS_URL, params={"limit": PAGE_SIZE, "skip": offset}
            )
            response.raise_for_status()
            data = response.json()
            page = data["products"]

            for position, item in enumerate(page, start=offset + 1):
                product = validate_product(item, position)
                if product is not None:
                    products.append(product)

            # Pagination counts every API record, including those rejected by validation.
            offset += len(page)
            if offset >= data["total"]:
                logger.info("Fetched %d products", offset)
                return products
            if not page:
                raise ValueError("DummyJSON returned an empty page before the reported total")


def run_ingestion() -> int:
    started = perf_counter()
    try:
        products = fetch_products()
        inserted, updated = store_products(products)
    except httpx.HTTPStatusError as exc:
        logger.error("DummyJSON returned HTTP %d for %s", exc.response.status_code, exc.request.url)
    except httpx.TimeoutException as exc:
        logger.error("DummyJSON request timed out for %s", exc.request.url)
    except httpx.RequestError as exc:
        logger.error("DummyJSON request failed for %s: %s", exc.request.url, exc)
    except (KeyError, TypeError, ValueError) as exc:
        logger.error("Invalid DummyJSON response: %s", exc)
    except DBAPIError as exc:
        logger.error("PostgreSQL write failed (%s)", database_error_message(exc))
    else:
        logger.info("Saved products to PostgreSQL (inserted=%d, updated=%d)", inserted, updated)
        return 0
    finally:
        logger.info("Ingestion duration %.3f seconds", perf_counter() - started)
    return 1


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return run_ingestion()


if __name__ == "__main__":
    raise SystemExit(main())
