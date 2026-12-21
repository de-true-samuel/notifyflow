"""Controllable local webhook receiver for dev/test Compose profile (T-25, FR-11, FR-16).

Run with:
    uvicorn scripts.webhook_sink:app --host 0.0.0.0 --port 8090
    (or inside Docker with ./scripts mounted at /app/scripts)
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from notifyflow.reliability.webhook_signing import verify_webhook_signature


class ModeUpdateRequest(BaseModel):
    """Runtime fault-injection settings for the local webhook sink."""

    status: int = Field(default=200, ge=100, le=599)
    delay_seconds: float = Field(default=0.0, ge=0.0, le=60.0)
    retry_after: str | None = None
    redirect_url: str | None = None
    signing_secret: str | None = None


@dataclass
class SinkState:
    """Mutable in-memory state for a running dev webhook sink."""

    status: int = 200
    delay_seconds: float = 0.0
    retry_after: str | None = None
    redirect_url: str = "http://169.254.169.254/latest/meta-data/"
    signing_secret: str = ""
    received: list[dict[str, Any]] = field(default_factory=list)


def create_sink_app(*, signing_secret: str = "") -> FastAPI:
    """Build the controllable webhook receiver FastAPI application."""
    state = SinkState(signing_secret=signing_secret)
    app = FastAPI(title="NotifyFlow Dev Webhook Sink")
    app.state.sink = state

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/admin/mode")
    async def set_mode(body: ModeUpdateRequest) -> dict[str, Any]:
        state.status = body.status
        state.delay_seconds = body.delay_seconds
        state.retry_after = body.retry_after
        if body.redirect_url is not None:
            state.redirect_url = body.redirect_url
        if body.signing_secret is not None:
            state.signing_secret = body.signing_secret
        return {
            "status": state.status,
            "delay_seconds": state.delay_seconds,
            "retry_after": state.retry_after,
            "redirect_url": state.redirect_url,
            "signature_check_enabled": bool(state.signing_secret),
        }

    @app.get("/admin/received")
    async def list_received() -> dict[str, Any]:
        return {"count": len(state.received), "items": state.received}

    @app.delete("/admin/received")
    async def clear_received() -> dict[str, int]:
        cleared = len(state.received)
        state.received.clear()
        return {"cleared": cleared}

    @app.post("/webhook", response_model=None)
    async def receive_webhook(request: Request) -> JSONResponse | RedirectResponse:
        raw_body = await request.body()
        headers = dict(request.headers)
        sig_header = headers.get("x-signature")
        ts_header = headers.get("x-timestamp")

        signature_valid: bool | None = None
        if state.signing_secret and sig_header is not None and ts_header is not None:
            signature_valid = verify_webhook_signature(
                state.signing_secret,
                raw_body,
                timestamp_header=ts_header,
                signature_header=sig_header,
            )
        elif state.signing_secret:
            signature_valid = False

        state.received.append(
            {
                "headers": headers,
                "raw_body": raw_body.decode("utf-8", errors="replace"),
                "signature_valid": signature_valid,
            }
        )

        if state.delay_seconds > 0:
            await asyncio.sleep(state.delay_seconds)

        if state.status in (301, 302, 303, 307, 308):
            return RedirectResponse(url=state.redirect_url, status_code=state.status)

        resp_headers: dict[str, str] = {}
        if state.retry_after is not None:
            resp_headers["Retry-After"] = state.retry_after

        return JSONResponse(
            status_code=state.status,
            content={"received": True, "signature_valid": signature_valid},
            headers=resp_headers,
        )

    return app


app = create_sink_app(signing_secret=os.environ.get("WEBHOOK_SINK_SECRET", ""))
