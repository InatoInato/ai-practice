from decimal import Decimal
from typing import Annotated

from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, WithJsonSchema, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from ai_practice.db.products import (
    LOW_STOCK_THRESHOLD,
    TOOL_PRODUCT_LIMIT,
    get_inventory_analytics,
    get_low_stock,
    search_products,
)


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


SearchText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
Price = Annotated[
    Decimal, Field(ge=0, allow_inf_nan=False, max_digits=100),
    WithJsonSchema({"type": "number", "minimum": 0}),
]
Stock = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


class SearchArguments(NoArguments):
    name: SearchText | SkipJsonSchema[None] = Field(default=None, description="Literal text in the product title.")
    category: SearchText | SkipJsonSchema[None] = Field(
        default=None, description="Exact category slug, such as vehicle, smartphones, or furniture.",
    )
    min_price: Price | SkipJsonSchema[None] = Field(default=None, description="Lower price boundary.")
    max_price: Price | SkipJsonSchema[None] = Field(default=None, description="Upper price boundary.")
    min_stock: Stock | SkipJsonSchema[None] = Field(default=None, description="Lower stock boundary in units.")
    max_stock: Stock | SkipJsonSchema[None] = Field(default=None, description="Upper stock boundary in units.")
    min_price_inclusive: StrictBool = Field(default=True, description="False means price strictly greater than min_price.")
    max_price_inclusive: StrictBool = Field(default=True, description="False means price strictly less than max_price.")
    min_stock_inclusive: StrictBool = Field(default=True, description="False means stock strictly greater than min_stock.")
    max_stock_inclusive: StrictBool = Field(default=True, description="False means stock strictly less than max_stock.")

    @field_validator("name", "category", "min_price", "max_price", "min_stock", "max_stock", mode="before")
    @classmethod
    def validate_filter_value(cls, value: object) -> object:
        if value is None or isinstance(value, bool):
            raise ValueError("Omit unused filters and use real filter values")
        return value

    @field_validator("name", "category")
    @classmethod
    def validate_database_text(cls, value: str) -> str:
        if "\0" in value or any("\ud800" <= char <= "\udfff" for char in value):
            raise ValueError("Expected a PostgreSQL text value")
        return value

    @model_validator(mode="after")
    def validate_ranges(self) -> "SearchArguments":
        for field in ("min_price", "max_price", "min_stock", "max_stock"):
            if getattr(self, field) is None and f"{field}_inclusive" in self.model_fields_set:
                raise ValueError(f"A boundary flag requires {field}")
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price must be at most max_price")
        if self.min_stock is not None and self.max_stock is not None and self.min_stock > self.max_stock:
            raise ValueError("min_stock must be at most max_stock")
        return self


INVENTORY_TOOLS = {
    "get_inventory_stats": (
        "Get the product count, total inventory value, average price, low stock count, and top products by value.",
        NoArguments,
        get_inventory_analytics,
    ),
    "search_products": (
        "Find and count products by optional title, category, price, or stock filters. "
        "Use this for filtered inventory counts even if no title is specified. Combine filters in one call. "
        f"Returns total_count for every match and at most {TOOL_PRODUCT_LIMIT} sample rows. "
        "For above or below a threshold, pass the exact number and set the corresponding inclusive flag to false.",
        SearchArguments,
        search_products,
    ),
    "get_low_stock": (
        f"List up to {TOOL_PRODUCT_LIMIT} products with fewer than {LOW_STOCK_THRESHOLD} units, starting with the lowest stock.",
        NoArguments,
        get_low_stock,
    ),
}

TOOL_DECLARATIONS = types.Tool(function_declarations=[
    types.FunctionDeclaration(name=name, description=description, parameters_json_schema=arguments.model_json_schema())
    for name, (description, arguments, _) in INVENTORY_TOOLS.items()
])
