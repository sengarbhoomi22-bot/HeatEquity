"""Independent verification script for HeatEquity Landsat LST accuracy.

This script imports NO code from `pipeline/` or `backend/`.
It independently re-queries Planetary Computer STAC for the scene ID in
`metadata.json`, re-downloads raw USGS `lwir11` and `qa_pixel` COGs,
recomputes LST (°C) from raw DN using:
    Kelvin = DN * 0.00341802 + 149.0
    Celsius = Kelvin - 273.15
and compares 10 fixed Pune locations plus overall PMC mean, min, and max
against the app's output raster (and live `/api/inspect` if `--api-url` is given).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import planetary_computer
import pystac_client
import rasterio
import requests
from pyproj import Transformer
from pystac_client.stac_api_io import StacApiIO
from rasterio.features import geometry_mask
from rasterio.windows import Window, from_bounds
from urllib3 import Retry

STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
STAC_COLLECTION = "landsat-c2-l2"
ST_SCALE = 0.00341802
ST_OFFSET_K = 149.0
K_TO_C = 273.15
TOLERANCE_C = 0.1

FIXED_PUNE_POINTS = [
    {"name": "Kothrud", "lat": 18.5074, "lon": 73.8077},
    {"name": "Shivajinagar", "lat": 18.5308, "lon": 73.8475},
    {"name": "Hadapsar", "lat": 18.5089, "lon": 73.9259},
    {"name": "Viman Nagar", "lat": 18.5679, "lon": 73.9143},
    {"name": "Saras Baug Park", "lat": 18.5011, "lon": 73.8528},
    {"name": "Mula-Mutha River Bank", "lat": 18.5446, "lon": 73.8834},
    {"name": "Lohegaon", "lat": 18.5822, "lon": 73.9197},
    {"name": "Aundh / SPPU", "lat": 18.5529, "lon": 73.8256},
    {"name": "Katraj", "lat": 18.4529, "lon": 73.8553},
    {"name": "Kharadi", "lat": 18.5515, "lon": 73.9472},
]


def _download_temp_tif(url: str) -> Path:
    fd, tmp_name = tempfile.mkstemp(suffix=".tif")
    os.close(fd)
    tmp_path = Path(tmp_name)
    for attempt in range(3):
        try:
            with requests.get(url, stream=True, timeout=180) as r:
                r.raise_for_status()
                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
            return tmp_path
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2.0 * (attempt + 1))
    return tmp_path


def verify_scene(
    scene_dir: Path,
    boundary_path: Path,
    api_url: str | None = None,
    write_root_report: bool = False,
) -> dict[str, Any]:
    meta = json.loads((scene_dir / "metadata.json").read_text(encoding="utf-8"))
    app_stats = json.loads((scene_dir / "stats.json").read_text(encoding="utf-8"))
    scene_id = meta["scene_id"]

    # Independently query STAC and sign assets (with HTTP retry for transient network blips)
    stac_io = StacApiIO(
        max_retries=Retry(total=4, backoff_factor=1.5, status_forcelist=[429, 500, 502, 503, 504])
    )
    for attempt in range(3):
        try:
            catalog = pystac_client.Client.open(
                STAC_URL, modifier=planetary_computer.sign_inplace, stac_io=stac_io
            )
            item = planetary_computer.sign(catalog.get_collection(STAC_COLLECTION).get_item(scene_id))
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2.0 * (attempt + 1))

    lwir_tmp = _download_temp_tif(item.assets["lwir11"].href)
    qa_tmp = _download_temp_tif(item.assets["qa_pixel"].href)

    try:
        boundary_4326 = gpd.read_file(boundary_path)
        minx, miny, maxx, maxy = boundary_4326.total_bounds

        with rasterio.open(lwir_tmp) as src_lwir, rasterio.open(qa_tmp) as src_qa, rasterio.open(
            scene_dir / "lst_celsius.tif"
        ) as app_lst_src, rasterio.open(scene_dir / "raw_dn.tif") as app_dn_src:

            src_crs = src_lwir.crs.to_string()
            transformer = Transformer.from_crs("EPSG:4326", src_crs, always_xy=True)
            app_transformer = Transformer.from_crs("EPSG:4326", app_lst_src.crs.to_string(), always_xy=True)

            # 1. Compare 10 fixed Pune coordinates
            point_results: list[dict[str, Any]] = []
            max_point_diff = 0.0
            all_points_ok = True

            for pt in FIXED_PUNE_POINTS:
                x_src, y_src = transformer.transform(pt["lon"], pt["lat"])
                r_src, c_src = src_lwir.index(x_src, y_src)
                raw_dn = int(src_lwir.read(1, window=Window(c_src, r_src, 1, 1))[0, 0])
                qa_val = int(src_qa.read(1, window=Window(c_src, r_src, 1, 1))[0, 0])
                bad_qa = (qa_val & ((1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5))) != 0

                recomputed_c = None
                if raw_dn > 0 and not bad_qa:
                    recomputed_c = (raw_dn * ST_SCALE + ST_OFFSET_K) - K_TO_C

                # Read app value from app raster (and optionally live API)
                x_app, y_app = app_transformer.transform(pt["lon"], pt["lat"])
                r_app, c_app = app_lst_src.index(x_app, y_app)
                app_raster_c = float(app_lst_src.read(1, window=Window(c_app, r_app, 1, 1))[0, 0])
                app_raster_dn = int(app_dn_src.read(1, window=Window(c_app, r_app, 1, 1))[0, 0])
                if app_raster_c == app_lst_src.nodata:
                    app_raster_c = None

                api_lst_c = None
                api_raw_dn = None
                if api_url:
                    local_kw = (
                        {"proxies": {"http": None, "https": None}}
                        if ("127.0.0.1" in api_url or "localhost" in api_url)
                        else {}
                    )
                    resp = requests.get(
                        f"{api_url.rstrip('/')}/api/inspect",
                        params={"scene_id": scene_id, "lat": pt["lat"], "lon": pt["lon"]},
                        timeout=15,
                        **local_kw,
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    api_lst_c = payload.get("lst_c")
                    api_raw_dn = payload.get("raw_dn")

                app_val = api_lst_c if api_url else app_raster_c
                app_dn = api_raw_dn if api_url else app_raster_dn

                if recomputed_c is None and app_val is None:
                    diff_c = 0.0
                    passed = True
                elif recomputed_c is None or app_val is None:
                    diff_c = 999.0
                    passed = False
                else:
                    diff_c = abs(float(app_val) - float(recomputed_c))
                    passed = diff_c < TOLERANCE_C

                max_point_diff = max(max_point_diff, diff_c)
                if not passed:
                    all_points_ok = False

                point_results.append(
                    {
                        "name": pt["name"],
                        "lat": pt["lat"],
                        "lon": pt["lon"],
                        "raw_dn": raw_dn,
                        "app_dn": app_dn,
                        "recomputed_c": round(float(recomputed_c), 4) if recomputed_c is not None else None,
                        "app_value_c": round(float(app_val), 4) if app_val is not None else None,
                        "difference_c": round(float(diff_c), 5),
                        "passed": passed,
                    }
                )

            # 2. Independently recompute overall PMC mean, min, max from raw lwir11 + qa_pixel
            bx0, by0, bx1, by1 = rasterio.warp.transform_bounds("EPSG:4326", src_crs, minx, miny, maxx, maxy)
            win = from_bounds(bx0, by0, bx1, by1, transform=src_lwir.transform)
            win = Window(
                max(0, int(np.floor(win.col_off))),
                max(0, int(np.floor(win.row_off))),
                min(src_lwir.width, int(np.ceil(win.col_off + win.width))) - max(0, int(np.floor(win.col_off))),
                min(src_lwir.height, int(np.ceil(win.row_off + win.height))) - max(0, int(np.floor(win.row_off))),
            )
            raw_lwir_arr = src_lwir.read(1, window=win)
            raw_qa_arr = src_qa.read(1, window=win)
            win_transform = src_lwir.window_transform(win)

            boundary_utm = boundary_4326.to_crs(src_crs)
            pune_mask = ~geometry_mask(
                boundary_utm.geometry,
                out_shape=raw_lwir_arr.shape,
                transform=win_transform,
                invert=False,
            )
            bad_qa_mask = (raw_qa_arr & ((1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5))) != 0
            valid = pune_mask & (~bad_qa_mask) & (raw_lwir_arr > 0)

            raw_celsius = (raw_lwir_arr[valid].astype(np.float64) * ST_SCALE + ST_OFFSET_K) - K_TO_C
            raw_mean = float(np.mean(raw_celsius))
            raw_min = float(np.min(raw_celsius))
            raw_max = float(np.max(raw_celsius))

            app_all = app_stats["lst_all_pune_c"]
            summary_comparison = {
                "mean": {
                    "recomputed_c": round(raw_mean, 4),
                    "app_value_c": round(float(app_all["mean"]), 4),
                    "difference_c": round(abs(float(app_all["mean"]) - raw_mean), 5),
                },
                "min": {
                    "recomputed_c": round(raw_min, 4),
                    "app_value_c": round(float(app_all["min"]), 4),
                    "difference_c": round(abs(float(app_all["min"]) - raw_min), 5),
                },
                "max": {
                    "recomputed_c": round(raw_max, 4),
                    "app_value_c": round(float(app_all["max"]), 4),
                    "difference_c": round(abs(float(app_all["max"]) - raw_max), 5),
                },
            }
            for k in ("mean", "min", "max"):
                ok = summary_comparison[k]["difference_c"] < TOLERANCE_C
                summary_comparison[k]["passed"] = ok
                if not ok:
                    all_points_ok = False

            max_summary_diff = max(summary_comparison[k]["difference_c"] for k in ("mean", "min", "max"))
            verdict = "MATCHES SOURCE" if all_points_ok else "MISMATCH"

            report = {
                "scene_id": scene_id,
                "verdict": verdict,
                "tolerance_c": TOLERANCE_C,
                "verified_at_utc": datetime.now(timezone.utc).isoformat(),
                "source_stac_item": f"{STAC_URL}/collections/{STAC_COLLECTION}/items/{scene_id}",
                "api_verified": bool(api_url),
                "max_point_difference_c": round(max_point_diff, 5),
                "max_summary_difference_c": round(max_summary_diff, 5),
                "summary_comparison": summary_comparison,
                "points": point_results,
            }

            (scene_dir / "verification_report.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            if write_root_report:
                Path("verification_report.json").write_text(
                    json.dumps(report, indent=2), encoding="utf-8"
                )
            return report
    finally:
        for p in (lwir_tmp, qa_tmp):
            if p.exists():
                p.unlink(missing_ok=True)


def _resolve_default_scene_dir() -> Path:
    latest_path = Path("data/scenes/latest.json")
    if not latest_path.exists():
        raise FileNotFoundError("data/scenes/latest.json not found. Pass --scene-dir explicitly.")
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    return Path("data/scenes") / latest["scene_id"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Independently verify HeatEquity Landsat LST against USGS STAC source.")
    parser.add_argument("--scene-dir", type=Path, default=None, help="Path to processed scene directory.")
    parser.add_argument("--boundary", type=Path, default=Path("data/boundaries/pune_boundary.geojson"))
    parser.add_argument("--api-url", type=str, default=None, help="Optional live FastAPI base URL to also verify HTTP /api/inspect.")
    parser.add_argument("--write-root-report", action="store_true", help="Also write verification_report.json in repo root.")
    args = parser.parse_args()

    scene_dir = args.scene_dir or _resolve_default_scene_dir()
    report = verify_scene(
        scene_dir=scene_dir,
        boundary_path=args.boundary,
        api_url=args.api_url,
        write_root_report=args.write_root_report,
    )

    print(f"Scene: {report['scene_id']}")
    print(f"{'Location':<24} {'Raw DN':>8} {'Recomp °C':>10} {'App °C':>10} {'Diff °C':>9} {'Status':>8}")
    print("-" * 74)
    for pt in report["points"]:
        rc = f"{pt['recomputed_c']:.3f}" if pt["recomputed_c"] is not None else "MASKED"
        ac = f"{pt['app_value_c']:.3f}" if pt["app_value_c"] is not None else "MASKED"
        st = "OK" if pt["passed"] else "FAIL"
        print(f"{pt['name']:<24} {pt['raw_dn']:>8} {rc:>10} {ac:>10} {pt['difference_c']:>9.5f} {st:>8}")

    print("\nOverall PMC Summary:")
    for k in ("mean", "min", "max"):
        s = report["summary_comparison"][k]
        print(
            f"  {k.upper():<5}: Recomputed={s['recomputed_c']:.4f}°C | App={s['app_value_c']:.4f}°C | "
            f"Diff={s['difference_c']:.5f}°C | {'OK' if s['passed'] else 'FAIL'}"
        )

    print(f"\nVERDICT: {report['verdict']}")
    if report["verdict"] != "MATCHES SOURCE":
        sys.exit(1)


if __name__ == "__main__":
    main()
