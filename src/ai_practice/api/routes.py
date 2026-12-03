from fastapi import APIRouter

from ai_practice.ai.gemini import ask
from ai_practice.api.schemas import AskRequest, AskResponse, InventoryAnalytics, ProductResponse
from ai_practice.db.products import get_inventory_analytics, list_products

router = APIRouter()


@router.get("/products", response_model=list[ProductResponse])
def products() -> list[dict]:
    return [dict(row, price=format(row["price"], "f")) for row in list_products()]


@router.get("/analytics/inventory", response_model=InventoryAnalytics)
def inventory_analytics() -> dict:
    return get_inventory_analytics()


@router.post("/ask", response_model=AskResponse)
async def ask_question(request: AskRequest) -> AskResponse:
    return AskResponse(answer=await ask(request.question))
