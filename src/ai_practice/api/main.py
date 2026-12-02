import logging

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException

from ai_practice.api.routes import router
from ai_practice.db.connection import database_error_message

app = FastAPI(title="Products API", redirect_slashes=False)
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


def main() -> None:
    uvicorn.run("ai_practice.api.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
