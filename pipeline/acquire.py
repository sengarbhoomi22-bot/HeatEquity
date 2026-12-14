"""Data acquisition module for HeatEquity.

Downloads:
1. Pune Municipal Corporation (PMC) ward and dissolved city boundaries from DataMeet.
2. USGS Landsat 8/9 Collection 2 Level-2 thermal & surface reflectance bands
   and Copernicus Sentinel-2 Level-2A bands via Microsoft Planetary Computer STAC.

Each full-tile COG is downloaded to a temporary file via `requests` (using certifi
SSL verification), cropped immediately to the buffered Pune boundary window, and
saved as a compact GeoTIFF under `data/raw/<scene_key>/` along with full STAC
acquisition provenance.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import geopandas as gpd
import planetary_computer
import pystac_client
import rasterio
import requests
from rasterio.warp import transform_bounds
from rasterio.windows import from_bounds
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from pipeline.config import (
    BOUNDARIES_DIR,
    OUTPUTS_DIR,
    PUNE_BOUNDARY_PATH,
    RAW_DIR,
    ensure_directories,
)

STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"

DATAMEET_WARDS_URL = (
    "https://raw.githubusercontent.com/datameet/Municipal_Spatial_Data/"
    "master/Pune/pune-electoral-wards_2022.geojson"
)
PUNE_WARDS_PATH = BOUNDARIES_DIR / "pune_wards.geojson"

LANDSAT_ASSETS = ["lwir11", "red", "green", "blue", "nir08", "swir16", "qa_pixel"]
SENTINEL2_ASSETS = ["B02", "B03", "B04", "B08", "B11", "SCL"]

# Curated season presets (can also be overridden via CLI search dates)
SEASON_PRESETS = {
    "summer_2026": {
        "label": "Peak Summer (Apr 2026)",
        "datetime_range": "2026-04-01/2026-05-15",
        "s2_datetime_range": "2026-04-05/2026-04-25",
        "preferred_landsat_id": "LC09_L2SP_147047_20260414_02_T1",
        "preferred_s2_id": "S2C_MSIL2A_20260413T053021_R105_T43QCA_20260413T084816",
    },
    "winter_2026": {
        "label": "Post-Monsoon / Winter (Dec 2026)",
        "datetime_range": "2026-12-01/2026-12-14",
        "s2_datetime_range": "2026-12-01/2026-12-14",
        "preferred_landsat_id": "LC09_L2SP_147047_20261210_02_T1",
        "preferred_s2_id": "S2C_MSIL2A_20261209T053221_R105_T43QCA_20261209T082913",
    },
}


def _http_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(
        total=4,
        backoff_factor=1.0,
        status_forcelist=[429, 500, 502, 503, 504],
    )
    session.mount("https://", HTTPAdapter(max_retries=retries))
    session.headers.update({"User-Agent": "HeatEquity-Pune-Geospatial/1.0"})
    return session


def acquire_pune_boundary(force: bool = False) -> tuple[Path, Path]:
    """Download official PMC 2022 electoral wards and create dissolved city boundary."""
    ensure_directories()
    if PUNE_BOUNDARY_PATH.exists() and PUNE_WARDS_PATH.exists() and not force:
        return PUNE_BOUNDARY_PATH, PUNE_WARDS_PATH

    session = _http_session()
    resp = session.get(DATAMEET_WARDS_URL, timeout=45)
    resp.raise_for_status()

    PUNE_WARDS_PATH.write_bytes(resp.content)
    wards = gpd.read_file(PUNE_WARDS_PATH)
    if wards.crs is None:
        wards = wards.set_crs("EPSG:4326")
    else:
        wards = wards.to_crs("EPSG:4326")

    # Repair minor topology artifacts before dissolving
    wards["geometry"] = wards.geometry.buffer(0)
    wards.to_file(PUNE_WARDS_PATH, driver="GeoJSON")

    dissolved_geom = wards.union_all()
    boundary_gdf = gpd.GeoDataFrame(
        [
            {
                "name": "Pune Municipal Corporation (PMC)",
                "source": "DataMeet / PMC Final Prabhag Rachna 2022 (MIT Open License)",
                "source_url": DATAMEET_WARDS_URL,
                "ward_count": int(len(wards)),
            }
        ],
        geometry=[dissolved_geom],
        crs="EPSG:4326",
    )
    boundary_gdf.to_file(PUNE_BOUNDARY_PATH, driver="GeoJSON")
    return PUNE_BOUNDARY_PATH, PUNE_WARDS_PATH


def _crop_remote_cog_to_file(
    session: requests.Session,
    signed_url: str,
    crop_bbox_4326: tuple[float, float, float, float],
    out_path: Path,
) -> dict[str, Any]:
    """Download a remote COG via requests, crop to Pune bbox window, and save locally."""
    if out_path.exists():
        with rasterio.open(out_path) as existing:
            return {
                "path": str(out_path),
                "crs": str(existing.crs),
                "shape": [int(existing.height), int(existing.width)],
                "cached": True,
            }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".tif")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)

    try:
        with session.get(signed_url, stream=True, timeout=180) as r:
            r.raise_for_status()
            with open(tmp_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)

        with rasterio.open(tmp_path) as src:
            minx, miny, maxx, maxy = transform_bounds("EPSG:4326", src.crs, *crop_bbox_4326)
            win = from_bounds(minx, miny, maxx, maxy, transform=src.transform)
            win = win.round_offsets().round_lengths()
            # Clamp window within raster bounds
            col_off = max(0, int(win.col_off))
            row_off = max(0, int(win.row_off))
            col_end = min(src.width, int(win.col_off + win.width))
            row_end = min(src.height, int(win.row_off + win.height))
            clamped_win = rasterio.windows.Window(
                col_off, row_off, col_end - col_off, row_end - row_off
            )

            data = src.read(1, window=clamped_win)
            out_transform = src.window_transform(clamped_win)
            profile = src.profile.copy()
            profile.update(
                {
                    "driver": "GTiff",
                    "height": int(data.shape[0]),
                    "width": int(data.shape[1]),
                    "transform": out_transform,
                    "compress": "deflate",
                    "tiled": True,
                }
            )
            with rasterio.open(out_path, "w", **profile) as dst:
                dst.write(data, 1)

            return {
                "path": str(out_path),
                "crs": str(src.crs),
                "shape": [int(data.shape[0]), int(data.shape[1])],
                "cached": False,
            }
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _extract_band_metadata(asset_dict: dict[str, Any]) -> dict[str, Any]:
    bands_info = asset_dict.get("raster:bands") or [{}]
    first = bands_info[0] if bands_info else {}
    return {
        "scale": first.get("scale"),
        "offset": first.get("offset"),
        "nodata": first.get("nodata"),
        "data_type": first.get("data_type"),
        "spatial_resolution": first.get("spatial_resolution"),
        "unit": first.get("unit"),
    }


def _select_stac_items(
    catalog: pystac_client.Client,
    bbox: tuple[float, float, float, float],
    season_key: str,
) -> tuple[Any, Any]:
    preset = SEASON_PRESETS[season_key]

    ls_col = catalog.get_collection("landsat-c2-l2")
    ls_item = None
    if preset.get("preferred_landsat_id"):
        try:
            ls_item = planetary_computer.sign(ls_col.get_item(preset["preferred_landsat_id"]))
        except Exception:
            ls_item = None

    if ls_item is None:
        search = catalog.search(
            collections=["landsat-c2-l2"],
            bbox=list(bbox),
            datetime=preset["datetime_range"],
            query={"eo:cloud_cover": {"lt": 15}, "platform": {"in": ["landsat-8", "landsat-9"]}},
            limit=20,
        )
        candidates = sorted(
            search.items(),
            key=lambda x: (x.properties.get("eo:cloud_cover", 100.0), -x.datetime.timestamp()),
        )
        if not candidates:
            raise RuntimeError(f"No low-cloud Landsat 8/9 scene found for {season_key}.")
        ls_item = planetary_computer.sign(candidates[0])

    s2_col = catalog.get_collection("sentinel-2-l2a")
    s2_item = None
    if preset.get("preferred_s2_id"):
        try:
            s2_item = planetary_computer.sign(s2_col.get_item(preset["preferred_s2_id"]))
        except Exception:
            s2_item = None

    if s2_item is None:
        s2_search = catalog.search(
            collections=["sentinel-2-l2a"],
            bbox=list(bbox),
            datetime=preset["s2_datetime_range"],
            query={"eo:cloud_cover": {"lt": 15}},
            limit=20,
        )
        s2_candidates = sorted(
            s2_search.items(),
            key=lambda x: (
                abs((x.datetime - ls_item.datetime).total_seconds()),
                x.properties.get("eo:cloud_cover", 100.0),
            ),
        )
        if not s2_candidates:
            raise RuntimeError(f"No low-cloud Sentinel-2 L2A scene found for {season_key}.")
        s2_item = planetary_computer.sign(s2_candidates[0])

    return ls_item, s2_item


def acquire_scene_pair(season_key: str = "summer_2026", force: bool = False) -> dict[str, Any]:
    """Acquire boundary + cropped Landsat C2 L2 and Sentinel-2 L2A bands for a season."""
    if season_key not in SEASON_PRESETS:
        raise ValueError(f"Unknown season_key '{season_key}'. Choose from {list(SEASON_PRESETS)}.")

    ensure_directories()
    boundary_path, _ = acquire_pune_boundary(force=force)
    boundary = gpd.read_file(boundary_path)
    minx, miny, maxx, maxy = boundary.total_bounds
    # Add ~1.5 km (~0.015 deg) buffer around Pune boundary for clean edge resampling
    crop_bbox = (float(minx - 0.015), float(miny - 0.015), float(maxx + 0.015), float(maxy + 0.015))

    scene_raw_dir = RAW_DIR / season_key
    manifest_path = scene_raw_dir / "manifest.json"
    if manifest_path.exists() and not force:
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        # Verify all expected cropped files exist
        all_ok = all(Path(info["path"]).exists() for info in existing.get("assets", {}).values())
        if all_ok:
            return existing

    catalog = pystac_client.Client.open(STAC_URL, modifier=planetary_computer.sign_inplace)
    ls_item, s2_item = _select_stac_items(catalog, crop_bbox, season_key)

    session = _http_session()
    assets_manifest: dict[str, Any] = {}

    for band in LANDSAT_ASSETS:
        asset = ls_item.assets[band]
        out_file = scene_raw_dir / f"landsat_{band}.tif"
        print(f"[{season_key}] Acquiring Landsat {band} ({ls_item.id}) -> {out_file.name}")
        info = _crop_remote_cog_to_file(session, asset.href, crop_bbox, out_file)
        info["sensor"] = "landsat"
        info["band"] = band
        info["raster_bands"] = _extract_band_metadata(asset.to_dict())
        assets_manifest[f"landsat_{band}"] = info

    for band in SENTINEL2_ASSETS:
        asset = s2_item.assets[band]
        out_file = scene_raw_dir / f"sentinel2_{band}.tif"
        print(f"[{season_key}] Acquiring Sentinel-2 {band} ({s2_item.id}) -> {out_file.name}")
        info = _crop_remote_cog_to_file(session, asset.href, crop_bbox, out_file)
        info["sensor"] = "sentinel2"
        info["band"] = band
        info["raster_bands"] = _extract_band_metadata(asset.to_dict())
        assets_manifest[f"sentinel2_{band}"] = info

    manifest = {
        "season_key": season_key,
        "season_label": SEASON_PRESETS[season_key]["label"],
        "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        "data_provider": "Microsoft Planetary Computer STAC (USGS Landsat C2 L2 & Copernicus Sentinel-2 L2A)",
        "crop_bbox_epsg4326": list(crop_bbox),
        "landsat": {
            "id": ls_item.id,
            "platform": ls_item.properties.get("platform"),
            "datetime_utc": ls_item.datetime.isoformat(),
            "cloud_cover_scene_pct": ls_item.properties.get("eo:cloud_cover"),
            "wrs_path": ls_item.properties.get("landsat:wrs_path"),
            "wrs_row": ls_item.properties.get("landsat:wrs_row"),
            "sun_elevation_deg": ls_item.properties.get("view:sun_elevation"),
            "collection": "landsat-c2-l2",
        },
        "sentinel2": {
            "id": s2_item.id,
            "platform": s2_item.properties.get("platform"),
            "datetime_utc": s2_item.datetime.isoformat(),
            "cloud_cover_scene_pct": s2_item.properties.get("eo:cloud_cover"),
            "mgrs_tile": s2_item.properties.get("s2:mgrs_tile"),
            "processing_baseline": s2_item.properties.get("s2:processing_baseline"),
            "collection": "sentinel-2-l2a",
        },
        "assets": assets_manifest,
    }

    scene_raw_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Acquire Pune satellite imagery and boundaries.")
    parser.add_argument(
        "--season",
        choices=list(SEASON_PRESETS.keys()),
        default="summer_2026",
        help="Target season preset to acquire.",
    )
    parser.add_argument("--force", action="store_true", help="Re-download cached crops.")
    args = parser.parse_args()
    manifest = acquire_scene_pair(season_key=args.season, force=args.force)
    print(f"Acquisition complete for {manifest['season_key']}:")
    print("  Landsat :", manifest["landsat"]["id"], manifest["landsat"]["datetime_utc"])
    print("  Sentinel:", manifest["sentinel2"]["id"], manifest["sentinel2"]["datetime_utc"])


if __name__ == "__main__":
    main()
