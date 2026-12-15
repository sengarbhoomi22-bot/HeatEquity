"""FastAPI backend with 12-hour APScheduler auto-update and verified scene APIs."""

from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pyproj import Transformer

from pipeline.config import (
    LATEST_POINTER_PATH,
    NODATA_F32,
    PUNE_BOUNDARY_PATH,
    SCENES_DIR,
)
from pipeline.updater import check_and_update, get_latest_pointer, get_update_status

ALLOWED_OVERLAY_FILES = {
    "lst_overlay.png",
    "ndvi_overlay.png",
    "ndbi_overlay.png",
    "hotspots_overlay.png",
    "inspect_grid.bin",
    "overlay_manifest.json",
    "lst_celsius.tif",
}

_scheduler = BackgroundScheduler(timezone="UTC")


def _startup_check() -> None:
    try:
        check_and_update(force_reprocess=False)
    except Exception:
        pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Check STAC once at app startup (non-blocking if scene already cached, or runs in background)
    threading.Thread(target=_startup_check, daemon=True).start()
    if not _scheduler.running:
        _scheduler.add_job(
            check_and_update,
            trigger="interval",
            hours=12,
            id="stac_12h_check",
            replace_existing=True,
        )
        _scheduler.start()
    try:
        yield
    finally:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)


app = FastAPI(
    title="HeatEquity Pune Satellite LST API",
    description="Self-updating, source-verified USGS Landsat 8/9 Land Surface Temperature API for Pune.",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Missing resource: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _scene_dir_or_404(scene_id: str) -> Path:
    if "/" in scene_id or "\\" in scene_id or scene_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid scene_id")
    sdir = SCENES_DIR / scene_id
    if not sdir.exists() or not (sdir / "metadata.json").exists():
        raise HTTPException(status_code=404, detail=f"Scene '{scene_id}' not found")
    return sdir


def _build_scene_bundle(scene_id: str) -> dict[str, Any]:
    sdir = _scene_dir_or_404(scene_id)
    metadata = _read_json(sdir / "metadata.json")
    stats = _read_json(sdir / "stats.json")
    overlay_manifest = _read_json(sdir / "overlay_manifest.json")
    verification_path = sdir / "verification_report.json"
    verification = _read_json(verification_path) if verification_path.exists() else None
    return {
        "scene_id": scene_id,
        "metadata": metadata,
        "stats": stats,
        "overlay_manifest": overlay_manifest,
        "verification": verification,
        "urls": {
            "overlay_manifest": f"/api/scenes/{scene_id}/overlays/overlay_manifest.json",
            "lst_overlay": f"/api/scenes/{scene_id}/overlays/lst_overlay.png",
            "ndvi_overlay": f"/api/scenes/{scene_id}/overlays/ndvi_overlay.png",
            "ndbi_overlay": f"/api/scenes/{scene_id}/overlays/ndbi_overlay.png",
            "hotspots_overlay": f"/api/scenes/{scene_id}/overlays/hotspots_overlay.png",
            "inspect_grid": f"/api/scenes/{scene_id}/overlays/inspect_grid.bin",
            "lst_raster_tif": f"/api/scenes/{scene_id}/overlays/lst_celsius.tif",
            "wards_geojson": f"/api/scenes/{scene_id}/wards",
            "verification_report": f"/api/scenes/{scene_id}/verification",
        },
    }


def _sample_tif(tif_path: Path, lon: float, lat: float, band: int = 1) -> float | int | None:
    if not tif_path.exists():
        return None
    with rasterio.open(tif_path) as src:
        transformer = Transformer.from_crs("EPSG:4326", src.crs.to_string(), always_xy=True)
        x, y = transformer.transform(lon, lat)
        row, col = src.index(x, y)
        if row < 0 or row >= src.height or col < 0 or col >= src.width:
            return None
        val = src.read(band, window=rasterio.windows.Window(col, row, 1, 1))[0, 0]
        if np.issubdtype(val.dtype, np.integer):
            ival = int(val)
            return None if (src.nodata is not None and ival == int(src.nodata)) else ival
        fval = float(val)
        if not np.isfinite(fval) or fval == NODATA_F32:
            return None
        return fval


@app.get("/api/health")
def health() -> dict[str, Any]:
    latest = get_latest_pointer()
    return {
        "status": "ok",
        "latest_scene_id": latest.get("scene_id") if latest else None,
        "scheduler_running": bool(_scheduler.running),
    }


@app.get("/api/latest")
def get_latest() -> dict[str, Any]:
    latest = get_latest_pointer()
    if not latest:
        raise HTTPException(
            status_code=503,
            detail="No verified Landsat scene has been published yet. Run POST /api/check-update.",
        )
    bundle = _build_scene_bundle(latest["scene_id"])
    bundle["update_status"] = get_update_status()
    return bundle


@app.get("/api/scenes")
def list_scenes() -> dict[str, Any]:
    latest = get_latest_pointer()
    scenes = []
    if SCENES_DIR.exists():
        for d in SCENES_DIR.iterdir():
            if not d.is_dir() or d.name.startswith("."):
                continue
            meta_file = d / "metadata.json"
            if not meta_file.exists():
                continue
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            ver_file = d / "verification_report.json"
            verdict = None
            if ver_file.exists():
                verdict = json.loads(ver_file.read_text(encoding="utf-8")).get("verdict")
            scenes.append(
                {
                    "scene_id": meta["scene_id"],
                    "platform": meta["platform"],
                    "acquisition_datetime_utc": meta["acquisition_datetime_utc"],
                    "acquisition_datetime_ist": meta["acquisition_datetime_ist"],
                    "cloud_masked_pct": meta["cloud_masked_pct"],
                    "valid_pixel_pct": meta["valid_pixel_pct"],
                    "verdict": verdict,
                }
            )
    scenes.sort(key=lambda s: s["acquisition_datetime_utc"], reverse=True)
    return {
        "latest_scene_id": latest.get("scene_id") if latest else None,
        "update_status": get_update_status(),
        "scenes": scenes,
    }


@app.get("/api/scenes/{scene_id}")
def get_scene(scene_id: str) -> dict[str, Any]:
    return _build_scene_bundle(scene_id)


@app.get("/api/scenes/{scene_id}/wards")
def get_scene_wards(scene_id: str):
    sdir = _scene_dir_or_404(scene_id)
    wards_file = sdir / "wards_stats.geojson"
    if not wards_file.exists():
        raise HTTPException(status_code=404, detail="wards_stats.geojson not found")
    return FileResponse(wards_file, media_type="application/geo+json")


@app.get("/api/scenes/{scene_id}/verification")
def get_scene_verification(scene_id: str) -> dict[str, Any]:
    sdir = _scene_dir_or_404(scene_id)
    return _read_json(sdir / "verification_report.json")


@app.get("/api/scenes/{scene_id}/overlays/{filename}")
def get_scene_overlay(scene_id: str, filename: str):
    if filename not in ALLOWED_OVERLAY_FILES:
        raise HTTPException(status_code=404, detail="Overlay file not permitted")
    sdir = _scene_dir_or_404(scene_id)
    file_path = sdir / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail=f"{filename} not found")
    media = "application/octet-stream"
    if filename.endswith(".png"):
        media = "image/png"
    elif filename.endswith(".json"):
        media = "application/json"
    elif filename.endswith(".tif"):
        media = "image/tiff"
    return FileResponse(file_path, media_type=media)


@app.get("/api/boundary")
def get_boundary():
    if not PUNE_BOUNDARY_PATH.exists():
        raise HTTPException(status_code=404, detail="Pune boundary GeoJSON missing")
    return FileResponse(PUNE_BOUNDARY_PATH, media_type="application/geo+json")


@app.get("/api/inspect")
def inspect_pixel(
    scene_id: str | None = Query(None),
    lat: float = Query(..., ge=18.0, le=19.0),
    lon: float = Query(..., ge=73.4, le=74.3),
) -> dict[str, Any]:
    if not scene_id:
        latest = get_latest_pointer()
        if not latest:
            raise HTTPException(status_code=503, detail="No latest scene available")
        scene_id = latest["scene_id"]

    sdir = _scene_dir_or_404(scene_id)
    lst_c = _sample_tif(sdir / "lst_celsius.tif", lon, lat, band=1)
    raw_dn = _sample_tif(sdir / "raw_dn.tif", lon, lat, band=1)
    ndvi = _sample_tif(sdir / "indices.tif", lon, lat, band=1)
    ndbi = _sample_tif(sdir / "indices.tif", lon, lat, band=2)
    st_unc = _sample_tif(sdir / "st_uncertainty_c.tif", lon, lat, band=1)

    return {
        "scene_id": scene_id,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "lst_c": round(float(lst_c), 4) if lst_c is not None else None,
        "raw_dn": int(raw_dn) if raw_dn is not None else None,
        "ndvi": round(float(ndvi), 4) if ndvi is not None else None,
        "ndbi": round(float(ndbi), 4) if ndbi is not None else None,
        "st_uncertainty_c": round(float(st_unc), 2) if st_unc is not None else None,
    }


@app.post("/api/check-update")
def trigger_check_update(force: bool = Query(False)) -> dict[str, Any]:
    return check_and_update(force_reprocess=force)
