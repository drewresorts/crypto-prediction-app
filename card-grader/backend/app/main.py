"""FastAPI app: JSON API plus the single-page UI in app/static."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.grading.engine import load_config
from app.pipeline import AnalyzeRequest, analyze
from app.pricing import market
from app.vision import ai_assessor

logging.basicConfig(level=logging.INFO)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
ALLOWED_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}

app = FastAPI(title="Pokemon Card Grade Estimator", version="1.0.0")


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "ai_enabled": ai_assessor.ai_enabled(),
        "ai_model": ai_assessor.MODEL,
        "pricecharting_enabled": market.pricecharting_enabled(),
    }


@app.get("/api/services")
def services() -> dict:
    return load_config("services.json")


@app.get("/api/cards/search")
def search_cards(name: str, set_name: str = "", number: str = "") -> dict:
    return {"results": market.find_card(name, set_name, number)}


async def _read_upload(upload: Optional[UploadFile]) -> Optional[bytes]:
    if upload is None or not upload.filename:
        return None
    if upload.content_type and upload.content_type not in ALLOWED_TYPES:
        raise HTTPException(status_code=415, detail="Unsupported image type: %s" % upload.content_type)
    data = await upload.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Image is larger than 15 MB")
    return data or None


def _opt_float(value: Optional[str]) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(value)
    except ValueError:
        raise HTTPException(status_code=422, detail="Not a number: %r" % value)


@app.post("/api/analyze")
async def analyze_card(
    front: UploadFile = File(...),
    back: Optional[UploadFile] = File(None),
    card_name: str = Form(""),
    set_name: str = Form(""),
    card_number: str = Form(""),
    variant: str = Form(""),
    raw_price: Optional[str] = Form(None),
    cards_in_submission: int = Form(1),
    corners: Optional[str] = Form(None),
    edges: Optional[str] = Form(None),
    surface: Optional[str] = Form(None),
    centering_front: str = Form(""),
    centering_back: str = Form(""),
    use_ai: bool = Form(True),
) -> dict:
    front_bytes = await _read_upload(front)
    if not front_bytes:
        raise HTTPException(status_code=422, detail="A front photo is required")
    req = AnalyzeRequest(
        front=front_bytes, back=await _read_upload(back),
        card_name=card_name, set_name=set_name, card_number=card_number, variant=variant,
        raw_price=_opt_float(raw_price), cards_in_submission=max(1, cards_in_submission),
        corners=_opt_float(corners), edges=_opt_float(edges), surface=_opt_float(surface),
        centering_front=centering_front, centering_back=centering_back, use_ai=use_ai,
    )
    return analyze(req)


class ManualEstimate(BaseModel):
    """Estimate without photos, from your own read of the card."""

    card_name: str = ""
    set_name: str = ""
    card_number: str = ""
    variant: str = ""
    raw_price: Optional[float] = Field(None, gt=0)
    release_year: Optional[int] = None
    cards_in_submission: int = Field(1, ge=1)
    corners: float = Field(..., ge=1, le=10)
    edges: float = Field(..., ge=1, le=10)
    surface: float = Field(..., ge=1, le=10)
    centering_front: str = Field("55/45", description="e.g. '55/45' or '55/45, 52/48' (left/right, top/bottom)")
    centering_back: str = ""


@app.post("/api/estimate")
def estimate(body: ManualEstimate) -> dict:
    req = AnalyzeRequest(use_ai=False, **body.model_dump())
    return analyze(req)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
