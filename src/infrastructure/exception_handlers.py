"""Todo erro da API sai como JSON com ``error``, ``detail`` e ``code``."""

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger


def _error(code: int, error: str, detail) -> JSONResponse:
    return JSONResponse(status_code=code, content={"error": error, "detail": detail, "code": code})


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    logger.warning("HTTP {} | {} {} | {}", exc.status_code, request.method, request.url.path, exc.detail)
    return _error(exc.status_code, "http_error", str(exc.detail))


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    logger.warning("Validation error | {} {} | {}", request.method, request.url.path, exc.errors())
    return _error(422, "validation_error", exc.errors())


async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.opt(exception=True).error("Unhandled exception | {} {}", request.method, request.url.path)
    return _error(500, "internal_error", "Erro interno do servidor. Consulte os logs para detalhes.")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, generic_exception_handler)
