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


@router.get("/metrics", summary="Prometheus metrics", response_class=Response)
async def metrics(settings: Settings = Depends(get_app_settings)) -> Response:
    if not settings.metrics_enabled:
        raise HTTPException(status_code=404, detail="Not Found")
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
