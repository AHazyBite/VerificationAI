"""FastAPI application. Reached only through the reverse proxy; publishes no port itself."""
from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import auth, office, runs
from app.core.config import get_settings
from app.core.logging import configure_logging, log_event

logger = logging.getLogger("api")

SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"),
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    settings.assert_safe_to_start()  # refuses production mode with default secrets

    app = FastAPI(title="Leesburg Verify", docs_url=None, redoc_url=None, openapi_url=None)
    # Routes are added flat (each router already carries its /api prefix) so the
    # route table is a plain list the role-coverage test can walk.
    for router in (auth.router, runs.router, office.router):
        app.router.routes.extend(router.routes)

    @app.get("/api/health", status_code=204)
    def health() -> Response:
        """Liveness only. Returns no data."""
        return Response(status_code=204)

    @app.middleware("http")
    async def harden(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:  # never leak details; never log the message
            error_id = uuid.uuid4().hex[:12]
            logger.error("unhandled_error", exc_info=exc,
                         extra={"fields": {"error_id": error_id, "method": request.method}})
            response = JSONResponse({"detail": "internal_error", "error_id": error_id}, status_code=500)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        route = request.scope.get("route")
        # The route template, never the raw URL (no IDs in query strings, no search text).
        log_event(logger, "request", method=request.method,
                  route=getattr(route, "path", "unmatched"), status=response.status_code,
                  user_id=getattr(request.state, "user_id", None))
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Field locations and messages only; submitted values are not echoed.
        errors = [{"loc": [str(p) for p in e.get("loc", [])], "msg": e.get("msg", "")} for e in exc.errors()]
        return JSONResponse({"detail": "validation_error", "errors": errors}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    return app


app = create_app()
