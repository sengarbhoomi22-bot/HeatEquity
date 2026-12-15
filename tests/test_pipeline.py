"""Automated verification suite for HeatEquity live Landsat LST pipeline and API."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient

from datetime import datetime, timedelta, timezone

from backend import app as backend_module
from backend.app import app, get_allowed_origins
from pipeline.config import (
    EXPECTED_PASS_CHECK_INTERVAL_HOURS,
    EXPECTED_PASS_OFFSET_DAYS,
    LATEST_POINTER_PATH,
    NODATA_F32,
    PUNE_BOUNDARY_PATH,
    SCENES_DIR,
    STAC_CHECK_INTERVAL_HOURS,
    UPDATE_LOG_PATH,
)
from pipeline.updater import compute_schedule_window


def _get_latest_scene_dir() -> Path:
    assert LATEST_POINTER_PATH.exists(), "latest.json missing"
    latest = json.loads(LATEST_POINTER_PATH.read_text(encoding="utf-8"))
    sdir = SCENES_DIR / latest["scene_id"]
    assert sdir.exists(), f"Scene dir missing: {sdir}"
    return sdir


def test_pune_boundary_valid():
    assert PUNE_BOUNDARY_PATH.exists()
    gdf = gpd.read_file(PUNE_BOUNDARY_PATH)
    assert len(gdf) == 1
    assert gdf.crs.to_string() == "EPSG:4326"
    assert gdf.geometry.is_valid.all()


def test_latest_scene_metadata_and_sha256():
    sdir = _get_latest_scene_dir()
    meta = json.loads((sdir / "metadata.json").read_text(encoding="utf-8"))
    for key in (
        "scene_id",
        "platform",
        "acquisition_datetime_utc",
        "acquisition_datetime_ist",
        "source_url",
        "formula",
        "cloud_masked_pct",
        "valid_pixel_pct",
        "processing_timestamp_utc",
        "sha256",
    ):
        assert key in meta and meta[key] is not None

    assert meta["valid_pixel_pct"] >= 80.0
    h = hashlib.sha256((sdir / "lst_celsius.tif").read_bytes()).hexdigest()
    assert h == meta["sha256"]


def test_lst_raster_celsius_and_formula_consistency():
    sdir = _get_latest_scene_dir()
    with rasterio.open(sdir / "lst_celsius.tif") as src_lst, rasterio.open(
        sdir / "raw_dn.tif"
    ) as src_dn, rasterio.open(sdir / "masks.tif") as src_m:
        lst = src_lst.read(1)
        dn = src_dn.read(1)
        valid = src_m.read(2) == 1

    assert valid.sum() > 100000
    assert np.all(dn[valid] > 0)
    recomputed = (dn[valid].astype(np.float64) * 0.00341802 + 149.0) - 273.15
    max_diff = float(np.max(np.abs(lst[valid].astype(np.float64) - recomputed)))
    assert max_diff < 1e-4
    assert np.all(lst[~valid] == NODATA_F32)


def test_verification_report_matches_source():
    sdir = _get_latest_scene_dir()
    ver_path = sdir / "verification_report.json"
    assert ver_path.exists()
    ver = json.loads(ver_path.read_text(encoding="utf-8"))
    assert ver["verdict"] == "MATCHES SOURCE"
    assert ver["max_point_difference_c"] < 0.1
    assert ver["max_summary_difference_c"] < 0.1
    assert len(ver["points"]) == 10


def test_api_endpoints_and_inspect():
    client = TestClient(app)
    r_health = client.get("/api/health")
    assert r_health.status_code == 200

    r_latest = client.get("/api/latest")
    assert r_latest.status_code == 200
    latest = r_latest.json()
    scene_id = latest["scene_id"]
    assert latest["verification"]["verdict"] == "MATCHES SOURCE"

    r_scenes = client.get("/api/scenes")
    assert r_scenes.status_code == 200
    assert any(s["scene_id"] == scene_id for s in r_scenes.json()["scenes"])

    r_inspect = client.get("/api/inspect", params={"scene_id": scene_id, "lat": 18.5308, "lon": 73.8475})
    assert r_inspect.status_code == 200
    px = r_inspect.json()
    assert px["lst_c"] is not None
    assert px["raw_dn"] is not None and px["raw_dn"] > 0
    assert px["ndvi"] is not None
    assert px["ndbi"] is not None

    route_paths = {r.path for r in app.routes}
    assert "/api/events" in route_paths
    assert "/api/check-update" in route_paths


def test_expected_pass_window_scheduler_logic():
    acq = datetime(2026, 12, 10, 5, 28, 2, tzinfo=timezone.utc)
    # Before +8 days -> 24h interval
    before = compute_schedule_window(acq.isoformat(), now_utc=acq + timedelta(days=5))
    assert before["in_expected_pass_window"] is False
    assert before["check_interval_hours"] == STAC_CHECK_INTERVAL_HOURS

    # At or after +8 days -> 3h interval
    inside = compute_schedule_window(
        acq.isoformat(), now_utc=acq + timedelta(days=EXPECTED_PASS_OFFSET_DAYS, hours=1)
    )
    assert inside["in_expected_pass_window"] is True
    assert inside["check_interval_hours"] == EXPECTED_PASS_CHECK_INTERVAL_HOURS


def test_update_log_exists_and_bounded():
    if UPDATE_LOG_PATH.exists():
        entries = json.loads(UPDATE_LOG_PATH.read_text(encoding="utf-8"))
        assert isinstance(entries, list)
        assert len(entries) <= 100


def test_cors_allowed_origins_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://heatequity.vercel.app/, https://preview.example.com")
    origins = get_allowed_origins()
    assert "http://localhost:5173" in origins
    assert "http://localhost:5174" in origins
    assert "https://heatequity.vercel.app" in origins
    assert "https://preview.example.com" in origins


def test_health_processing_first_scene_state(monkeypatch):
    monkeypatch.setattr(backend_module, "get_latest_pointer", lambda: None)
    monkeypatch.setattr(backend_module, "_processing_first_scene", True)
    res = backend_module.health()
    assert res["status"] == "processing first scene"
    assert res["processing_first_scene"] is True

    with pytest.raises(Exception) as exc_info:
        backend_module.get_latest()
    assert "processing first scene" in str(exc_info.value)
