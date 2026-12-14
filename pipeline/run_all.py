"""End-to-end reproducible runner for HeatEquity satellite heat mapping."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from pipeline.acquire import SEASON_PRESETS, acquire_scene_pair
from pipeline.config import FRONTEND_DATA_DIR, OUTPUTS_DIR, PUNE_BOUNDARY_PATH
from pipeline.indicators import compute_indicators
from pipeline.ml_model import train_and_evaluate_ml
from pipeline.preprocess import preprocess_season
from pipeline.raster_export import export_web_rasters


def run_pipeline(seasons: list[str], force_acquire: bool = False) -> None:
    index_entries = []
    for season_key in seasons:
        print(f"\n=== Running HeatEquity pipeline for {season_key} ===")
        acquire_scene_pair(season_key=season_key, force=force_acquire)
        preprocess_season(season_key=season_key)
        stats = compute_indicators(season_key=season_key)
        ml_metrics = train_and_evaluate_ml(season_key=season_key)
        overlay = export_web_rasters(season_key=season_key)

        fe_season_dir = FRONTEND_DATA_DIR / season_key
        (fe_season_dir / "ml_metrics.json").write_text(
            json.dumps(ml_metrics, indent=2), encoding="utf-8"
        )
        index_entries.append(
            {
                "season_key": season_key,
                "season_label": stats["season_label"],
                "landsat_scene_id": stats["acquisition"]["landsat_scene_id"],
                "landsat_datetime_utc": stats["acquisition"]["landsat_datetime_utc"],
                "sentinel2_scene_id": stats["acquisition"]["sentinel2_scene_id"],
                "sentinel2_datetime_utc": stats["acquisition"]["sentinel2_datetime_utc"],
                "mean_lst_c": stats["lst_all_pune_c"]["mean"],
                "bounds_leaflet": overlay["bounds_leaflet"],
            }
        )

    # Copy dissolved city boundary for clean Leaflet rendering
    FRONTEND_DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PUNE_BOUNDARY_PATH, FRONTEND_DATA_DIR / "pune_boundary.geojson")

    (FRONTEND_DATA_DIR / "seasons_index.json").write_text(
        json.dumps(
            {
                "default_season": seasons[0],
                "seasons": index_entries,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\nPipeline complete! Seasons exported:", [e["season_key"] for e in index_entries])


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full HeatEquity geospatial pipeline.")
    parser.add_argument(
        "--seasons",
        nargs="+",
        choices=list(SEASON_PRESETS.keys()),
        default=["summer_2026"],
        help="Seasons to process (first listed becomes frontend default).",
    )
    parser.add_argument("--force-acquire", action="store_true")
    args = parser.parse_args()
    run_pipeline(seasons=args.seasons, force_acquire=args.force_acquire)


if __name__ == "__main__":
    main()
