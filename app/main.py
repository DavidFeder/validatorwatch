"""FastAPI app. One JSON snapshot feeds the whole page."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.collectors.chain import collect_chain
from app.collectors.containers import collect_containers
from app.collectors.host import collect_host
from app.collectors.network import collect_network
from app.config import get_settings, validate_bind
from app.health import build_summary
from app.text import short_error

STATIC = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="ValidatorWatch", version=__version__)

_status_task: asyncio.Task | None = None
_status_guard = asyncio.Lock()


@app.middleware("http")
async def no_store(request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/static/vendor/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/health")
def probe() -> dict:
    return {"status": "ok"}


async def _snapshot() -> dict:
    settings = get_settings()
    try:
        host, containers, network, chain = await asyncio.gather(
            asyncio.to_thread(collect_host, settings),
            asyncio.to_thread(collect_containers, settings),
            collect_network(settings),
            collect_chain(settings),
        )
    except Exception as exc:  # noqa: BLE001
        message = short_error(exc)
        host = {"error": message, "cpu": {"level": "unknown"}, "memory": {"level": "unknown"}, "load": {"level": "unknown"}, "disks": [], "lan": [], "network": {}}
        containers = {"available": False, "error": message, "containers": []}
        network = {
            "wan": {
                "ip": None,
                "error": message,
                "previous": None,
                "changed_at": None,
                "stable_since": None,
                "change_count": 0,
            },
            "internet": {"level": "unknown", "online": False, "checks": []},
            "ddns": {"configured": False, "level": "unknown"},
        }
        chain = {}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "version": __version__,
        "refresh_seconds": settings.refresh_seconds,
        "summary": build_summary(host, containers, network, chain),
        "host": host,
        "containers": containers,
        "network": network,
        "chain": chain,
    }


@app.get("/api/status")
async def status() -> dict:
    # Overlapping browsers share one collection. The next poll starts fresh.
    global _status_task
    async with _status_guard:
        if _status_task is None or _status_task.done():
            _status_task = asyncio.create_task(_snapshot())
        task = _status_task
    return await task


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


def main() -> None:
    settings = get_settings()
    try:
        validate_bind(settings.bind_address)
    except ValueError:
        raise SystemExit(
            f"BIND_ADDRESS must be an IP address, got {settings.bind_address!r}. "
            "Use 0.0.0.0 to listen on every interface, or 127.0.0.1 to stay on this machine."
        ) from None
    import uvicorn

    if settings.bind_address == "0.0.0.0":
        print(
            f"ValidatorWatch listening on 0.0.0.0:{settings.port} (all interfaces)",
            flush=True,
        )
    else:
        print(f"ValidatorWatch http://{settings.bind_address}:{settings.port}", flush=True)
    uvicorn.run(
        "app.main:app",
        host=settings.bind_address,
        port=settings.port,
        log_level="info",
        access_log=False,
    )
