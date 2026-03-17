"""Serve Polymarket portfolio dashboard via FastAPI with Data API proxy."""

from urllib.request import Request, urlopen

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

DATA_API = "https://data-api.polymarket.com"
WALLET = "0x3972638ddbde0C2dA58dC0F880ca85accE5Fa677"

app = FastAPI(title="Polymarket Dashboard")


@app.get("/")
async def index():
    return FileResponse("polymarket_dashboard.html")


@app.get("/api/positions")
async def positions():
    url = f"{DATA_API}/positions?user={WALLET}&limit=500&sizeThreshold=0.01"
    return _proxy(url)


@app.get("/api/closed-positions")
async def closed_positions():
    url = f"{DATA_API}/closed-positions?user={WALLET}&limit=500"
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
