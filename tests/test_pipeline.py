"""Automated verification suite for HeatEquity satellite rasters, indicators, ML, and API."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio

from backend.app import app, get_ml_metrics, get_seasons, get_stats, health, inspect_pixel
from pipeline.config import FRONTEND_DATA_DIR, OUTPUTS_DIR, PROCESSED_DIR, PUNE_BOUNDARY_PATH, TARGET_CRS
from pipeline.preprocess import NODATA_F32

SEASON = "summer_2026"


def test_pune_boundary_valid():
    assert PUNE_BOUNDARY_PATH.exists(), "Pune boundary GeoJSON missing"
    gdf = gpd.read_file(PUNE_BOUNDARY_PATH)
    assert len(gdf) == 1
    assert gdf.crs.to_string() == "EPSG:4326"
    assert gdf.geometry.is_valid.all()


def test_processed_rasters_georeferenced_and_aligned():
    proc_dir = PROCESSED_DIR / SEASON
    files = [
        proc_dir / "lst_celsius.tif",
        proc_dir / "landsat_indices.tif",
        proc_dir / "sentinel2_indices.tif",
        proc_dir / "masks.tif",
        proc_dir / "ml_predicted_lst_c.tif",
    ]
    for path in files:
        assert path.exists(), f"Missing processed raster: {path}"

    ref_meta = None
    for path in files:
        with rasterio.open(path) as src:
            assert src.crs.to_string() == TARGET_CRS
            assert src.res == pytest.approx((30.0, 30.0), abs=1e-6)
            meta = (src.height, src.width, tuple(src.transform)[:6])
            if ref_meta is None:
                ref_meta = meta
            else:
                assert meta == ref_meta, f"Grid mismatch in {path.name}"


def test_lst_values_in_celsius_and_no_invalid_values():
    proc_dir = PROCESSED_DIR / SEASON
    with rasterio.open(proc_dir / "lst_celsius.tif") as src:
        lst = src.read(1)
    with rasterio.open(proc_dir / "masks.tif") as src:
        pune_mask = src.read(1) == 1
        ls_valid = src.read(2) == 1

    valid = pune_mask & ls_valid
    assert valid.sum() > 100000
    valid_vals = lst[valid]
    assert np.all(np.isfinite(valid_vals))
    # Confirm values are in Celsius (not Kelvin ~300+ or uint16 DN ~45000)
    assert float(valid_vals.min()) >= 5.0
    assert float(valid_vals.max()) <= 70.0
    assert 15.0 <= float(valid_vals.mean()) <= 60.0
    # Outside mask must be nodata
    assert np.all(lst[~valid] == NODATA_F32)


def test_ndvi_ndbi_ranges():
    proc_dir = PROCESSED_DIR / SEASON
    with rasterio.open(proc_dir / "sentinel2_indices.tif") as src:
        ndvi = src.read(1)
        ndbi = src.read(2)
        ndwi = src.read(3)

    for arr, name in ((ndvi, "NDVI"), (ndbi, "NDBI"), (ndwi, "NDWI")):
        valid = arr != NODATA_F32
        assert valid.sum() > 100000, f"Too few valid pixels for {name}"
        vals = arr[valid]
        assert np.all(np.isfinite(vals))
        assert float(vals.min()) >= -1.0
        assert float(vals.max()) <= 1.0


def test_statistics_match_processed_raster():
    proc_dir = PROCESSED_DIR / SEASON
    stats = json.loads((OUTPUTS_DIR / f"heat_statistics_{SEASON}.json").read_text(encoding="utf-8"))

    with rasterio.open(proc_dir / "lst_celsius.tif") as src:
        lst = src.read(1)
    with rasterio.open(proc_dir / "masks.tif") as src:
        pune_mask = src.read(1) == 1
        ls_valid = src.read(2) == 1

    vals = lst[pune_mask & ls_valid]
    assert stats["lst_all_pune_c"]["count"] == int(vals.size)
    assert stats["lst_all_pune_c"]["mean"] == pytest.approx(float(np.mean(vals)), abs=0.01)
    assert stats["lst_all_pune_c"]["min"] == pytest.approx(float(np.min(vals)), abs=0.01)
    assert stats["lst_all_pune_c"]["max"] == pytest.approx(float(np.max(vals)), abs=0.01)


def test_frontend_overlays_and_binary_grid():
    fe_dir = FRONTEND_DATA_DIR / SEASON
    manifest = json.loads((fe_dir / "overlay_manifest.json").read_text(encoding="utf-8"))
    for layer_key in ("lst", "ndvi", "ndbi", "hotspots", "ml_lst", "ml_residual"):
        assert layer_key in manifest["layers"]
        png_name = Path(manifest["layers"][layer_key]["url"]).name
        assert (fe_dir / png_name).exists()

    grid_meta = manifest["inspect_grid"]
    bin_bytes = (fe_dir / "inspect_grid.bin").read_bytes()
    expected_bytes = len(grid_meta["bands"]) * grid_meta["height"] * grid_meta["width"] * 2
    assert len(bin_bytes) == expected_bytes


def test_ml_metrics_integrity():
    ml_metrics = json.loads((OUTPUTS_DIR / f"ml_metrics_{SEASON}.json").read_text(encoding="utf-8"))
    best = ml_metrics["best_model"]
    assert best in ml_metrics["model_comparison"]
    cv = ml_metrics["model_comparison"][best]
    assert 0.0 < cv["spatial_cv_mae_c"] < 15.0
    assert 0.0 < cv["spatial_cv_rmse_c"] < 20.0
    assert Path(ml_metrics["model_artifact_path"]).exists()


def test_fastapi_endpoints():
    route_paths = {r.path for r in app.routes}
    for expected in ("/api/health", "/api/seasons", "/api/stats/{season}", "/api/ml/{season}", "/api/inspect"):
        assert expected in route_paths

    assert health()["crs"] == TARGET_CRS
    seasons_res = get_seasons()
    assert seasons_res["default_season"] == SEASON
    assert get_stats(SEASON)["season_key"] == SEASON
    assert get_ml_metrics(SEASON)["best_model"] == "xgboost"

    body = inspect_pixel(season=SEASON, lat=18.5204, lon=73.8567)
    assert body["lst_c"] is not None
    assert 10.0 <= body["lst_c"] <= 65.0
    assert body["ndvi"] is not None
    assert -1.0 <= body["ndvi"] <= 1.0
