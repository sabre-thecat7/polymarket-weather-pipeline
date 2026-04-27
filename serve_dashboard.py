"""Serve Polymarket portfolio dashboard via FastAPI with Data API proxy."""

import os
from urllib.parse import quote
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

DATA_API = "https://data-api.polymarket.com"
DEFAULT_WALLET = os.environ.get("POLY_DASHBOARD_WALLET", "").strip()

app = FastAPI(title="Polymarket Dashboard")


def _resolve_wallet(wallet: str | None) -> str:
    resolved = (wallet or DEFAULT_WALLET).strip()
    if resolved:
        return resolved
    raise HTTPException(status_code=400, detail="wallet query parameter required")


@app.get("/")
async def index():
    return FileResponse("polymarket_dashboard.html")


@app.get("/api/positions")
async def positions(wallet: str | None = None):
    addr = quote(_resolve_wallet(wallet), safe="")
    url = f"{DATA_API}/positions?user={addr}&limit=500&sizeThreshold=0.01"
    return _proxy(url)


@app.get("/api/closed-positions")
async def closed_positions(wallet: str | None = None):
    addr = quote(_resolve_wallet(wallet), safe="")
    url = f"{DATA_API}/closed-positions?user={addr}&limit=500"
    return _proxy(url)


def _proxy(url: str) -> JSONResponse:
    import json

    req = Request(url, headers={"User-Agent": "polymarket-dashboard/1.0"})
    with urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    return JSONResponse(data)


app.mount("/static", StaticFiles(directory="."), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8062)
