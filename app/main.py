from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.routers import auth, cards, feedback, pages, review, today, words
from app.templating import STATIC_DIR


def create_app() -> FastAPI:
    # A factory instead of a bare global lets tests build a fresh app
    # (with overridden settings/dependencies) without import-time side effects.
    settings = get_settings()
    # No interactive docs or OpenAPI schema in production: the code is public
    # anyway, but there's no reason to hand out a ready-made map of the API.
    production = settings.app_env == "production"
    app = FastAPI(
        title="Igeo Cards",
        debug=settings.app_env == "development",
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        # Liveness only: no DB or model calls, so the load balancer and the
        # post-deploy smoke test don't fail because a dependency is slow.
        return {"status": "ok", "version": settings.git_sha}

    app.include_router(auth.router)
    app.include_router(cards.router)
    app.include_router(review.router)
    app.include_router(today.router)
    app.include_router(words.router)
    app.include_router(feedback.router)
    app.include_router(pages.router)
    # Nginx adds caching and compression in production.
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
