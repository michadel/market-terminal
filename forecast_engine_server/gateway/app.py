"""QuantGlass FastAPI Control Plane entrypoint & Walking Skeleton web shell."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import html
import json
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import httpx

from gateway.api import data as data_api
from gateway.api import health as health_api
from gateway.core.config import load_assets_config, load_models_registry
from gateway.core.data_feed import MarketDataService
from gateway.core.db import DuckDBStore

REPO_ROOT = Path(__file__).resolve().parents[1]

CONTENT_SECURITY_POLICY_REPORT_ONLY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "object-src 'none'; "
    "base-uri 'self'"
)


def serialize_initial_state_json(payload: dict[str, Any]) -> str:
    """Serialize initial state JSON safely for embedding inside HTML <script type='application/json'>."""
    return (
        json.dumps(payload, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def create_app(
    db_path: str | Path | None = None,
    assets_path: str | Path | None = None,
    registry_path: str | Path | None = None,
    sample_csv_path: str | Path | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Create and configure the QuantGlass FastAPI Control Plane application."""
    resolved_db = Path(db_path or os.getenv("QUANTGLASS_DB_PATH", str(REPO_ROOT / "data" / "quantglass.duckdb")))
    resolved_assets = Path(assets_path or os.getenv("QUANTGLASS_ASSETS_PATH", str(REPO_ROOT / "configs" / "assets.yaml")))
    resolved_registry = Path(
        registry_path or os.getenv("QUANTGLASS_REGISTRY_PATH", str(REPO_ROOT / "configs" / "models.registry.yaml"))
    )
    resolved_seed = Path(
        sample_csv_path or os.getenv("QUANTGLASS_SAMPLE_CSV", str(REPO_ROOT / "data" / "sample_ohlcv.csv"))
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        db_store = DuckDBStore(resolved_db)
        assets_cfg = load_assets_config(resolved_assets)
        models_reg = load_models_registry(resolved_registry)
        market_svc = MarketDataService(db=db_store, assets_config=assets_cfg, sample_csv_path=resolved_seed)
        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(120.0))

        app_instance.state.db = db_store
        app_instance.state.started_at = datetime.now(timezone.utc)
        app_instance.state.assets_config = assets_cfg
        app_instance.state.models_registry = models_reg
        app_instance.state.market_service = market_svc
        app_instance.state.http_client = client

        try:
            from gateway.core.registry import ModelRegistryManager

            app_instance.state.registry_manager = ModelRegistryManager(
                registry=models_reg,
                db=db_store,
                http_client=client,
                market_service=market_svc,
                registry_path=resolved_registry,
            )
        except ImportError:
            app_instance.state.registry_manager = None

        try:
            from gateway.core.vram_arbiter import VramArbiter, build_vram_probe

            probe_mode = os.getenv("QUANTGLASS_VRAM_PROBE", "auto").strip().lower()
            probe = build_vram_probe(probe_mode)
            快照 = probe.snapshot()
            logging.getLogger("gateway.vram").info(
                "VRAM 探測器 = %s（QUANTGLASS_VRAM_PROBE=%s）：source=%s total=%.2f MB, used=%.2f MB, free=%.2f MB",
                type(probe).__name__,
                probe_mode,
                快照.source,
                快照.total_mb,
                快照.used_mb,
                快照.free_mb,
            )
            app_instance.state.vram_arbiter = VramArbiter(
                http_client=client,
                probe=probe,
                max_vram_mb=models_reg.vram_budget_mb,
                safety_margin_mb=models_reg.safety_margin_mb,
            )
        except ImportError:
            app_instance.state.vram_arbiter = None

        try:
            yield
        finally:
            if owns_client:
                await client.aclose()
            for attr_name in ("pit_store", "strategy_candidate_registry"):
                resource = getattr(app_instance.state, attr_name, None)
                close_fn = getattr(resource, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
            db_store.close()

    application = FastAPI(
        title="QuantGlass Control Plane",
        version="0.1.0",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def _security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy-Report-Only"] = CONTENT_SECURITY_POLICY_REPORT_ONLY
        req_path = request.url.path
        if req_path == "/" or req_path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    application.include_router(health_api.router)
    application.include_router(data_api.router)

    web_dir = REPO_ROOT / "gateway" / "web"
    if web_dir.is_dir():
        application.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    try:
        from gateway.api import skeleton as skeleton_api

        application.include_router(skeleton_api.router)
    except ImportError:
        pass

    try:
        from gateway.api import evaluation as evaluation_api

        application.include_router(evaluation_api.router)
    except ImportError:
        pass

    try:
        from gateway.api import forecast as forecast_api

        application.include_router(forecast_api.router)
    except ImportError:
        pass

    try:
        from gateway.api import registry as registry_api

        application.include_router(registry_api.router)
    except ImportError:
        pass

    try:
        from gateway.api import workflow as workflow_api

        application.include_router(workflow_api.router)
    except ImportError:
        pass

    try:
        from gateway.api import advisor as advisor_api

        application.include_router(advisor_api.router)
    except ImportError:
        pass

    try:
        from gateway.api import strategy as strategy_api

        application.include_router(strategy_api.router)
    except ImportError:
        pass

    @application.get("/", response_class=HTMLResponse)
    async def root_status_shell(request: Request) -> HTMLResponse:
        summary = await asyncio.to_thread(request.app.state.db.count_ohlcv_summary)
        models_count = len(request.app.state.models_registry.models)
        initial_state = {
            "models_count": models_count,
            "vram_budget_mb": request.app.state.models_registry.vram_budget_mb,
            "ohlcv_summary": summary,
        }
        state_script = (
            '<script id="quantglass-initial-state" type="application/json">'
            + serialize_initial_state_json(initial_state)
            + "</script>"
        )
        index_path = REPO_ROOT / "gateway" / "web" / "index.html"
        if index_path.is_file():
            template_html = await asyncio.to_thread(index_path.read_text, encoding="utf-8")
            rendered = template_html.replace("<!-- QUANTGLASS_INITIAL_STATE -->", state_script)
            return HTMLResponse(content=rendered, status_code=200)

        rows_html = "".join(
            f"<tr><td>{html.escape(str(r['symbol']))}</td><td>{html.escape(str(r['timeframe']))}</td>"
            f"<td>{html.escape(str(r['bar_count']))}</td><td>{html.escape(str(r['min_timestamp']))}</td>"
            f"<td>{html.escape(str(r['max_timestamp']))}</td></tr>"
            for r in summary
        ) or "<tr><td colspan='5'>No cached bars yet</td></tr>"
        html = f"""<!DOCTYPE html>
<html lang="zh-Hant" data-bs-theme="dark">
<head><meta charset="utf-8" /><title>量析｜多模型統計預測工作台</title></head>
<body>{state_script}<table><tbody>{rows_html}</tbody></table></body>
</html>"""
        return HTMLResponse(content=html, status_code=200)

    return application


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("gateway.app:app", host="127.0.0.1", port=8800, reload=False)
