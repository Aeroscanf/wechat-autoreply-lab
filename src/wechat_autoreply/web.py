"""Loopback-only FastAPI operations console."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from wechat_autoreply.application.console_service import ConsoleService
from wechat_autoreply.infrastructure.credentials import CredentialStoreError

_TEMPLATE_DIRECTORY = Path(__file__).with_name("templates")
_LOOPBACK_HOST = "127.0.0.1"


def create_app(service: ConsoleService | None = None) -> FastAPI:
    """Create a same-origin console that is deliberately inaccessible over LAN."""

    console = service or ConsoleService()
    templates = Jinja2Templates(directory=str(_TEMPLATE_DIRECTORY))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        console.stop()

    app = FastAPI(title="WeChat AutoReply Lab", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.console_service = console

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {"title": "微信自动回复控制台"},
        )

    @app.get("/api/status")
    async def status():
        return console.status()

    @app.get("/api/configuration")
    async def configuration():
        return console.configuration()

    @app.get("/api/health")
    async def health():
        return console.health()

    @app.get("/api/audit")
    async def audit(limit: int = 100):
        try:
            return {"items": console.audit(limit=limit)}
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.post("/api/runtime/start")
    async def start():
        return {"started": _call(console.start), "status": console.status()}

    @app.post("/api/runtime/stop")
    async def stop():
        return {"stopped": _call(console.stop), "status": console.status()}

    @app.post("/api/runtime/pause")
    async def pause():
        _call(console.pause)
        return console.status()

    @app.post("/api/runtime/resume")
    async def resume():
        _call(console.resume)
        return console.status()

    @app.put("/api/runtime")
    async def save_runtime(request: Request):
        return _call(console.save_runtime, **await _payload(request))

    @app.put("/api/whitelist")
    async def replace_whitelist(request: Request):
        payload = await _payload(request)
        conversations = payload.get("conversations")
        if not isinstance(conversations, list):
            raise HTTPException(status_code=400, detail="conversations must be a list")
        return {"conversations": _call(console.replace_whitelist, conversations)}

    @app.post("/api/rules")
    async def save_rule(request: Request):
        rule = _call(console.save_rule, await _payload(request))
        return {
            "name": rule.name,
            "priority": rule.priority,
            "conversation_ids": sorted(rule.conversation_ids or ()),
            "keywords": list(rule.keywords),
            "reply_text": rule.reply_text,
        }

    @app.delete("/api/rules/{name}")
    async def delete_rule(name: str):
        return {"deleted": _call(console.delete_rule, name)}

    @app.put("/api/rules/order")
    async def reorder_rules(request: Request):
        payload = await _payload(request)
        names = payload.get("names")
        if not isinstance(names, list):
            raise HTTPException(status_code=400, detail="names must be a list")
        _call(console.reorder_rules, names)
        return {"ok": True}

    @app.put("/api/model")
    async def save_model(request: Request):
        return _call(console.save_model, await _payload(request))

    @app.post("/api/simulate")
    async def simulate(request: Request):
        payload = await _payload(request)
        return _call(
            console.simulate,
            conversation=_require_payload_text(payload, "conversation"),
            text=_require_payload_text(payload, "text"),
        )

    return app


def run_console(
    *,
    database_path: str | Path = "data/wechat_autoreply.db",
    control_path: str | Path = "data/runtime-control.json",
    port: int = 8765,
) -> None:
    """Run the console on the local loopback interface only."""

    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be an integer between 1 and 65535")
    service = ConsoleService(database_path=database_path, control_path=control_path)
    uvicorn.run(create_app(service), host=_LOOPBACK_HOST, port=port, log_level="info")


async def _payload(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except ValueError as error:
        raise HTTPException(status_code=400, detail="request body must be JSON") from error
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="request body must be an object")
    return payload


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except (CredentialStoreError, TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _require_payload_text(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(status_code=400, detail=f"{key} must be a non-blank string")
    return value.strip()


__all__ = ["create_app", "run_console"]
