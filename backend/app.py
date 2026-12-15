"""FastAPI backend with 24h/3h adaptive APScheduler, SSE push (/api/events), and verified scene APIs."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pyproj import Transformer

from pipeline.config import (
    EXPECTED_PASS_CHECK_INTERVAL_HOURS,
    LATEST_POINTER_PATH,
    NODATA_F32,
    PUNE_BOUNDARY_PATH,
    SCENES_DIR,
    STAC_CHECK_INTERVAL_HOURS,
    UPDATE_LOG_PATH,
    ensure_directories,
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
_sse_subscribers: set[asyncio.Queue[str]] = set()
_sse_lock = threading.Lock()
_app_loop: asyncio.AbstractEventLoop | None = None
_processing_first_scene: bool = False


def get_allowed_origins() -> list[str]:
    """Build CORS origin list from ALLOWED_ORIGINS env var plus local Vite ports."""
    origins: list[str] = ["http://localhost:5173", "http://localhost:5174"]
    raw_env = os.environ.get("ALLOWED_ORIGINS", "")
    for item in raw_env.split(","):
        cleaned = item.strip().rstrip("/")
        if cleaned and cleaned not in origins:
            origins.append(cleaned)
    return origins


def broadcast_scene_event(payload: dict[str, Any]) -> None:
    """Push {scene_id, acquired_ist} SSE message to all connected browser clients."""
    msg = f"data: {json.dumps(payload)}\n\n"
    with _sse_lock:
        subscribers = list(_sse_subscribers)
        loop = _app_loop
    if loop is None or loop.is_closed():
        return
    for q in subscribers:
        loop.call_soon_threadsafe(q.put_nowait, msg)


def _schedule_next_check(run_at_utc_iso: str | None) -> None:
    if not _scheduler.running or not run_at_utc_iso:
        return
    run_dt = datetime.fromisoformat(run_at_utc_iso.replace("Z", "+00:00"))
    if run_dt.tzinfo is None:
        run_dt = run_dt.replace(tzinfo=timezone.utc)
    _scheduler.add_job(
        _scheduled_check_job,
        trigger=DateTrigger(run_date=run_dt),
        id="stac_adaptive_check",
        replace_existing=True,
    )


def _run_update_and_reschedule(force_reprocess: bool = False, trigger: str = "scheduled") -> dict[str, Any]:
    res = check_and_update(
        force_reprocess=force_reprocess,
        trigger=trigger,
        on_scene_published=broadcast_scene_event,
    )
    next_utc = res.get("update_status", {}).get("next_scheduled_check_utc")
    _schedule_next_check(next_utc)
    return res


def _scheduled_check_job() -> None:
    try:
        _run_update_and_reschedule(force_reprocess=False, trigger="scheduled")
    except Exception:
        pass


def _startup_check() -> None:
    global _processing_first_scene
    try:
        _run_update_and_reschedule(force_reprocess=False, trigger="startup")
    except Exception:
        pass
    finally:
        _processing_first_scene = False


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _app_loop, _processing_first_scene
    _app_loop = asyncio.get_running_loop()

    ensure_directories()

    if not LATEST_POINTER_PATH.exists():
        _processing_first_scene = True

    if not _scheduler.running:
        _scheduler.start()
        # Ensure a fallback scheduled check exists immediately even before startup check finishes
        init_status = get_update_status()
        _schedule_next_check(init_status.get("next_scheduled_check_utc"))

    # Check Planetary Computer STAC once at startup (processes newest scene if latest.json missing)
    threading.Thread(target=_startup_check, daemon=True).start()
    try:
        yield
    finally:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)
        _app_loop = None
        _processing_first_scene = False


app = FastAPI(
    title="HeatEquity Pune Satellite LST API",
    description="Self-updating, source-verified USGS Landsat 8/9 Land Surface Temperature API for Pune.",
    version="2.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


def _read_json(path: Path) -> Any:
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
    status = get_update_status()
    is_processing = _processing_first_scene and latest is None
    return {
        "status": "processing first scene" if is_processing else "ok",
        "processing_first_scene": is_processing,
        "latest_scene_id": latest.get("scene_id") if latest else None,
        "scheduler_running": bool(_scheduler.running),
        "default_interval_hours": STAC_CHECK_INTERVAL_HOURS,
        "expected_pass_interval_hours": EXPECTED_PASS_CHECK_INTERVAL_HOURS,
        "next_scheduled_check_ist": status.get("next_scheduled_check_ist"),
    }


@app.get("/api/events")
async def sse_events(request: Request):
    """Server-Sent Events stream pushing {scene_id, acquired_ist} when a new scene publishes."""
    queue: asyncio.Queue[str] = asyncio.Queue()
    with _sse_lock:
        _sse_subscribers.add(queue)

    async def event_stream():
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=25.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with _sse_lock:
                _sse_subscribers.discard(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@app.get("/api/latest")
def get_latest() -> dict[str, Any]:
    latest = get_latest_pointer()
    if not latest:
        detail = (
            "processing first scene"
            if _processing_first_scene
            else "No verified Landsat scene has been published yet. Run POST /api/check-update."
        )
        raise HTTPException(status_code=503, detail=detail)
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


@app.get("/api/update-log")
def get_update_log() -> dict[str, Any]:
    if not UPDATE_LOG_PATH.exists():
        return {"entries": []}
    return {"entries": json.loads(UPDATE_LOG_PATH.read_text(encoding="utf-8"))}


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
    return _run_update_and_reschedule(force_reprocess=force, trigger="manual")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.app:app",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 8000)),
    )
