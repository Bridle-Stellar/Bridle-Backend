"""GET /metrics: Prometheus text exposition. See app/metrics.py for what is
measured. Requires an API key (X-API-Key or Authorization: Bearer), since
spend counts are operational data the public has no need for."""


from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from app.config import Settings
from app.deps import get_app_settings
from app.metrics import CONTENT_TYPE_LATEST, generate_latest

router = APIRouter(tags=["meta"])


@router.get(
    "/metrics",
    summary="Prometheus metrics",
    description="Returns Prometheus text exposition metrics when `METRICS_ENABLED=true` (requires API key auth). Returns 404 when disabled.",
    response_class=Response,
    responses={
        200: {
            "description": "Prometheus exposition text.",
            "content": {
                "text/plain": {
                    "example": "# HELP bridle_spend_decisions_total Spend decisions by status and reason\n# TYPE bridle_spend_decisions_total counter\n"
                }
            },
        },
        404: {"description": "Metrics endpoint is disabled."},
    },
)
async def metrics(settings: Settings = Depends(get_app_settings)) -> Response:
    if not settings.metrics_enabled:
        raise HTTPException(status_code=404, detail="Not Found")
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
