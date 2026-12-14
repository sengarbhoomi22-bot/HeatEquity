"""Optional Google Earth Engine (GEE) acquisition adapter for HeatEquity.

This module provides a clean Landsat 8/9 Collection 2 Level-2 acquisition
workflow using the Google Earth Engine Python API (`earthengine-api`).
Because GEE requires interactive user authentication (`earthengine authenticate`)
and a registered Google Cloud Project, the primary automated pipeline defaults
to the unauthenticated official USGS/Copernicus Planetary Computer STAC API.

To use this GEE adapter instead:
1. Run: `earthengine authenticate`
2. Set environment variable: `GEE_PROJECT=<your-gcp-project-id>`
3. Run: `python -m pipeline.gee_acquire`
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from pipeline.config import (
    KELVIN_TO_CELSIUS,
    LANDSAT_SR_OFFSET,
    LANDSAT_SR_SCALE,
    LANDSAT_ST_OFFSET_K,
    LANDSAT_ST_SCALE,
    PUNE_SEARCH_BBOX,
    RAW_DIR,
    TARGET_CRS,
    TARGET_RESOLUTION_M,
)


def mask_landsat_c2_l2(image):
    """Apply QA_PIXEL cloud, dilated cloud, cirrus, and cloud shadow masking in GEE."""
    import ee

    qa = image.select("QA_PIXEL")
    # Bits 0=Fill, 1=Dilated Cloud, 2=Cirrus, 3=Cloud, 4=Cloud Shadow
    mask = (
        qa.bitwiseAnd(1 << 0).eq(0)
        .And(qa.bitwiseAnd(1 << 1).eq(0))
        .And(qa.bitwiseAnd(1 << 2).eq(0))
        .And(qa.bitwiseAnd(1 << 3).eq(0))
        .And(qa.bitwiseAnd(1 << 4).eq(0))
    )
    optical = image.select("SR_B.*").multiply(LANDSAT_SR_SCALE).add(LANDSAT_SR_OFFSET)
    thermal_c = (
        image.select("ST_B10")
        .multiply(LANDSAT_ST_SCALE)
        .add(LANDSAT_ST_OFFSET_K)
        .subtract(KELVIN_TO_CELSIUS)
        .rename("LST_C")
    )
    return image.addBands(optical, overwrite=True).addBands(thermal_c).updateMask(mask)


def fetch_pune_lst_from_gee(
    start_date: str = "2025-03-01",
    end_date: str = "2025-05-31",
    max_cloud_cover: float = 10.0,
    project_id: Optional[str] = None,
    export_to_drive: bool = False,
) -> dict:
    """Query Landsat 8/9 C2 L2 in GEE and optionally start a Drive export task."""
    import ee

    proj = project_id or os.environ.get("GEE_PROJECT")
    if not proj:
        raise RuntimeError(
            "GEE_PROJECT environment variable is not set. Run `earthengine authenticate` "
            "and pass a valid Google Cloud Project ID."
        )

    ee.Initialize(project=proj)
    roi = ee.Geometry.Rectangle(PUNE_SEARCH_BBOX)

    l8 = ee.ImageCollection("LANDSAT/LC08/C02/T1_L2")
    l9 = ee.ImageCollection("LANDSAT/LC09/C02/T1_L2")

    col = (
        l8.merge(l9)
        .filterBounds(roi)
        .filterDate(start_date, end_date)
        .filter(ee.Filter.lt("CLOUD_COVER", max_cloud_cover))
        .sort("CLOUD_COVER")
    )

    count = col.size().getInfo()
    if count == 0:
        raise RuntimeError(f"No Landsat 8/9 scenes found in GEE for {start_date}..{end_date}.")

    best = ee.Image(col.first())
    scene_id = best.get("LANDSAT_SCENE_ID").getInfo()
    processed = mask_landsat_c2_l2(best)

    ndvi = processed.normalizedDifference(["SR_B5", "SR_B4"]).rename("NDVI")
    ndbi = processed.normalizedDifference(["SR_B6", "SR_B5"]).rename("NDBI")
    export_img = processed.select(["LST_C"]).addBands([ndvi, ndbi]).clip(roi)

    result = {
        "scene_count": count,
        "selected_scene_id": scene_id,
        "cloud_cover": best.get("CLOUD_COVER").getInfo(),
        "date_acquired": best.get("DATE_ACQUIRED").getInfo(),
    }

    if export_to_drive:
        task = ee.batch.Export.image.toDrive(
            image=export_img.toFloat(),
            description=f"HeatEquity_Pune_{scene_id}",
            folder="HeatEquity",
            fileNamePrefix=f"pune_gee_{scene_id}",
            region=roi,
            scale=TARGET_RESOLUTION_M,
            crs=TARGET_CRS,
            maxPixels=1e9,
        )
        task.start()
        result["export_task_id"] = task.id

    return result


if __name__ == "__main__":
    print(
        "GEE adapter ready. To run interactively after `earthengine authenticate`:\n"
        "  set GEE_PROJECT=your-project-id\n"
        "  python -c \"from pipeline.gee_acquire import fetch_pune_lst_from_gee; "
        "print(fetch_pune_lst_from_gee())\""
    )
