import logging
import asyncio

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.logging_config import setup_logging
from app.schemas import Category, MonitoringWindow, WatchRequest, WatchResult

settings = get_settings()
setup_logging(settings.log_level)
logger = logging.getLogger(__name__)
_watch_run_lock = asyncio.Lock()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, version="0.1.0")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,   # only our own frontend, not "*"
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "app": settings.app_name, "environment": settings.environment}

    @app.get("/api/config-check")
    def config_check() -> dict:
        """Reports WHETHER keys are set (true/false). It never returns the keys themselves."""
        return {
            "llm_provider": settings.llm_provider,
            "provider_display_name": settings.provider_display_name,
            "llm_ready": settings.llm_ready,
            "fallback_ready": True,
            "max_articles_per_company": 1,
            "groq_max_concurrency": settings.groq_max_concurrency,
            "outbound_proxy_ready": bool(settings.outbound_proxy_url),
            "search_provider": settings.search_provider,
            "search_ready": settings.search_ready,
            "windows": [w.value for w in MonitoringWindow],
            "categories": [c.value for c in Category],
        }

    @app.post("/api/watch", response_model=WatchResult)
    async def watch(request: WatchRequest) -> WatchResult:
        """Run one complete competitor watch and return evidence-linked results."""
        if _watch_run_lock.locked():
            raise HTTPException(status_code=409, detail="A watch run is already in progress. Wait for it to finish.")
        from app.pipeline import run_watch
        async with _watch_run_lock:
            try:
                return await run_watch(request, settings=settings)
            except Exception as exc:
                logger.exception("Watch run failed")
                raise HTTPException(status_code=502, detail="Watch run failed; check server logs and provider configuration.") from exc

    logger.info("App created (env=%s)", settings.environment)
    return app


app = create_app()
