from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app.ai.embeddings import make_embedder
from app.api import alerts, auth, incidents, org, runbooks
from app.config import get_settings
from app.db import dispose, session_factory
from app.events import broker
from app.observability import RequestContext, configure_logging


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.embedder = make_embedder(get_settings())
    broker.start()
    yield
    await broker.stop()
    await dispose()


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="Sentinel API", version="1.0.0", lifespan=lifespan)
    app.add_middleware(RequestContext)
    for module in (auth, alerts, incidents, runbooks, org):
        app.include_router(module.router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """Process is up. Deliberately ignores the database, or an outage there would make
        the orchestrator restart every healthy pod."""
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(response: Response) -> dict[str, str]:
        try:
            async with session_factory()() as db:
                await db.execute(text("SELECT 1"))
        except Exception:
            response.status_code = 503
            return {"status": "database unavailable"}
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
