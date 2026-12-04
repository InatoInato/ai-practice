import logging
from importlib.metadata import version

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException

from ai_practice.ai.gemini import AskError
from ai_practice.api.routes import router
from ai_practice.db.connection import database_error_message

app = FastAPI(title="Products API", version=version("ai-practice"), redirect_slashes=False)
app.include_router(router)
logger = logging.getLogger(__name__)


@app.exception_handler(DBAPIError)
async def database_unavailable(_request: Request, exc: DBAPIError) -> JSONResponse:
    logger.error("PostgreSQL read failed (%s)", database_error_message(exc))
    return JSONResponse({"error": "Database unavailable"}, status_code=503)


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = "Not found" if exc.status_code == 404 else exc.detail
    return JSONResponse({"error": detail}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(AskError)
async def ask_error(_request: Request, exc: AskError) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    if request.url.path != "/ask":
        return await request_validation_exception_handler(request, exc)
    details = [
        {
            "loc": ("body",) if error["type"] == "extra_forbidden" else error["loc"],
            "msg": error["msg"],
            "type": error["type"],
        }
        for error in exc.errors()
    ]
    return JSONResponse({"error": "Invalid request", "details": details}, status_code=422)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    uvicorn.run("ai_practice.api.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
