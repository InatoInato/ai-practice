from typing import Annotated

from google.genai import types
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from ai_practice.db.products import (
    LOW_STOCK_THRESHOLD,
    TOOL_PRODUCT_LIMIT,
    get_inventory_analytics,
    get_low_stock,
    search_products,
)


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArguments(NoArguments):
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]

    @field_validator("name")
    @classmethod
    def validate_database_text(cls, value: str) -> str:
        if "\0" in value or any("\ud800" <= char <= "\udfff" for char in value):
            raise ValueError("Expected a PostgreSQL text value")
        return value


INVENTORY_TOOLS = {
    "get_inventory_stats": (
        "Get the product count, total inventory value, average price, low stock count, and top products by value.",
        NoArguments,
        get_inventory_analytics,
    ),
    "search_products": (
        f"Find up to {TOOL_PRODUCT_LIMIT} products whose title contains the given literal text, ignoring case.",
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
