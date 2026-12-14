"""Export processed EPSG:32643 GeoTIFFs to Web-Mercator (EPSG:3857) Leaflet overlays
and compact Int16 binary inspection grids for instant browser pixel queries.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import rasterio
from PIL import Image
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from pipeline.config import FRONTEND_DATA_DIR, PROCESSED_DIR
from pipeline.preprocess import NODATA_F32


def _warp_to_3857(
    src_path: Path,
    band: int = 1,
    max_dim: int | None = None,
    resampling: Resampling = Resampling.bilinear,
) -> tuple[np.ndarray, list[list[float]], dict[str, Any]]:
    with rasterio.open(src_path) as src:
        dst_crs = "EPSG:3857"
        transform, width, height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )
        if max_dim and max(width, height) > max_dim:
            scale = max_dim / float(max(width, height))
            new_w = max(1, int(round(width * scale)))
            new_h = max(1, int(round(height * scale)))
            transform = transform * rasterio.Affine.scale(width / new_w, height / new_h)
            width, height = new_w, new_h

        dst = np.full((height, width), np.nan, dtype=np.float32)
        reproject(
            source=rasterio.band(src, band),
            destination=dst,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=src.nodata if src.nodata is not None else NODATA_F32,
            dst_transform=transform,
            dst_crs=dst_crs,
            dst_nodata=np.nan,
            resampling=resampling,
        )

        # Compute exact EPSG:3857 bounds -> EPSG:4326 [[south, west], [north, east]]
        x0, y1 = transform.c, transform.f
        x1 = x0 + width * transform.a
        y0 = y1 + height * transform.e
        west, south, east, north = transform_bounds(dst_crs, "EPSG:4326", x0, y0, x1, y1)
        leaflet_bounds = [[float(south), float(west)], [float(north), float(east)]]
        meta = {
            "width": int(width),
            "height": int(height),
            "bounds_leaflet": leaflet_bounds,
            "bounds_3857": [float(x0), float(y0), float(x1), float(y1)],
        }
        return dst, leaflet_bounds, meta


def _render_rgba_png(
    arr: np.ndarray,
    cmap_name: str,
    vmin: float,
    vmax: float,
    out_png: Path,
    alpha: int = 225,
) -> None:
    cmap = plt.get_cmap(cmap_name)
    valid = np.isfinite(arr)
    norm = np.zeros_like(arr, dtype=np.float32)
    norm[valid] = np.clip((arr[valid] - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
    rgba = (cmap(norm) * 255).astype(np.uint8)
    rgba[~valid, 3] = 0
    rgba[valid, 3] = alpha
    out_png.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(out_png, optimize=True)


def _render_hotspot_png(
    lst_arr: np.ndarray,
    hotspot_thresh: float,
    coolspot_thresh: float,
    out_png: Path,
) -> None:
    h, w = lst_arr.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    valid = np.isfinite(lst_arr)
    hot = valid & (lst_arr >= hotspot_thresh)
    cool = valid & (lst_arr <= coolspot_thresh)
    # Crimson for heat hotspots (+1 sigma), Cerulean blue for coolspots (-1 sigma)
    rgba[hot] = [220, 38, 38, 210]
    rgba[cool] = [14, 165, 233, 200]
    Image.fromarray(rgba, mode="RGBA").save(out_png, optimize=True)


def export_web_rasters(season_key: str = "summer_2026") -> dict[str, Any]:
    """Generate aligned EPSG:3857 PNG overlays and binary inspection grid."""
    proc_dir = PROCESSED_DIR / season_key
    fe_dir = FRONTEND_DATA_DIR / season_key
    fe_dir.mkdir(parents=True, exist_ok=True)

    stats_path = fe_dir / "heat_statistics.json"
    stats = json.loads(stats_path.read_text(encoding="utf-8"))

    # Use P02 and P98 of all-Pune LST for high-contrast, outlier-robust thermal color scale
    lst_3857, bounds_leaflet, meta = _warp_to_3857(proc_dir / "lst_celsius.tif", band=1)
    valid_lst = lst_3857[np.isfinite(lst_3857)]
    lst_vmin = round(float(np.percentile(valid_lst, 2)), 1)
    lst_vmax = round(float(np.percentile(valid_lst, 98)), 1)

    _render_rgba_png(lst_3857, "inferno", lst_vmin, lst_vmax, fe_dir / "lst_overlay.png")

    hotspot_thresh = float(stats["thermal_zones"]["hotspot_threshold_c"])
    coolspot_thresh = float(stats["thermal_zones"]["coolspot_threshold_c"])
    _render_hotspot_png(lst_3857, hotspot_thresh, coolspot_thresh, fe_dir / "hotspots_overlay.png")

    s2_ndvi_3857, _, _ = _warp_to_3857(proc_dir / "sentinel2_indices.tif", band=1)
    _render_rgba_png(s2_ndvi_3857, "YlGn", -0.1, 0.7, fe_dir / "ndvi_overlay.png")

    s2_ndbi_3857, _, _ = _warp_to_3857(proc_dir / "sentinel2_indices.tif", band=2)
    _render_rgba_png(s2_ndbi_3857, "RdYlBu_r", -0.35, 0.35, fe_dir / "ndbi_overlay.png")

    ml_path = proc_dir / "ml_predicted_lst_c.tif"
    has_ml = ml_path.exists()
    if has_ml:
        ml_pred_3857, _, _ = _warp_to_3857(ml_path, band=1)
        _render_rgba_png(ml_pred_3857, "inferno", lst_vmin, lst_vmax, fe_dir / "ml_lst_overlay.png")
        ml_resid_3857, _, _ = _warp_to_3857(ml_path, band=2)
        _render_rgba_png(ml_resid_3857, "coolwarm", -6.0, 6.0, fe_dir / "ml_residual_overlay.png")

    # Export ~500px wide quantized Int16 binary grid for instant frontend pixel inspection
    grid_max_dim = 520
    g_lst, g_bounds, g_meta = _warp_to_3857(proc_dir / "lst_celsius.tif", band=1, max_dim=grid_max_dim)
    g_ndvi, _, _ = _warp_to_3857(proc_dir / "sentinel2_indices.tif", band=1, max_dim=grid_max_dim)
    g_ndbi, _, _ = _warp_to_3857(proc_dir / "sentinel2_indices.tif", band=2, max_dim=grid_max_dim)
    if has_ml:
        g_ml, _, _ = _warp_to_3857(ml_path, band=1, max_dim=grid_max_dim)
    else:
        g_ml = np.full_like(g_lst, np.nan)

    INT16_NODATA = -32768

    def _quantize(arr: np.ndarray, scale: float) -> np.ndarray:
        out = np.full(arr.shape, INT16_NODATA, dtype=np.int16)
        ok = np.isfinite(arr)
        out[ok] = np.clip(np.round(arr[ok] * scale), -32767, 32767).astype(np.int16)
        return out

    stacked = np.stack(
        [
            _quantize(g_lst, 100.0),
            _quantize(g_ndvi, 1000.0),
            _quantize(g_ndbi, 1000.0),
            _quantize(g_ml, 100.0),
        ],
        axis=0,
    )  # shape: (4, H, W), C-order
    (fe_dir / "inspect_grid.bin").write_bytes(stacked.astype("<i2").tobytes())

    overlay_manifest = {
        "season_key": season_key,
        "bounds_leaflet": bounds_leaflet,
        "overlay_dimensions": [meta["height"], meta["width"]],
        "layers": {
            "lst": {
                "url": f"/data/{season_key}/lst_overlay.png",
                "label": "Land Surface Temperature (°C)",
                "colormap": "inferno",
                "vmin": lst_vmin,
                "vmax": lst_vmax,
                "unit": "°C",
            },
            "ndvi": {
                "url": f"/data/{season_key}/ndvi_overlay.png",
                "label": "Vegetation Index (Sentinel-2 NDVI)",
                "colormap": "YlGn",
                "vmin": -0.1,
                "vmax": 0.7,
                "unit": "index",
            },
            "ndbi": {
                "url": f"/data/{season_key}/ndbi_overlay.png",
                "label": "Built-Up Index (Sentinel-2 NDBI)",
                "colormap": "RdYlBu_r",
                "vmin": -0.35,
                "vmax": 0.35,
                "unit": "index",
            },
            "hotspots": {
                "url": f"/data/{season_key}/hotspots_overlay.png",
                "label": "Thermal Hotspots (+1σ) & Coolspots (-1σ)",
                "hotspot_threshold_c": hotspot_thresh,
                "coolspot_threshold_c": coolspot_thresh,
            },
        },
        "inspect_grid": {
            "url": f"/data/{season_key}/inspect_grid.bin",
            "width": g_meta["width"],
            "height": g_meta["height"],
            "bounds_3857": g_meta["bounds_3857"],
            "bounds_leaflet": g_bounds,
            "nodata": INT16_NODATA,
            "bands": [
                {"key": "lst_c", "scale": 100.0},
                {"key": "ndvi", "scale": 1000.0},
                {"key": "ndbi", "scale": 1000.0},
                {"key": "ml_lst_c", "scale": 100.0},
            ],
        },
    }

    if has_ml:
        overlay_manifest["layers"]["ml_lst"] = {
            "url": f"/data/{season_key}/ml_lst_overlay.png",
            "label": "ML Spatial LST Estimate (°C)",
            "colormap": "inferno",
            "vmin": lst_vmin,
            "vmax": lst_vmax,
            "unit": "°C",
        }
        overlay_manifest["layers"]["ml_residual"] = {
            "url": f"/data/{season_key}/ml_residual_overlay.png",
            "label": "ML Residual (Predicted - Observed °C)",
            "colormap": "coolwarm",
            "vmin": -6.0,
            "vmax": 6.0,
            "unit": "°C",
        }

    (fe_dir / "overlay_manifest.json").write_text(json.dumps(overlay_manifest, indent=2), encoding="utf-8")
    return overlay_manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Export web overlays for Leaflet.")
    parser.add_argument("--season", default="summer_2026")
    args = parser.parse_args()
    res = export_web_rasters(args.season)
    print("Exported web overlays:", list(res["layers"].keys()), "bounds:", res["bounds_leaflet"])


if __name__ == "__main__":
    main()
