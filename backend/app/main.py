"""App entrypoint: FastAPI app + static frontend + scheduler."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import router
from app.config import ROOT
from app.db import init_db

FRONTEND_DIST = ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    from app.scheduler import start_scheduler, stop_scheduler
    start_scheduler()
    yield
    stop_scheduler()


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = FastAPI(
        title="mo-ex-cite",
        description=(
            "mo-ex-cite — трекер портфеля MOEX. Название читается трижды: "
            "**MOEX + Excite** (индекс, который воодушевляет), "
            "**moэ (もえ)** — милое/няшное (приятные цифры на счёте) и "
            "**mo… (もう)** — «да сколько уже» (про просадки)."
        ),
        lifespan=lifespan,
    )
    app.include_router(router)

    if FRONTEND_DIST.exists():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"),
                  name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            file = FRONTEND_DIST / full_path
            if full_path and file.exists() and file.is_file():
                return FileResponse(file)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app


app = create_app()
