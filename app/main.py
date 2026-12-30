"""FastAPI application: wiring, CORS, error shape, routers."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import make_pool
from app.emails import build_mailer
from app.errors import ApiError, api_error_handler, validation_error_handler
from app.flutterwave import Flutterwave
from app.routers import admin, admin_auth, admin_ops, admin_owner, auth, checkout, complaints, me, public, reviews, shipping
from app.storage import Storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = make_pool(settings.database_url, settings.db_pool_max)
        pool.open(wait=True, timeout=30)
        app.state.pool = pool
        app.state.mailer = build_mailer(settings)
        app.state.storage = Storage(settings.supabase_url, settings.supabase_service_role_key)
        app.state.flutterwave = Flutterwave(settings.flutterwave_secret_key, settings.flutterwave_base_url)
        try:
            yield
        finally:
            pool.close()

    app = FastAPI(
        title="Bamsthetics.ng API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs" if not settings.is_production else None,
        redoc_url=None,
        openapi_url="/openapi.json" if not settings.is_production else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,  # the session cookie must be sent cross-site
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Requested-With"],
    )
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        from fastapi.responses import JSONResponse

        logging.getLogger("bams").exception("unhandled error: %s", exc)
        return JSONResponse({"error": "Something went wrong on our side. Please try again."}, status_code=500)

    for module in (public, auth, me, checkout, complaints, reviews, shipping, admin_auth, admin_ops, admin, admin_owner):
        app.include_router(module.router)
    return app


app = create_app()
