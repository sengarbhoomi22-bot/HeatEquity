"""Geospatial preprocessing, cloud/QA masking, and raster alignment for HeatEquity."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform_bounds

from pipeline.config import (
    KELVIN_TO_CELSIUS,
    LANDSAT_SR_OFFSET,
    LANDSAT_SR_SCALE,
    LANDSAT_ST_OFFSET_K,
    LANDSAT_ST_SCALE,
    LST_VALID_MAX_C,
    LST_VALID_MIN_C,
    PROCESSED_DIR,
    PUNE_BOUNDARY_PATH,
    RAW_DIR,
    SENTINEL2_SR_SCALE,
    TARGET_CRS,
    TARGET_RESOLUTION_M,
)

NODATA_F32 = -9999.0

# Sentinel-2 SCL classes considered invalid/cloudy:
# 0=No Data, 1=Saturated/Defective, 3=Cloud Shadow,
# 8=Cloud Medium Prob, 9=Cloud High Prob, 10=Thin Cirrus, 11=Snow/Ice
S2_INVALID_SCL_CLASSES = (0, 1, 3, 8, 9, 10, 11)


def _build_canonical_grid(boundary_utm: gpd.GeoDataFrame, res: float = TARGET_RESOLUTION_M):
    minx, miny, maxx, maxy = boundary_utm.total_bounds
    # Snap grid to exact multiples of resolution
    x0 = np.floor(minx / res) * res
    y1 = np.ceil(maxy / res) * res
    x1 = np.ceil(maxx / res) * res
    y0 = np.floor(miny / res) * res
    width = int(round((x1 - x0) / res))
    height = int(round((y1 - y0) / res))
    transform = from_origin(x0, y1, res, res)
    return transform, width, height, (float(x0), float(y0), float(x1), float(y1))


def _reproject_to_grid(
    src_path: Path,
    dst_shape: tuple[int, int],
    dst_transform: rasterio.Affine,
    dst_crs: str,
    resampling: Resampling,
    dst_dtype: np.dtype,
    src_nodata: float | int | None = None,
) -> np.ndarray:
    dst = np.zeros(dst_shape, dtype=dst_dtype)
    with rasterio.open(src_path) as src:
        effective_nodata = src.nodata if src_nodata is None else src_nodata
        reproject(
            source=rasterio.band(src, 1),
            destination=dst,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=effective_nodata,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            dst_nodata=effective_nodata if np.issubdtype(dst_dtype, np.integer) else np.nan,
            resampling=resampling,
        )
    return dst


def _write_geotiff(
    out_path: Path,
    arrays: list[np.ndarray],
    transform: rasterio.Affine,
    crs: str,
    nodata: float | int,
    dtype: str,
    descriptions: list[str] | None = None,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    height, width = arrays[0].shape
    with rasterio.open(
        out_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=len(arrays),
        dtype=dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="deflate",
        tiled=True,
    ) as dst:
        for idx, arr in enumerate(arrays, start=1):
            dst.write(arr, idx)
            if descriptions and idx - 1 < len(descriptions):
                dst.set_band_description(idx, descriptions[idx - 1])


def _safe_normalized_diff(band_a: np.ndarray, band_b: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    out = np.full(band_a.shape, NODATA_F32, dtype=np.float32)
    denom = band_a + band_b
    ok = valid_mask & np.isfinite(band_a) & np.isfinite(band_b) & (np.abs(denom) > 1e-6)
    vals = np.clip((band_a[ok] - band_b[ok]) / denom[ok], -1.0, 1.0)
    out[ok] = vals.astype(np.float32)
    return out


def preprocess_season(season_key: str = "summer_2026") -> dict[str, Any]:
    """Run full QA masking, thermal scaling, index computation, and clipping."""
    raw_dir = RAW_DIR / season_key
    manifest_path = raw_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing acquisition manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if not PUNE_BOUNDARY_PATH.exists():
        raise FileNotFoundError(f"Missing Pune boundary: {PUNE_BOUNDARY_PATH}")
    boundary_4326 = gpd.read_file(PUNE_BOUNDARY_PATH)
    boundary_utm = boundary_4326.to_crs(TARGET_CRS)

    dst_transform, width, height, bounds_utm = _build_canonical_grid(boundary_utm)
    dst_shape = (height, width)

    # Boolean mask: True inside Pune Municipal Corporation boundary
    pune_mask = ~geometry_mask(
        boundary_utm.geometry,
        out_shape=dst_shape,
        transform=dst_transform,
        invert=False,
    )

    # 1. Reproject Landsat QA_PIXEL (nearest neighbor to preserve bit flags)
    qa_pixel = _reproject_to_grid(
        Path(manifest["assets"]["landsat_qa_pixel"]["path"]),
        dst_shape,
        dst_transform,
        TARGET_CRS,
        Resampling.nearest,
        np.dtype(np.uint16),
        src_nodata=1,
    )

    # Bits: 0=Fill, 1=Dilated Cloud, 2=Cirrus, 3=Cloud, 4=Cloud Shadow, 5=Snow
    bad_qa_bits = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5)
    ls_cloud_or_fill = (qa_pixel & bad_qa_bits) != 0
    water_mask = pune_mask & ((qa_pixel & (1 << 7)) != 0)

    # 2. Reproject and convert Landsat Surface Temperature (ST_B10 / lwir11)
    lwir_raw = _reproject_to_grid(
        Path(manifest["assets"]["landsat_lwir11"]["path"]),
        dst_shape,
        dst_transform,
        TARGET_CRS,
        Resampling.bilinear,
        np.dtype(np.float32),
        src_nodata=0,
    )
    lwir_meta = manifest["assets"]["landsat_lwir11"].get("raster_bands", {})
    st_scale = float(lwir_meta.get("scale") or LANDSAT_ST_SCALE)
    st_offset = float(lwir_meta.get("offset") or LANDSAT_ST_OFFSET_K)

    lst_k = lwir_raw * st_scale + st_offset
    lst_c = lst_k - KELVIN_TO_CELSIUS

    ls_valid_mask = (
        pune_mask
        & (~ls_cloud_or_fill)
        & np.isfinite(lst_c)
        & (lwir_raw > 0)
        & (lst_c >= LST_VALID_MIN_C)
        & (lst_c <= LST_VALID_MAX_C)
    )
    lst_out = np.where(ls_valid_mask, lst_c, NODATA_F32).astype(np.float32)

    # 3. Reproject and scale Landsat optical/SWIR bands
    ls_bands: dict[str, np.ndarray] = {}
    for band in ("blue", "green", "red", "nir08", "swir16"):
        raw_b = _reproject_to_grid(
            Path(manifest["assets"][f"landsat_{band}"]["path"]),
            dst_shape,
            dst_transform,
            TARGET_CRS,
            Resampling.bilinear,
            np.dtype(np.float32),
            src_nodata=0,
        )
        b_meta = manifest["assets"][f"landsat_{band}"].get("raster_bands", {})
        b_scale = float(b_meta.get("scale") or LANDSAT_SR_SCALE)
        b_offset = float(b_meta.get("offset") if b_meta.get("offset") is not None else LANDSAT_SR_OFFSET)
        sr = np.clip(raw_b * b_scale + b_offset, 0.0, 1.0)
        ls_bands[band] = np.where(ls_valid_mask & (raw_b > 0), sr, np.nan).astype(np.float32)

    ls_ndvi = _safe_normalized_diff(ls_bands["nir08"], ls_bands["red"], ls_valid_mask)
    ls_ndbi = _safe_normalized_diff(ls_bands["swir16"], ls_bands["nir08"], ls_valid_mask)
    ls_ndwi = _safe_normalized_diff(ls_bands["green"], ls_bands["nir08"], ls_valid_mask)

    # 4. Reproject and mask Sentinel-2 L2A bands (10m averaged -> 30m, 20m bilinear -> 30m)
    s2_scl = _reproject_to_grid(
        Path(manifest["assets"]["sentinel2_SCL"]["path"]),
        dst_shape,
        dst_transform,
        TARGET_CRS,
        Resampling.nearest,
        np.dtype(np.uint8),
        src_nodata=0,
    )
    s2_invalid = np.isin(s2_scl, S2_INVALID_SCL_CLASSES)
    s2_valid_mask = pune_mask & (~s2_invalid)

    s2_bands: dict[str, np.ndarray] = {}
    for band in ("B02", "B03", "B04", "B08", "B11"):
        resamp = Resampling.bilinear if band == "B11" else Resampling.average
        raw_s2 = _reproject_to_grid(
            Path(manifest["assets"][f"sentinel2_{band}"]["path"]),
            dst_shape,
            dst_transform,
            TARGET_CRS,
            resamp,
            np.dtype(np.float32),
            src_nodata=0,
        )
        b_meta = manifest["assets"][f"sentinel2_{band}"].get("raster_bands", {})
        b_scale = float(b_meta.get("scale") or SENTINEL2_SR_SCALE)
        # Note: Sentinel-2 Processing Baseline 04.00+ includes offset -0.1 (-1000 * 0.0001)
        b_offset = float(b_meta.get("offset") if b_meta.get("offset") is not None else 0.0)
        sr_s2 = np.clip(raw_s2 * b_scale + b_offset, 0.0, 1.0)
        valid_b = s2_valid_mask & np.isfinite(raw_s2) & (raw_s2 > 0)
        s2_bands[band] = np.where(valid_b, sr_s2, np.nan).astype(np.float32)

    s2_valid_all = (
        s2_valid_mask
        & np.isfinite(s2_bands["B04"])
        & np.isfinite(s2_bands["B08"])
        & np.isfinite(s2_bands["B11"])
    )
    s2_ndvi = _safe_normalized_diff(s2_bands["B08"], s2_bands["B04"], s2_valid_all)
    s2_ndbi = _safe_normalized_diff(s2_bands["B11"], s2_bands["B08"], s2_valid_all)
    s2_ndwi = _safe_normalized_diff(s2_bands["B03"], s2_bands["B08"], s2_valid_all)

    # Save processed GeoTIFFs
    out_dir = PROCESSED_DIR / season_key
    out_dir.mkdir(parents=True, exist_ok=True)

    _write_geotiff(out_dir / "lst_celsius.tif", [lst_out], dst_transform, TARGET_CRS, NODATA_F32, "float32", ["LST_C"])
    _write_geotiff(
        out_dir / "landsat_indices.tif",
        [ls_ndvi, ls_ndbi, ls_ndwi],
        dst_transform,
        TARGET_CRS,
        NODATA_F32,
        "float32",
        ["Landsat_NDVI", "Landsat_NDBI", "Landsat_NDWI"],
    )
    _write_geotiff(
        out_dir / "sentinel2_indices.tif",
        [s2_ndvi, s2_ndbi, s2_ndwi],
        dst_transform,
        TARGET_CRS,
        NODATA_F32,
        "float32",
        ["S2_NDVI", "S2_NDBI", "S2_NDWI"],
    )

    # Save Sentinel-2 30m feature stack for ML modeling
    s2_feature_arrays = []
    for b in ("B02", "B03", "B04", "B08", "B11"):
        arr = np.where(s2_valid_all, s2_bands[b], NODATA_F32).astype(np.float32)
        s2_feature_arrays.append(arr)
    s2_feature_arrays.extend([s2_ndvi, s2_ndbi, s2_ndwi])
    _write_geotiff(
        out_dir / "sentinel2_features_30m.tif",
        s2_feature_arrays,
        dst_transform,
        TARGET_CRS,
        NODATA_F32,
        "float32",
        ["B02", "B03", "B04", "B08", "B11", "S2_NDVI", "S2_NDBI", "S2_NDWI"],
    )

    # Save binary masks (uint8)
    _write_geotiff(
        out_dir / "masks.tif",
        [
            pune_mask.astype(np.uint8),
            ls_valid_mask.astype(np.uint8),
            s2_valid_all.astype(np.uint8),
            water_mask.astype(np.uint8),
            (pune_mask & ls_cloud_or_fill).astype(np.uint8),
        ],
        dst_transform,
        TARGET_CRS,
        255,
        "uint8",
        ["pune_boundary", "landsat_valid", "sentinel2_valid", "water", "landsat_cloud_masked"],
    )

    bounds_4326 = transform_bounds(TARGET_CRS, "EPSG:4326", *bounds_utm)
    pune_px = int(pune_mask.sum())
    ls_valid_px = int(ls_valid_mask.sum())
    s2_valid_px = int(s2_valid_all.sum())
    water_px = int((ls_valid_mask & water_mask).sum())
    cloud_px = int((pune_mask & ls_cloud_or_fill).sum())

    summary = {
        "season_key": season_key,
        "crs": TARGET_CRS,
        "resolution_m": TARGET_RESOLUTION_M,
        "shape": [int(height), int(width)],
        "transform": list(dst_transform)[:6],
        "bounds_utm": list(bounds_utm),
        "bounds_epsg4326": [float(v) for v in bounds_4326],
        "pixel_area_m2": float(TARGET_RESOLUTION_M * TARGET_RESOLUTION_M),
        "pune_total_pixels": pune_px,
        "pune_area_km2": round(pune_px * 900.0 / 1e6, 2),
        "landsat_valid_pixels": ls_valid_px,
        "landsat_valid_pct": round(100.0 * ls_valid_px / max(pune_px, 1), 2),
        "landsat_cloud_masked_pixels": cloud_px,
        "landsat_cloud_masked_pct": round(100.0 * cloud_px / max(pune_px, 1), 2),
        "water_pixels": water_px,
        "sentinel2_valid_pixels": s2_valid_px,
        "sentinel2_valid_pct": round(100.0 * s2_valid_px / max(pune_px, 1), 2),
        "scaling": {
            "landsat_st_scale": st_scale,
            "landsat_st_offset_k": st_offset,
            "landsat_qa_masked_bits": [0, 1, 2, 3, 4, 5],
            "sentinel2_scl_masked_classes": list(S2_INVALID_SCL_CLASSES),
        },
    }
    (out_dir / "preprocess_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Preprocess Pune satellite rasters.")
    parser.add_argument("--season", default="summer_2026")
    args = parser.parse_args()
    summary = preprocess_season(args.season)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
