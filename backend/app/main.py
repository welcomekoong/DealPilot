from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.router import router as api_router
from app.config import PROJECT_ROOT


def create_app() -> FastAPI:
    app = FastAPI(
        title="DealPilot Local API",
        version="0.4.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.include_router(api_router)

    dist_dir = PROJECT_ROOT / "frontend" / "dist"
    index_file = dist_dir / "index.html"
    assets_dir = dist_dir / "assets"
    if dist_dir.is_dir() and index_file.is_file():
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=Path(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> FileResponse:
            candidate = dist_dir / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_file)

    return app


app = create_app()
