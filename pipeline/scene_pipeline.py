"""Real-time Landsat 8/9 C2 L2 scene acquisition, QA masking, and LST processing."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import geopandas as gpd
import matplotlib
import numpy as np
import planetary_computer
import pystac_client
import rasterio
import requests
from PIL import Image
from pystac_client.stac_api_io import StacApiIO
from rasterio.features import geometry_mask, rasterize
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds
from rasterio.windows import Window, from_bounds
from requests.adapters import HTTPAdapter
from scipy import stats as scipy_stats
from urllib3.util.retry import Retry

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from pipeline.config import (
    KELVIN_TO_CELSIUS,
    LANDSAT_PLATFORMS,
    LANDSAT_SR_OFFSET,
    LANDSAT_SR_SCALE,
    LANDSAT_ST_OFFSET_K,
    LANDSAT_ST_QA_SCALE,
    LANDSAT_ST_SCALE,
    LST_FORMULA,
    MAX_SCENE_CLOUD_COVER_PCT,
    MIN_PMC_VALID_PIXEL_PCT,
    NODATA_F32,
    PUNE_BOUNDARY_PATH,
    PUNE_SEARCH_BBOX,
    PUNE_WARDS_PATH,
    SCENES_DIR,
    STAC_COLLECTION,
    STAC_URL,
    ensure_directories,
)

DATAMEET_WARDS_URL = (
    "https://raw.githubusercontent.com/datameet/Municipal_Spatial_Data/"
    "master/Pune/pune-electoral-wards_2022.geojson"
)

IST_OFFSET = timezone(timedelta(hours=5, minutes=30))


def _http_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(total=4, backoff_factor=1.0, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retries))
    session.headers.update({"User-Agent": "HeatEquity-Pune-Pipeline/2.0"})
    return session


def ensure_pune_boundaries(force: bool = False) -> tuple[Path, Path]:
    """Download and validate PMC 2022 electoral wards and dissolved boundary."""
    ensure_directories()
    if PUNE_BOUNDARY_PATH.exists() and PUNE_WARDS_PATH.exists() and not force:
        return PUNE_BOUNDARY_PATH, PUNE_WARDS_PATH

    session = _http_session()
    resp = session.get(DATAMEET_WARDS_URL, timeout=45)
    resp.raise_for_status()

    PUNE_WARDS_PATH.write_bytes(resp.content)
    wards = gpd.read_file(PUNE_WARDS_PATH)
    wards = wards.set_crs("EPSG:4326") if wards.crs is None else wards.to_crs("EPSG:4326")
    wards["geometry"] = wards.geometry.buffer(0)
    wards.to_file(PUNE_WARDS_PATH, driver="GeoJSON")

    dissolved_geom = wards.union_all()
    boundary = gpd.GeoDataFrame(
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
    boundary.to_file(PUNE_BOUNDARY_PATH, driver="GeoJSON")
    return PUNE_BOUNDARY_PATH, PUNE_WARDS_PATH


def query_candidate_scenes(limit: int = 15) -> list[Any]:
    """Query Planetary Computer STAC for Landsat 8/9 C2 L2 scenes over Pune, newest first."""
    stac_io = StacApiIO(
        max_retries=Retry(total=4, backoff_factor=1.5, status_forcelist=[429, 500, 502, 503, 504])
    )
    catalog = pystac_client.Client.open(
        STAC_URL, modifier=planetary_computer.sign_inplace, stac_io=stac_io
    )
    search = catalog.search(
        collections=[STAC_COLLECTION],
        bbox=PUNE_SEARCH_BBOX,
        query={
            "platform": {"in": LANDSAT_PLATFORMS},
            "eo:cloud_cover": {"lt": MAX_SCENE_CLOUD_COVER_PCT},
        },
        sortby=[{"field": "properties.datetime", "direction": "desc"}],
        limit=limit,
    )
    items = list(search.items())
    items.sort(key=lambda it: it.datetime, reverse=True)
    return items


def _download_cog_native_window(
    session: requests.Session,
    signed_url: str,
    crop_bbox_4326: tuple[float, float, float, float],
    ref_grid: tuple[rasterio.Affine, int, int, str] | None = None,
) -> tuple[np.ndarray, rasterio.Affine, str, Any]:
    """Download remote COG to temp file and read exact native-grid Pune window (zero resampling)."""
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
            if ref_grid is None:
                minx, miny, maxx, maxy = transform_bounds("EPSG:4326", src.crs, *crop_bbox_4326)
                win = from_bounds(minx, miny, maxx, maxy, transform=src.transform)
                col_off = max(0, int(np.floor(win.col_off)))
                row_off = max(0, int(np.floor(win.row_off)))
                col_end = min(src.width, int(np.ceil(win.col_off + win.width)))
                row_end = min(src.height, int(np.ceil(win.row_off + win.height)))
                clamped = Window(col_off, row_off, col_end - col_off, row_end - row_off)
                data = src.read(1, window=clamped)
                out_transform = src.window_transform(clamped)
                return data, out_transform, src.crs.to_string(), src.nodata

            ref_transform, ref_w, ref_h, ref_crs = ref_grid
            if src.crs.to_string() == ref_crs and src.res == (abs(ref_transform.a), abs(ref_transform.e)):
                # Exact aligned pixel window when sharing scene grid
                win = from_bounds(
                    ref_transform.c,
                    ref_transform.f + ref_h * ref_transform.e,
                    ref_transform.c + ref_w * ref_transform.a,
                    ref_transform.f,
                    transform=src.transform,
                )
                col_off = int(round(win.col_off))
                row_off = int(round(win.row_off))
                if (
                    0 <= col_off
                    and 0 <= row_off
                    and col_off + ref_w <= src.width
                    and row_off + ref_h <= src.height
                    and abs(win.col_off - col_off) < 1e-3
                    and abs(win.row_off - row_off) < 1e-3
                ):
                    data = src.read(1, window=Window(col_off, row_off, ref_w, ref_h))
                    return data, ref_transform, ref_crs, src.nodata

            # Fallback nearest-neighbor reproject if grid differs
            dst = np.full((ref_h, ref_w), src.nodata if src.nodata is not None else 0, dtype=src.dtypes[0])
            reproject(
                source=rasterio.band(src, 1),
                destination=dst,
                src_transform=src.transform,
                src_crs=src.crs,
                src_nodata=src.nodata,
                dst_transform=ref_transform,
                dst_crs=ref_crs,
                dst_nodata=src.nodata,
                resampling=Resampling.nearest,
            )
            return dst, ref_transform, ref_crs, src.nodata
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _write_geotiff(
    out_path: Path,
    arrays: list[np.ndarray],
    transform: rasterio.Affine,
    crs: str,
    nodata: float | int,
    dtype: str,
    descriptions: list[str],
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    h, w = arrays[0].shape
    with rasterio.open(
        out_path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=len(arrays),
        dtype=dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="deflate",
        tiled=True,
    ) as dst:
        for i, arr in enumerate(arrays, start=1):
            dst.write(arr, i)
            dst.set_band_description(i, descriptions[i - 1])


def _safe_nd(a: np.ndarray, b: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    out = np.full(a.shape, NODATA_F32, dtype=np.float32)
    denom = a + b
    ok = valid_mask & np.isfinite(a) & np.isfinite(b) & (np.abs(denom) > 1e-6)
    out[ok] = np.clip((a[ok] - b[ok]) / denom[ok], -1.0, 1.0).astype(np.float32)
    return out


def _summary_stats(arr: np.ndarray) -> dict[str, Any]:
    return {
        "count": int(arr.size),
        "mean": round(float(np.mean(arr)), 4),
        "median": round(float(np.median(arr)), 4),
        "std": round(float(np.std(arr)), 4),
        "min": round(float(np.min(arr)), 4),
        "max": round(float(np.max(arr)), 4),
        "p10": round(float(np.percentile(arr, 10)), 4),
        "p90": round(float(np.percentile(arr, 90)), 4),
    }


def _corr_pair(x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    ok = np.isfinite(x) & np.isfinite(y)
    xv, yv = x[ok], y[ok]
    if xv.size < 10:
        return {"n": int(xv.size), "pearson_r": None, "spearman_rho": None}
    pr, _ = scipy_stats.pearsonr(xv, yv)
    sr, _ = scipy_stats.spearmanr(xv, yv)
    return {
        "n": int(xv.size),
        "pearson_r": round(float(pr), 4),
        "spearman_rho": round(float(sr), 4),
    }


def _warp_to_3857(
    src_path: Path,
    band: int = 1,
    max_dim: int | None = None,
    resampling: Resampling = Resampling.nearest,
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
        x0, y1 = transform.c, transform.f
        x1 = x0 + width * transform.a
        y0 = y1 + height * transform.e
        west, south, east, north = transform_bounds(dst_crs, "EPSG:4326", x0, y0, x1, y1)
        bounds_leaflet = [[float(south), float(west)], [float(north), float(east)]]
        return dst, bounds_leaflet, {
            "width": int(width),
            "height": int(height),
            "bounds_3857": [float(x0), float(y0), float(x1), float(y1)],
        }


def _render_rgba_png(arr: np.ndarray, cmap_name: str, vmin: float, vmax: float, out_png: Path) -> None:
    cmap = plt.get_cmap(cmap_name)
    valid = np.isfinite(arr)
    norm = np.zeros_like(arr, dtype=np.float32)
    norm[valid] = np.clip((arr[valid] - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
    rgba = (cmap(norm) * 255).astype(np.uint8)
    rgba[~valid, 3] = 0
    rgba[valid, 3] = 225
    Image.fromarray(rgba, mode="RGBA").save(out_png, optimize=True)


def _render_hotspot_png(lst_arr: np.ndarray, hotspot_c: float, coolspot_c: float, out_png: Path) -> None:
    h, w = lst_arr.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    valid = np.isfinite(lst_arr)
    rgba[valid & (lst_arr >= hotspot_c)] = [220, 38, 38, 215]
    rgba[valid & (lst_arr <= coolspot_c)] = [14, 165, 233, 200]
    Image.fromarray(rgba, mode="RGBA").save(out_png, optimize=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def evaluate_and_process_scene(item: Any, target_dir: Path) -> dict[str, Any] | None:
    """Validate >=80% unmasked PMC coverage for a STAC item and process into target_dir.

    Returns the metadata dictionary if usable (>=80% valid pixels in PMC), else None.
    """
    boundary_path, wards_path = ensure_pune_boundaries()
    boundary_4326 = gpd.read_file(boundary_path)
    minx, miny, maxx, maxy = boundary_4326.total_bounds
    crop_bbox = (float(minx), float(miny), float(maxx), float(maxy))

    item = planetary_computer.sign(item)
    session = _http_session()

    # 1. Download & check lwir11 + qa_pixel first for >=80% valid PMC pixels
    lwir_dn, grid_transform, grid_crs, _ = _download_cog_native_window(
        session, item.assets["lwir11"].href, crop_bbox
    )
    h, w = lwir_dn.shape
    ref_grid = (grid_transform, w, h, grid_crs)

    qa_pixel, _, _, _ = _download_cog_native_window(
        session, item.assets["qa_pixel"].href, crop_bbox, ref_grid=ref_grid
    )

    boundary_utm = boundary_4326.to_crs(grid_crs)
    pune_mask = ~geometry_mask(
        boundary_utm.geometry,
        out_shape=(h, w),
        transform=grid_transform,
        invert=False,
    )

    # Mask Fill(0), Dilated Cloud(1), Cirrus(2), Cloud(3), Cloud Shadow(4), Snow(5)
    bad_qa_bits = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5)
    cloud_or_fill = (qa_pixel & bad_qa_bits) != 0
    water_mask = pune_mask & ((qa_pixel & (1 << 7)) != 0)
    valid_mask = pune_mask & (~cloud_or_fill) & (lwir_dn > 0)

    pune_px = int(pune_mask.sum())
    valid_px = int(valid_mask.sum())
    valid_pct = 100.0 * valid_px / max(pune_px, 1)
    cloud_masked_pct = 100.0 * int((pune_mask & cloud_or_fill).sum()) / max(pune_px, 1)

    if valid_pct < MIN_PMC_VALID_PIXEL_PCT:
        print(
            f"Skipping {item.id}: valid_pixel_pct={valid_pct:.2f}% < {MIN_PMC_VALID_PIXEL_PCT}%"
        )
        return None

    # 2. Compute exact LST (°C) from raw DN: DN 0 = no data
    kelvin = lwir_dn.astype(np.float64) * LANDSAT_ST_SCALE + LANDSAT_ST_OFFSET_K
    celsius = kelvin - KELVIN_TO_CELSIUS
    lst_out = np.where(valid_mask, celsius, NODATA_F32).astype(np.float32)
    raw_dn_out = np.where(valid_mask, lwir_dn, 0).astype(np.uint16)

    # 3. Read ST uncertainty band ("qa" = ST_QA, Kelvin * 0.01) if available
    st_unc_out = np.full((h, w), NODATA_F32, dtype=np.float32)
    st_qa_mean_c = None
    if "qa" in item.assets:
        qa_raw, _, _, qa_nodata = _download_cog_native_window(
            session, item.assets["qa"].href, crop_bbox, ref_grid=ref_grid
        )
        qa_valid = valid_mask & (qa_raw != (qa_nodata if qa_nodata is not None else -9999)) & (qa_raw >= 0)
        if np.any(qa_valid):
            unc_vals = qa_raw.astype(np.float32) * LANDSAT_ST_QA_SCALE
            st_unc_out = np.where(qa_valid, unc_vals, NODATA_F32).astype(np.float32)
            st_qa_mean_c = round(float(np.mean(st_unc_out[qa_valid])), 3)

    # 4. Read Landsat SR optical/SWIR bands from the SAME scene for NDVI, NDBI, NDWI
    sr_bands: dict[str, np.ndarray] = {}
    for band in ("green", "red", "nir08", "swir16"):
        raw_b, _, _, _ = _download_cog_native_window(
            session, item.assets[band].href, crop_bbox, ref_grid=ref_grid
        )
        sr = np.clip(raw_b.astype(np.float32) * LANDSAT_SR_SCALE + LANDSAT_SR_OFFSET, 0.0, 1.0)
        sr_bands[band] = np.where(valid_mask & (raw_b > 0), sr, np.nan).astype(np.float32)

    ndvi = _safe_nd(sr_bands["nir08"], sr_bands["red"], valid_mask)
    ndbi = _safe_nd(sr_bands["swir16"], sr_bands["nir08"], valid_mask)
    ndwi = _safe_nd(sr_bands["green"], sr_bands["nir08"], valid_mask)

    # 5. Write processed GeoTIFFs into target_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    lst_tif = target_dir / "lst_celsius.tif"
    _write_geotiff(lst_tif, [lst_out], grid_transform, grid_crs, NODATA_F32, "float32", ["LST_C"])
    _write_geotiff(target_dir / "raw_dn.tif", [raw_dn_out], grid_transform, grid_crs, 0, "uint16", ["ST_B10_DN"])
    _write_geotiff(target_dir / "qa_pixel.tif", [qa_pixel.astype(np.uint16)], grid_transform, grid_crs, 1, "uint16", ["QA_PIXEL"])
    _write_geotiff(target_dir / "st_uncertainty_c.tif", [st_unc_out], grid_transform, grid_crs, NODATA_F32, "float32", ["ST_QA_C"])
    _write_geotiff(
        target_dir / "indices.tif",
        [ndvi, ndbi, ndwi],
        grid_transform,
        grid_crs,
        NODATA_F32,
        "float32",
        ["NDVI", "NDBI", "NDWI"],
    )
    _write_geotiff(
        target_dir / "masks.tif",
        [
            pune_mask.astype(np.uint8),
            valid_mask.astype(np.uint8),
            water_mask.astype(np.uint8),
            (pune_mask & cloud_or_fill).astype(np.uint8),
        ],
        grid_transform,
        grid_crs,
        255,
        "uint8",
        ["pune_mask", "valid_mask", "water_mask", "cloud_masked"],
    )

    # 6. Compute statistics from THIS raster only
    land_valid = valid_mask & (~water_mask)
    lst_all_vals = lst_out[valid_mask]
    lst_land_vals = lst_out[land_valid]
    lst_all_stats = _summary_stats(lst_all_vals)
    lst_land_stats = _summary_stats(lst_land_vals)

    hotspot_thresh = float(lst_land_stats["mean"] + lst_land_stats["std"])
    coolspot_thresh = float(lst_land_stats["mean"] - lst_land_stats["std"])
    hotspot_mask = land_valid & (lst_out >= hotspot_thresh)
    coolspot_mask = land_valid & (lst_out <= coolspot_thresh)

    px_area_km2 = 900.0 / 1e6
    ndvi_land_ok = land_valid & (ndvi != NODATA_F32)
    ndbi_land_ok = land_valid & (ndbi != NODATA_F32)
    ndvi_vals = ndvi[ndvi_land_ok]
    ndbi_vals = ndbi[ndbi_land_ok]

    # Land-cover thermal contrast
    dense_veg = ndvi_land_ok & (ndvi >= 0.4)
    sparse_built = ndvi_land_ok & (ndvi < 0.2)
    built_pos = ndbi_land_ok & (ndbi > 0.0)
    non_built = ndbi_land_ok & (ndbi <= 0.0)

    hist_counts, hist_edges = np.histogram(lst_all_vals, bins=24)
    lst_histogram = [
        {
            "bin_start_c": round(float(hist_edges[i]), 2),
            "bin_end_c": round(float(hist_edges[i + 1]), 2),
            "bin_mid_c": round(float(0.5 * (hist_edges[i] + hist_edges[i + 1])), 2),
            "count": int(hist_counts[i]),
            "pct": round(100.0 * float(hist_counts[i]) / max(int(lst_all_vals.size), 1), 2),
        }
        for i in range(len(hist_counts))
    ]

    # Ward stats
    wards_4326 = gpd.read_file(wards_path)
    wards_utm = wards_4326.to_crs(grid_crs)
    ward_raster = rasterize(
        shapes=[(geom, idx + 1) for idx, geom in enumerate(wards_utm.geometry)],
        out_shape=(h, w),
        transform=grid_transform,
        fill=0,
        dtype="int32",
    )
    ward_records: list[dict[str, Any]] = []
    ward_by_idx: dict[int, dict[str, Any]] = {}
    city_land_mean = lst_land_stats["mean"]
    for idx, row in wards_utm.iterrows():
        wm = ward_raster == (idx + 1)
        wv = wm & valid_mask
        wl = wm & land_valid
        if int(wv.sum()) == 0:
            continue
        vals = lst_out[wl] if int(wl.sum()) > 10 else lst_out[wv]
        w_ndvi = ndvi[wm & ndvi_land_ok]
        w_ndbi = ndbi[wm & ndbi_land_ok]
        mean_v = float(np.mean(vals))
        rec = {
            "wardnum": int(row["wardnum"]),
            "name": str(row["Name2"]).strip(),
            "area_km2": round(float(wm.sum()) * px_area_km2, 2),
            "valid_pct": round(100.0 * float(wv.sum()) / max(int(wm.sum()), 1), 1),
            "mean_lst_c": round(mean_v, 2),
            "min_lst_c": round(float(np.min(vals)), 2),
            "max_lst_c": round(float(np.max(vals)), 2),
            "anomaly_vs_city_c": round(mean_v - city_land_mean, 2),
            "hotspot_pct": round(100.0 * float((wl & hotspot_mask).sum()) / max(int(wl.sum()), 1), 1),
            "mean_ndvi": round(float(np.mean(w_ndvi)), 3) if w_ndvi.size else None,
            "mean_ndbi": round(float(np.mean(w_ndbi)), 3) if w_ndbi.size else None,
        }
        ward_records.append(rec)
        ward_by_idx[idx] = rec

    ward_records.sort(key=lambda r: r["mean_lst_c"], reverse=True)
    enriched_gdf = gpd.GeoDataFrame(
        [{**ward_by_idx.get(idx, {}), "geometry": row.geometry} for idx, row in wards_4326.iterrows()],
        crs="EPSG:4326",
    )
    enriched_gdf.to_file(target_dir / "wards_stats.geojson", driver="GeoJSON")

    # 7. Export web overlays (EPSG:3857) + Float32 inspect_grid.bin
    lst_3857, bounds_leaflet, _ = _warp_to_3857(lst_tif, band=1)
    valid_3857 = lst_3857[np.isfinite(lst_3857)]
    vmin = round(float(np.percentile(valid_3857, 2)), 1)
    vmax = round(float(np.percentile(valid_3857, 98)), 1)

    _render_rgba_png(lst_3857, "inferno", vmin, vmax, target_dir / "lst_overlay.png")
    _render_hotspot_png(lst_3857, hotspot_thresh, coolspot_thresh, target_dir / "hotspots_overlay.png")

    ndvi_3857, _, _ = _warp_to_3857(target_dir / "indices.tif", band=1)
    _render_rgba_png(ndvi_3857, "YlGn", -0.1, 0.75, target_dir / "ndvi_overlay.png")

    ndbi_3857, _, _ = _warp_to_3857(target_dir / "indices.tif", band=2)
    _render_rgba_png(ndbi_3857, "RdYlBu_r", -0.35, 0.35, target_dir / "ndbi_overlay.png")

    grid_max = 520
    g_lst, g_bounds, g_meta = _warp_to_3857(lst_tif, band=1, max_dim=grid_max)
    g_dn, _, _ = _warp_to_3857(target_dir / "raw_dn.tif", band=1, max_dim=grid_max)
    g_ndvi, _, _ = _warp_to_3857(target_dir / "indices.tif", band=1, max_dim=grid_max)
    g_ndbi, _, _ = _warp_to_3857(target_dir / "indices.tif", band=2, max_dim=grid_max)
    g_unc, _, _ = _warp_to_3857(target_dir / "st_uncertainty_c.tif", band=1, max_dim=grid_max)

    inspect_stack = np.stack([g_lst, g_dn, g_ndvi, g_ndbi, g_unc], axis=0).astype("<f4")
    (target_dir / "inspect_grid.bin").write_bytes(inspect_stack.tobytes())

    scene_id = item.id
    overlay_manifest = {
        "scene_id": scene_id,
        "bounds_leaflet": bounds_leaflet,
        "layers": {
            "lst": {
                "url": f"/api/scenes/{scene_id}/overlays/lst_overlay.png",
                "label": "Land Surface Temperature (°C)",
                "colormap": "inferno",
                "vmin": vmin,
                "vmax": vmax,
                "unit": "°C",
            },
            "ndvi": {
                "url": f"/api/scenes/{scene_id}/overlays/ndvi_overlay.png",
                "label": "Vegetation Index (Landsat NDVI)",
                "colormap": "YlGn",
                "vmin": -0.1,
                "vmax": 0.75,
                "unit": "index",
            },
            "ndbi": {
                "url": f"/api/scenes/{scene_id}/overlays/ndbi_overlay.png",
                "label": "Built-Up Index (Landsat NDBI)",
                "colormap": "RdYlBu_r",
                "vmin": -0.35,
                "vmax": 0.35,
                "unit": "index",
            },
            "hotspots": {
                "url": f"/api/scenes/{scene_id}/overlays/hotspots_overlay.png",
                "label": "Thermal Hotspots (+1σ) & Coolspots (-1σ)",
                "hotspot_threshold_c": round(hotspot_thresh, 2),
                "coolspot_threshold_c": round(coolspot_thresh, 2),
            },
        },
        "inspect_grid": {
            "url": f"/api/scenes/{scene_id}/overlays/inspect_grid.bin",
            "dtype": "float32",
            "width": g_meta["width"],
            "height": g_meta["height"],
            "bounds_3857": g_meta["bounds_3857"],
            "bounds_leaflet": g_bounds,
            "bands": ["lst_c", "raw_dn", "ndvi", "ndbi", "st_uncertainty_c"],
        },
    }
    (target_dir / "overlay_manifest.json").write_text(json.dumps(overlay_manifest, indent=2), encoding="utf-8")

    # 8. Save stats.json and metadata.json
    stats_payload = {
        "scene_id": scene_id,
        "coverage": {
            "pune_area_km2": round(pune_px * px_area_km2, 2),
            "pune_total_pixels": pune_px,
            "valid_pixels": valid_px,
            "valid_pixel_pct": round(valid_pct, 2),
            "land_pixels": int(land_valid.sum()),
            "water_pixels": int((valid_mask & water_mask).sum()),
            "cloud_masked_pct": round(cloud_masked_pct, 2),
            "crs": grid_crs,
            "resolution_m": 30.0,
        },
        "lst_all_pune_c": lst_all_stats,
        "lst_land_only_c": lst_land_stats,
        "thermal_zones": {
            "hotspot_threshold_c": round(hotspot_thresh, 2),
            "coolspot_threshold_c": round(coolspot_thresh, 2),
            "hotspot_area_km2": round(float(hotspot_mask.sum()) * px_area_km2, 2),
            "hotspot_pct_of_land": round(100.0 * float(hotspot_mask.sum()) / max(int(land_valid.sum()), 1), 2),
            "coolspot_area_km2": round(float(coolspot_mask.sum()) * px_area_km2, 2),
            "coolspot_pct_of_land": round(100.0 * float(coolspot_mask.sum()) / max(int(land_valid.sum()), 1), 2),
        },
        "land_cover_contrast": {
            "dense_veg_ndvi_gte_0_4_pct": round(100.0 * float(dense_veg.sum()) / max(int(ndvi_land_ok.sum()), 1), 2),
            "mean_lst_dense_veg_c": round(float(np.mean(lst_out[dense_veg])), 2) if np.any(dense_veg) else None,
            "sparse_builtup_ndvi_lt_0_2_pct": round(100.0 * float(sparse_built.sum()) / max(int(ndvi_land_ok.sum()), 1), 2),
            "mean_lst_sparse_builtup_c": round(float(np.mean(lst_out[sparse_built])), 2) if np.any(sparse_built) else None,
            "builtup_ndbi_gt_0_pct": round(100.0 * float(built_pos.sum()) / max(int(ndbi_land_ok.sum()), 1), 2),
            "mean_lst_builtup_c": round(float(np.mean(lst_out[built_pos])), 2) if np.any(built_pos) else None,
            "mean_lst_non_builtup_c": round(float(np.mean(lst_out[non_built])), 2) if np.any(non_built) else None,
        },
        "indicators": {
            "ndvi": _summary_stats(ndvi_vals),
            "ndbi": _summary_stats(ndbi_vals),
        },
        "correlations": {
            "lst_vs_ndvi": _corr_pair(ndvi[ndvi_land_ok], lst_out[ndvi_land_ok]),
            "lst_vs_ndbi": _corr_pair(ndbi[ndbi_land_ok], lst_out[ndbi_land_ok]),
        },
        "lst_histogram": lst_histogram,
        "wards_summary": {
            "total_wards": len(ward_records),
            "hottest_5": ward_records[:5],
            "coolest_5": list(reversed(ward_records[-5:])),
            "all_wards": ward_records,
        },
    }
    (target_dir / "stats.json").write_text(json.dumps(stats_payload, indent=2), encoding="utf-8")

    acq_utc = item.datetime.astimezone(timezone.utc)
    acq_ist = acq_utc.astimezone(IST_OFFSET)
    next_pass_utc = acq_utc + timedelta(days=8)
    next_pass_ist = next_pass_utc.astimezone(IST_OFFSET)
    stac_item_url = f"{STAC_URL}/collections/{STAC_COLLECTION}/items/{scene_id}"

    metadata = {
        "scene_id": scene_id,
        "platform": item.properties.get("platform"),
        "collection": STAC_COLLECTION,
        "wrs_path": item.properties.get("landsat:wrs_path"),
        "wrs_row": item.properties.get("landsat:wrs_row"),
        "acquisition_datetime_utc": acq_utc.isoformat(),
        "acquisition_datetime_ist": acq_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
        "next_expected_pass_utc": next_pass_utc.isoformat(),
        "next_expected_pass_ist": next_pass_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
        "source_url": stac_item_url,
        "band": "lwir11 (ST_B10)",
        "formula": LST_FORMULA,
        "accuracy_note": "±2 °C typical USGS Collection 2 Level-2 single-channel LST uncertainty",
        "st_uncertainty_mean_c": st_qa_mean_c,
        "cloud_cover_scene_pct": item.properties.get("eo:cloud_cover"),
        "cloud_masked_pct": round(cloud_masked_pct, 2),
        "valid_pixel_pct": round(valid_pct, 2),
        "processing_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "sha256": _sha256_file(lst_tif),
        "raster_file": "lst_celsius.tif",
        "crs": grid_crs,
        "bounds_leaflet": bounds_leaflet,
    }
    (target_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return metadata
