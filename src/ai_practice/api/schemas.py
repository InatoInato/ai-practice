from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class ProductResponse(BaseModel):
    id: int
    title: str
    price: str
    stock: int


class InventoryProduct(ProductResponse):
    inventory_value: str


class InventoryAnalytics(BaseModel):
    total_products: int
    total_inventory_value: str
    average_product_price: str | None
    low_stock_products: int
    top_products: list[InventoryProduct]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]


class AskResponse(BaseModel):
    answer: str
