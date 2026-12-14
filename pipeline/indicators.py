"""Heat-related indicators, ward-level zonal stats, and diagnostic visualizations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import matplotlib
import numpy as np
import rasterio
from rasterio.features import rasterize
from scipy import stats

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from pipeline.acquire import PUNE_WARDS_PATH
from pipeline.config import (
    FIGURES_DIR,
    FRONTEND_DATA_DIR,
    OUTPUTS_DIR,
    PROCESSED_DIR,
    TARGET_CRS,
)
from pipeline.preprocess import NODATA_F32


def _summary_stats(arr: np.ndarray) -> dict[str, float]:
    return {
        "count": int(arr.size),
        "mean": round(float(np.mean(arr)), 3),
        "median": round(float(np.median(arr)), 3),
        "std": round(float(np.std(arr)), 3),
        "min": round(float(np.min(arr)), 3),
        "max": round(float(np.max(arr)), 3),
        "p05": round(float(np.percentile(arr, 5)), 3),
        "p10": round(float(np.percentile(arr, 10)), 3),
        "p25": round(float(np.percentile(arr, 25)), 3),
        "p75": round(float(np.percentile(arr, 75)), 3),
        "p90": round(float(np.percentile(arr, 90)), 3),
        "p95": round(float(np.percentile(arr, 95)), 3),
    }


def _corr_pair(x: np.ndarray, y: np.ndarray) -> dict[str, float]:
    mask = np.isfinite(x) & np.isfinite(y)
    xv = x[mask]
    yv = y[mask]
    if xv.size < 10:
        return {"n": int(xv.size), "pearson_r": 0.0, "spearman_rho": 0.0}
    pr, pp = stats.pearsonr(xv, yv)
    sr, sp = stats.spearmanr(xv, yv)
    return {
        "n": int(xv.size),
        "pearson_r": round(float(pr), 4),
        "pearson_p": float(pp),
        "spearman_rho": round(float(sr), 4),
        "spearman_p": float(sp),
    }


def _binned_profile(x: np.ndarray, y: np.ndarray, n_bins: int = 10) -> list[dict[str, float]]:
    mask = np.isfinite(x) & np.isfinite(y)
    xv = x[mask]
    yv = y[mask]
    edges = np.quantile(xv, np.linspace(0, 1, n_bins + 1))
    rows = []
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        if i == n_bins - 1:
            sel = (xv >= lo) & (xv <= hi)
        else:
            sel = (xv >= lo) & (xv < hi)
        if not np.any(sel):
            continue
        rows.append(
            {
                "bin_index": i + 1,
                "x_min": round(float(lo), 4),
                "x_max": round(float(hi), 4),
                "x_mean": round(float(np.mean(xv[sel])), 4),
                "lst_mean_c": round(float(np.mean(yv[sel])), 2),
                "lst_std_c": round(float(np.std(yv[sel])), 2),
                "lst_p10_c": round(float(np.percentile(yv[sel], 10)), 2),
                "lst_p90_c": round(float(np.percentile(yv[sel], 90)), 2),
                "count": int(np.sum(sel)),
            }
        )
    return rows


def _generate_figures(
    season_key: str,
    lst_land: np.ndarray,
    ndvi_land: np.ndarray,
    ndbi_land: np.ndarray,
    hotspot_thresh: float,
    coolspot_thresh: float,
    wards_records: list[dict[str, Any]],
    corr_ndvi: dict[str, float],
    corr_ndbi: dict[str, float],
) -> list[str]:
    fig_dir = FIGURES_DIR / season_key
    fig_dir.mkdir(parents=True, exist_ok=True)
    generated = []

    plt.rcParams.update({"font.size": 10, "axes.edgecolor": "#cbd5e1", "axes.linewidth": 0.8})

    # 1. LST Distribution Histogram
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=160)
    ax.hist(lst_land, bins=60, color="#ea580c", alpha=0.82, edgecolor="white", linewidth=0.3)
    mean_v = float(np.mean(lst_land))
    ax.axvline(mean_v, color="#0f172a", linestyle="-", linewidth=1.6, label=f"Mean: {mean_v:.2f} °C")
    ax.axvline(hotspot_thresh, color="#b91c1c", linestyle="--", linewidth=1.4, label=f"Hotspot (+1σ): {hotspot_thresh:.2f} °C")
    ax.axvline(coolspot_thresh, color="#0284c7", linestyle="--", linewidth=1.4, label=f"Coolspot (-1σ): {coolspot_thresh:.2f} °C")
    ax.set_title(f"Pune Land Surface Temperature Distribution (Land Pixels, {season_key})")
    ax.set_xlabel("Land Surface Temperature (°C)")
    ax.set_ylabel("30m Pixel Count")
    ax.legend(frameon=True, facecolor="white", framealpha=0.9)
    ax.grid(axis="y", linestyle=":", alpha=0.5)
    p1 = fig_dir / "lst_distribution.png"
    fig.tight_layout()
    fig.savefig(p1)
    plt.close(fig)
    generated.append(str(p1))

    # 2. Hexbin: LST vs NDVI and NDBI
    fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.8), dpi=160, sharey=True)
    ok_ndvi = np.isfinite(ndvi_land) & np.isfinite(lst_land)
    hb1 = axes[0].hexbin(ndvi_land[ok_ndvi], lst_land[ok_ndvi], gridsize=55, cmap="inferno", mincnt=5)
    axes[0].set_title(f"LST vs. Sentinel-2 NDVI (r = {corr_ndvi['pearson_r']:.3f})")
    axes[0].set_xlabel("Sentinel-2 NDVI")
    axes[0].set_ylabel("Land Surface Temperature (°C)")
    axes[0].grid(linestyle=":", alpha=0.4)
    fig.colorbar(hb1, ax=axes[0], label="Pixel density")

    ok_ndbi = np.isfinite(ndbi_land) & np.isfinite(lst_land)
    hb2 = axes[1].hexbin(ndbi_land[ok_ndbi], lst_land[ok_ndbi], gridsize=55, cmap="inferno", mincnt=5)
    axes[1].set_title(f"LST vs. Sentinel-2 NDBI (r = {corr_ndbi['pearson_r']:.3f})")
    axes[1].set_xlabel("Sentinel-2 NDBI")
    axes[1].grid(linestyle=":", alpha=0.4)
    fig.colorbar(hb2, ax=axes[1], label="Pixel density")

    p2 = fig_dir / "lst_vs_ndvi_ndbi.png"
    fig.tight_layout()
    fig.savefig(p2)
    plt.close(fig)
    generated.append(str(p2))

    # 3. Top 10 Hottest & Coolest PMC Wards
    if wards_records:
        sorted_w = sorted(wards_records, key=lambda w: w["mean_lst_c"])
        coolest = sorted_w[:8]
        hottest = sorted_w[-8:]
        combined = coolest + hottest
        labels = [f"{w['name'][:26]} (#{w['wardnum']})" for w in combined]
        vals = [w["mean_lst_c"] for w in combined]
        colors = ["#0284c7"] * len(coolest) + ["#dc2626"] * len(hottest)

        fig, ax = plt.subplots(figsize=(9.5, 6.0), dpi=160)
        y_pos = np.arange(len(combined))
        ax.barh(y_pos, vals, color=colors, alpha=0.88)
        ax.axvline(mean_v, color="#0f172a", linestyle="--", linewidth=1.2, label=f"City Land Mean ({mean_v:.2f} °C)")
        ax.set_yticks(y_pos)
        ax.set_yticklabels(labels, fontsize=8.5)
        ax.set_xlabel("Ward Mean Land Surface Temperature (°C)")
        ax.set_title(f"Pune Municipal Corporation Wards: Coolest vs. Hottest ({season_key})")
        ax.legend(loc="lower right")
        ax.grid(axis="x", linestyle=":", alpha=0.5)
        p3 = fig_dir / "ward_heat_extremes.png"
        fig.tight_layout()
        fig.savefig(p3)
        plt.close(fig)
        generated.append(str(p3))

    return generated


def compute_indicators(season_key: str = "summer_2026") -> dict[str, Any]:
    """Compute urban heat indicators, correlations, ward stats, and charts."""
    proc_dir = PROCESSED_DIR / season_key
    pre_summary = json.loads((proc_dir / "preprocess_summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((proc_dir.parent.parent / "raw" / season_key / "manifest.json").read_text(encoding="utf-8"))

    with rasterio.open(proc_dir / "lst_celsius.tif") as src:
        lst = src.read(1)
        transform = src.transform
        height, width = src.height, src.width

    with rasterio.open(proc_dir / "landsat_indices.tif") as src:
        ls_ndvi = src.read(1)
        ls_ndbi = src.read(2)
        ls_ndwi = src.read(3)

    with rasterio.open(proc_dir / "sentinel2_indices.tif") as src:
        s2_ndvi = src.read(1)
        s2_ndbi = src.read(2)
        s2_ndwi = src.read(3)

    with rasterio.open(proc_dir / "masks.tif") as src:
        pune_mask = src.read(1) == 1
        ls_valid = src.read(2) == 1
        s2_valid = src.read(3) == 1
        water_mask = src.read(4) == 1

    # Valid masks
    all_valid = pune_mask & ls_valid & (lst != NODATA_F32)
    land_valid = all_valid & (~water_mask)
    joint_land_valid = land_valid & s2_valid & (s2_ndvi != NODATA_F32) & (s2_ndbi != NODATA_F32)

    lst_all_vals = lst[all_valid]
    lst_land_vals = lst[land_valid]

    lst_all_stats = _summary_stats(lst_all_vals)
    lst_land_stats = _summary_stats(lst_land_vals)

    hotspot_thresh = float(lst_land_stats["mean"] + lst_land_stats["std"])
    coolspot_thresh = float(lst_land_stats["mean"] - lst_land_stats["std"])

    hotspot_mask = land_valid & (lst >= hotspot_thresh)
    extreme_hotspot_mask = land_valid & (lst >= lst_land_stats["p90"])
    coolspot_mask = land_valid & (lst <= coolspot_thresh)

    px_area_km2 = 900.0 / 1e6
    thermal_zones = {
        "hotspot_threshold_c": round(hotspot_thresh, 2),
        "coolspot_threshold_c": round(coolspot_thresh, 2),
        "hotspot_area_km2": round(float(hotspot_mask.sum()) * px_area_km2, 2),
        "hotspot_pct_of_land": round(100.0 * float(hotspot_mask.sum()) / max(int(land_valid.sum()), 1), 2),
        "extreme_hotspot_p90_c": round(float(lst_land_stats["p90"]), 2),
        "extreme_hotspot_area_km2": round(float(extreme_hotspot_mask.sum()) * px_area_km2, 2),
        "coolspot_area_km2": round(float(coolspot_mask.sum()) * px_area_km2, 2),
        "coolspot_pct_of_land": round(100.0 * float(coolspot_mask.sum()) / max(int(land_valid.sum()), 1), 2),
    }

    # Spectral index summaries
    s2_ndvi_land = s2_ndvi[joint_land_valid]
    s2_ndbi_land = s2_ndbi[joint_land_valid]
    s2_ndwi_land = s2_ndwi[joint_land_valid]
    ls_ndvi_land = ls_ndvi[land_valid & (ls_ndvi != NODATA_F32)]
    ls_ndbi_land = ls_ndbi[land_valid & (ls_ndbi != NODATA_F32)]

    ndvi_classes = {
        "dense_veg_gte_0_4_pct": round(100.0 * float(np.mean(s2_ndvi_land >= 0.4)), 2),
        "moderate_veg_0_2_to_0_4_pct": round(100.0 * float(np.mean((s2_ndvi_land >= 0.2) & (s2_ndvi_land < 0.4))), 2),
        "sparse_or_builtup_lt_0_2_pct": round(100.0 * float(np.mean(s2_ndvi_land < 0.2)), 2),
        "mean_lst_dense_veg_c": round(float(np.mean(lst[joint_land_valid][s2_ndvi_land >= 0.4])), 2)
        if np.any(s2_ndvi_land >= 0.4)
        else None,
        "mean_lst_sparse_builtup_c": round(float(np.mean(lst[joint_land_valid][s2_ndvi_land < 0.2])), 2)
        if np.any(s2_ndvi_land < 0.2)
        else None,
    }

    ndbi_classes = {
        "builtup_positive_ndbi_gt_0_pct": round(100.0 * float(np.mean(s2_ndbi_land > 0.0)), 2),
        "mean_lst_builtup_c": round(float(np.mean(lst[joint_land_valid][s2_ndbi_land > 0.0])), 2)
        if np.any(s2_ndbi_land > 0.0)
        else None,
        "mean_lst_non_builtup_c": round(float(np.mean(lst[joint_land_valid][s2_ndbi_land <= 0.0])), 2)
        if np.any(s2_ndbi_land <= 0.0)
        else None,
    }

    lst_joint = lst[joint_land_valid]
    corr_s2_ndvi = _corr_pair(s2_ndvi_land, lst_joint)
    corr_s2_ndbi = _corr_pair(s2_ndbi_land, lst_joint)
    corr_s2_ndwi = _corr_pair(s2_ndwi_land, lst_joint)
    corr_ls_ndvi = _corr_pair(ls_ndvi[land_valid & (ls_ndvi != NODATA_F32)], lst[land_valid & (ls_ndvi != NODATA_F32)])
    corr_ls_ndbi = _corr_pair(ls_ndbi[land_valid & (ls_ndbi != NODATA_F32)], lst[land_valid & (ls_ndbi != NODATA_F32)])

    # Histogram for frontend chart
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

    # Ward-level Heat Equity statistics (58 PMC Wards)
    wards_4326 = gpd.read_file(PUNE_WARDS_PATH)
    wards_utm = wards_4326.to_crs(TARGET_CRS)
    shapes = [(geom, idx + 1) for idx, geom in enumerate(wards_utm.geometry)]
    ward_id_raster = rasterize(
        shapes=shapes,
        out_shape=(height, width),
        transform=transform,
        fill=0,
        dtype="int32",
    )

    ward_records: list[dict[str, Any]] = []
    ward_stats_by_idx: dict[int, dict[str, Any]] = {}
    city_land_mean = lst_land_stats["mean"]

    for idx, row in wards_utm.iterrows():
        wid = idx + 1
        w_mask = ward_id_raster == wid
        w_valid = w_mask & all_valid
        w_land = w_mask & land_valid
        w_joint = w_mask & joint_land_valid

        if int(w_valid.sum()) == 0:
            continue

        w_lst_vals = lst[w_land] if int(w_land.sum()) > 10 else lst[w_valid]
        mean_lst = float(np.mean(w_lst_vals))
        rec = {
            "wardnum": int(row["wardnum"]),
            "name": str(row["Name2"]).strip(),
            "area_km2": round(float(w_mask.sum()) * px_area_km2, 2),
            "valid_pct": round(100.0 * float(w_valid.sum()) / max(int(w_mask.sum()), 1), 1),
            "mean_lst_c": round(mean_lst, 2),
            "median_lst_c": round(float(np.median(w_lst_vals)), 2),
            "min_lst_c": round(float(np.min(w_lst_vals)), 2),
            "max_lst_c": round(float(np.max(w_lst_vals)), 2),
            "p90_lst_c": round(float(np.percentile(w_lst_vals, 90)), 2),
            "anomaly_vs_city_c": round(mean_lst - city_land_mean, 2),
            "hotspot_pct": round(100.0 * float((w_land & hotspot_mask).sum()) / max(int(w_land.sum()), 1), 1),
            "mean_ndvi": round(float(np.mean(s2_ndvi[w_joint])), 3) if np.any(w_joint) else None,
            "mean_ndbi": round(float(np.mean(s2_ndbi[w_joint])), 3) if np.any(w_joint) else None,
        }
        ward_records.append(rec)
        ward_stats_by_idx[idx] = rec

    ward_records_sorted = sorted(ward_records, key=lambda x: x["mean_lst_c"], reverse=True)

    # Save enriched wards GeoJSON for frontend map
    enriched_rows = []
    for idx, row in wards_4326.iterrows():
        rec = ward_stats_by_idx.get(idx, {})
        enriched_rows.append({**rec, "geometry": row.geometry})
    enriched_gdf = gpd.GeoDataFrame(enriched_rows, crs="EPSG:4326")

    fe_season_dir = FRONTEND_DATA_DIR / season_key
    fe_season_dir.mkdir(parents=True, exist_ok=True)
    enriched_gdf.to_file(fe_season_dir / "wards_stats.geojson", driver="GeoJSON")

    figures = _generate_figures(
        season_key=season_key,
        lst_land=lst_land_vals,
        ndvi_land=s2_ndvi_land,
        ndbi_land=s2_ndbi_land,
        hotspot_thresh=hotspot_thresh,
        coolspot_thresh=coolspot_thresh,
        wards_records=ward_records_sorted,
        corr_ndvi=corr_s2_ndvi,
        corr_ndbi=corr_s2_ndbi,
    )

    stats_payload = {
        "season_key": season_key,
        "season_label": manifest["season_label"],
        "acquisition": {
            "landsat_scene_id": manifest["landsat"]["id"],
            "landsat_platform": manifest["landsat"]["platform"],
            "landsat_datetime_utc": manifest["landsat"]["datetime_utc"],
            "landsat_cloud_cover_scene_pct": manifest["landsat"]["cloud_cover_scene_pct"],
            "landsat_wrs": f"{manifest['landsat']['wrs_path']}/{manifest['landsat']['wrs_row']}",
            "sentinel2_scene_id": manifest["sentinel2"]["id"],
            "sentinel2_platform": manifest["sentinel2"]["platform"],
            "sentinel2_datetime_utc": manifest["sentinel2"]["datetime_utc"],
            "sentinel2_cloud_cover_scene_pct": manifest["sentinel2"]["cloud_cover_scene_pct"],
            "sentinel2_mgrs_tile": manifest["sentinel2"]["mgrs_tile"],
            "data_provider": manifest["data_provider"],
        },
        "coverage": {
            "pune_area_km2": pre_summary["pune_area_km2"],
            "pune_total_pixels": pre_summary["pune_total_pixels"],
            "valid_pixels": int(all_valid.sum()),
            "valid_pixel_pct": round(100.0 * float(all_valid.sum()) / max(pre_summary["pune_total_pixels"], 1), 2),
            "land_pixels": int(land_valid.sum()),
            "water_pixels": int((all_valid & water_mask).sum()),
            "cloud_masked_pct": pre_summary["landsat_cloud_masked_pct"],
            "crs": pre_summary["crs"],
            "resolution_m": pre_summary["resolution_m"],
            "bounds_epsg4326": pre_summary["bounds_epsg4326"],
        },
        "lst_all_pune_c": lst_all_stats,
        "lst_land_only_c": lst_land_stats,
        "thermal_zones": thermal_zones,
        "indicators": {
            "sentinel2_ndvi": _summary_stats(s2_ndvi_land),
            "sentinel2_ndbi": _summary_stats(s2_ndbi_land),
            "sentinel2_ndwi": _summary_stats(s2_ndwi_land),
            "landsat_ndvi": _summary_stats(ls_ndvi_land),
            "landsat_ndbi": _summary_stats(ls_ndbi_land),
            "ndvi_classes": ndvi_classes,
            "ndbi_classes": ndbi_classes,
        },
        "correlations": {
            "lst_vs_s2_ndvi": corr_s2_ndvi,
            "lst_vs_s2_ndbi": corr_s2_ndbi,
            "lst_vs_s2_ndwi": corr_s2_ndwi,
            "lst_vs_landsat_ndvi": corr_ls_ndvi,
            "lst_vs_landsat_ndbi": corr_ls_ndbi,
        },
        "profiles": {
            "lst_histogram": lst_histogram,
            "lst_by_ndvi_decile": _binned_profile(s2_ndvi_land, lst_joint, 10),
            "lst_by_ndbi_decile": _binned_profile(s2_ndbi_land, lst_joint, 10),
        },
        "wards_summary": {
            "total_wards": len(ward_records_sorted),
            "hottest_5": ward_records_sorted[:5],
            "coolest_5": list(reversed(ward_records_sorted[-5:])),
            "all_wards": ward_records_sorted,
        },
        "figures": figures,
        "scientific_limitations": [
            "Land Surface Temperature (LST) measures radiative skin temperature of roofs, roads, soil, and canopy—not ambient air temperature (2m Ta) or human-perceived heat index.",
            "Landsat 9 TIRS Band 10 has 100m native thermal resolution resampled to 30m in USGS Collection 2 Level-2 products.",
            "Observations represent a single daytime overpass (~10:57 AM IST) under clear-sky conditions and do not capture nocturnal heat retention or intra-day peaks.",
            "Sentinel-2 L2A (optical/SWIR) was acquired 1 day prior to Landsat 9; minor surface moisture/cloud differences are masked via QA_PIXEL and SCL flags.",
        ],
    }

    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    out_stats_path = OUTPUTS_DIR / f"heat_statistics_{season_key}.json"
    out_stats_path.write_text(json.dumps(stats_payload, indent=2), encoding="utf-8")
    (fe_season_dir / "heat_statistics.json").write_text(json.dumps(stats_payload, indent=2), encoding="utf-8")
    return stats_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Calculate Pune urban heat indicators.")
    parser.add_argument("--season", default="summer_2026")
    args = parser.parse_args()
    res = compute_indicators(args.season)
    print(f"Indicators computed for {args.season}:")
    print("  All Pune LST Mean/Min/Max (°C):", res["lst_all_pune_c"]["mean"], res["lst_all_pune_c"]["min"], res["lst_all_pune_c"]["max"])
    print("  Land-only LST Mean (°C):", res["lst_land_only_c"]["mean"])
    print("  r(LST, S2 NDVI):", res["correlations"]["lst_vs_s2_ndvi"]["pearson_r"])
    print("  r(LST, S2 NDBI):", res["correlations"]["lst_vs_s2_ndbi"]["pearson_r"])


if __name__ == "__main__":
    main()
