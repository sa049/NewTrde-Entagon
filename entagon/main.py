import json
import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from entagon import __version__
from entagon.api import api_router
from entagon.config import get_settings
from entagon.db import get_session_factory
from entagon.errors import AppError
from entagon.services.catalog import seed_platforms

logger = logging.getLogger("entagon")
WEB_DIR = Path(__file__).resolve().parent / "web"


def _configure_logging() -> None:
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    _configure_logging()
    try:
        with get_session_factory()() as db:
            seed_platforms(db)
        logger.info(json.dumps({"event": "startup", "catalog": "seeded"}))
    except Exception as exc:  # noqa: BLE001 - server must start even before migrations
        logger.warning(
            json.dumps(
                {
                    "event": "startup_warning",
                    "detail": f"catalog seed skipped: {type(exc).__name__}: {exc}"[:300],
                    "hint": "run `alembic upgrade head`",
                }
            )
        )
    yield


class RateLimiter:
    """In-process sliding window, keyed by bearer token hash or client host."""

    def __init__(self, limit_per_minute: int) -> None:
        self.limit = limit_per_minute
        self.window = 60.0
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, now: float) -> tuple[bool, float]:
        bucket = self.hits[key]
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.limit:
            retry_after = max(0.0, self.window - (now - bucket[0]))
            return False, retry_after
        bucket.append(now)
        return True, 0.0


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Entagon API",
        version=__version__,
        description="AI trading bot for crypto and forex: balances, trades, summaries, news, bots.",
        lifespan=lifespan,
    )
    limiter = RateLimiter(settings.rate_limit_per_minute)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def observability_and_limits(request: Request, call_next):
        request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()

        token = request.headers.get("authorization", "")
        host = request.client.host if request.client else "unknown"
        ok, retry_after = limiter.check(token or f"ip:{host}", time.monotonic())
        if not ok:
            body = {
                "error": {
                    "code": "rate_limited",
                    "message": "Too many requests, slow down.",
                    "details": {"retry_after": round(retry_after, 2)},
                }
            }
            response = JSONResponse(
                body, status_code=429, headers={"Retry-After": str(int(retry_after) + 1)}
            )
            response.headers["X-Request-Id"] = request_id
            return response

        response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-Id"] = request_id
        logger.info(
            json.dumps(
                {
                    "event": "request",
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": duration_ms,
                }
            )
        )
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return JSONResponse(exc.body(), status_code=exc.status_code, headers=exc.headers or None)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        errors = [
            {
                "field": ".".join(str(part) for part in err.get("loc", []) if part != "body"),
                "message": err.get("msg", "invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            {
                "error": {
                    "code": "validation_error",
                    "message": "Request body or query parameters are invalid.",
                    "details": {"errors": errors},
                }
            },
            status_code=422,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException):
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed"}.get(
            exc.status_code, "http_error"
        )
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(
            {"error": {"code": code, "message": detail}}, status_code=exc.status_code
        )

    app.include_router(api_router, prefix="/api/v1")
    from entagon.api import health

    app.include_router(health.router)

    if WEB_DIR.is_dir():
        app.mount("/app", StaticFiles(directory=WEB_DIR, html=True), name="web")

        @app.get("/", include_in_schema=False)
        def desk_redirect() -> RedirectResponse:
            return RedirectResponse(url="/app/")

    return app


app = create_app()
