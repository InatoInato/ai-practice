from pydantic import BaseModel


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
