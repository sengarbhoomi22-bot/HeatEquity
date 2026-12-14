"""FastAPI backend serving HeatEquity statistics, ML metrics, and exact 30m pixel queries."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pyproj import Transformer

from pipeline.config import FRONTEND_DATA_DIR, OUTPUTS_DIR, PROCESSED_DIR, TARGET_CRS
from pipeline.preprocess import NODATA_F32

app = FastAPI(
    title="HeatEquity Pune Satellite API",
    description="Geospatial urban heat mapping API backed by real USGS Landsat 9 & Sentinel-2 rasters.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

_WGS84_TO_UTM = Transformer.from_crs("EPSG:4326", TARGET_CRS, always_xy=True)


@lru_cache(maxsize=8)
def _load_json(path_str: str) -> dict[str, Any]:
    path = Path(path_str)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Resource not found: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _sample_raster_pixel(tif_path: Path, x_utm: float, y_utm: float, band: int = 1) -> float | None:
    if not tif_path.exists():
        return None
    with rasterio.open(tif_path) as src:
        row, col = src.index(x_utm, y_utm)
        if row < 0 or row >= src.height or col < 0 or col >= src.width:
            return None
        val = float(src.read(band, window=rasterio.windows.Window(col, row, 1, 1))[0, 0])
        if not np.isfinite(val) or val == NODATA_F32:
            return None
        return val


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "crs": TARGET_CRS}


@app.get("/api/seasons")
def get_seasons() -> dict[str, Any]:
    return _load_json(str(FRONTEND_DATA_DIR / "seasons_index.json"))


@app.get("/api/stats/{season}")
def get_stats(season: str) -> dict[str, Any]:
    return _load_json(str(OUTPUTS_DIR / f"heat_statistics_{season}.json"))


@app.get("/api/ml/{season}")
def get_ml_metrics(season: str) -> dict[str, Any]:
    return _load_json(str(OUTPUTS_DIR / f"ml_metrics_{season}.json"))


@app.get("/api/inspect")
def inspect_pixel(
    season: str = Query("summer_2026"),
    lat: float = Query(..., ge=18.0, le=19.0),
    lon: float = Query(..., ge=73.4, le=74.3),
) -> dict[str, Any]:
    proc_dir = PROCESSED_DIR / season
    if not proc_dir.exists():
        raise HTTPException(status_code=404, detail=f"Processed season '{season}' not found.")

    x_utm, y_utm = _WGS84_TO_UTM.transform(lon, lat)
    lst_c = _sample_raster_pixel(proc_dir / "lst_celsius.tif", x_utm, y_utm, band=1)
    ndvi = _sample_raster_pixel(proc_dir / "sentinel2_indices.tif", x_utm, y_utm, band=1)
    ndbi = _sample_raster_pixel(proc_dir / "sentinel2_indices.tif", x_utm, y_utm, band=2)
    ml_lst_c = _sample_raster_pixel(proc_dir / "ml_predicted_lst_c.tif", x_utm, y_utm, band=1)

    return {
        "season": season,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "utm_x": round(x_utm, 1),
        "utm_y": round(y_utm, 1),
        "lst_c": round(lst_c, 2) if lst_c is not None else None,
        "ndvi": round(ndvi, 3) if ndvi is not None else None,
        "ndbi": round(ndbi, 3) if ndbi is not None else None,
        "ml_lst_c": round(ml_lst_c, 2) if ml_lst_c is not None else None,
    }
