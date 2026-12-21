"""Health probe routes."""

from __future__ import annotations

from fastapi import APIRouter

from notifyflow import __version__

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Public liveness probe (readiness probe /ready is added in T-2)."""
    return {"status": "ok", "version": __version__}
