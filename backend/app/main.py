import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from app.api import admin, agent, crm, crm_monitor, ws
from app.core.db import create_all, get_engine
from app.core.runtime_config import get_runtime_config
from app.core.settings import get_settings
from app.services.realtime import hub

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    rc = get_runtime_config()
    if s.env in ("dev", "test") and s.database_url.startswith("sqlite"):
        await create_all()
    await hub.start(s.redis_url)
    tasks: list[asyncio.Task] = []
    if s.env != "test":
        tasks.append(asyncio.create_task(rc.watch(s.config_watch_seconds), name="config-watch"))
        if s.run_scheduler_in_api:
            from app.jobs import start_jobs

            tasks.extend(start_jobs())
    yield
    for t in tasks:
        t.cancel()
    await hub.stop()
    await get_engine().dispose()


def create_app() -> FastAPI:
    s = get_settings()
    s.check_production_secrets()
    app = FastAPI(
        title="Employee Monitoring API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs" if s.env != "prod" else None,
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"] if s.env == "dev" else [],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> Response:
        # FastAPI's own 422, but ASCII-escaped: it repeats the input, and half an emoji in it (not UTF-8) made the
        # answer itself fail (a 500).
        body = json.dumps({"detail": jsonable_encoder(exc.errors())}, ensure_ascii=True, separators=(",", ":"))
        return Response(body, status_code=422, media_type="application/json")

    # Config file changes are pushed to the laptops connected to this worker.
    get_runtime_config().on_change(ws.push_config_to_local_agents)

    app.include_router(agent.router)
    app.include_router(ws.router)
    app.include_router(crm.router)
    app.include_router(crm_monitor.router)
    app.include_router(crm.sso_router)
    app.include_router(admin.router)
    app.include_router(admin.files_router)
    if s.env in ("dev", "test") and s.crm_mode == "fake":
        from app.api import dev

        app.include_router(dev.router)

    @app.get("/api/health", tags=["health"])
    async def health():
        rc = get_runtime_config()
        return {"status": "ok", "config_version": rc.version, "config_error": str(rc.last_error) if rc.last_error else None}

    return app


app = create_app()
