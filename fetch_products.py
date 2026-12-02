import logging
from decimal import Decimal
from time import perf_counter

import httpx  # type: ignore
import psycopg
from pydantic import BaseModel, ConfigDict, Field, ValidationError  # type: ignore

from products_db import store_products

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
                try:
                    product = Product.model_validate(item)
                except ValidationError as exc:
                    fields = ", ".join(
                        str(error["loc"][0]) if error["loc"] else "record"
                        for error in exc.errors(include_input=False)
                    )
                    logger.warning("Skipping invalid product at position %d (%s)", position, fields)
                    continue
                products.append(product.model_dump())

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
    except psycopg.Error as exc:
        logger.error("PostgreSQL write failed (%s)", exc.diag.message_primary or type(exc).__name__)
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
