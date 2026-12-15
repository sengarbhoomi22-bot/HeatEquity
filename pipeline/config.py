
"""Configuration constants and directory layout for HeatEquity."""

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Local storage by default; Render uses /var/data.
DATA_DIR = Path(
    os.getenv("HEATEQUITY_DATA_DIR", str(PROJECT_ROOT / "data"))
)

BOUNDARIES_DIR = DATA_DIR / "boundaries"
SCENES_DIR = DATA_DIR / "scenes"

PUNE_BOUNDARY_PATH = BOUNDARIES_DIR / "pune_boundary.geojson"
PUNE_WARDS_PATH = BOUNDARIES_DIR / "pune_wards.geojson"

LATEST_POINTER_PATH = SCENES_DIR / "latest.json"
UPDATE_STATUS_PATH = SCENES_DIR / "update_status.json"
UPDATE_LOG_PATH = SCENES_DIR / "update_log.json"

# Auto-update scheduler intervals (hours / days)
STAC_CHECK_INTERVAL_HOURS = 24
EXPECTED_PASS_OFFSET_DAYS = 8
EXPECTED_PASS_CHECK_INTERVAL_HOURS = 3
UPDATE_LOG_MAX_ENTRIES = 100

STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
STAC_COLLECTION = "landsat-c2-l2"
LANDSAT_PLATFORMS = ["landsat-8", "landsat-9"]

# Search bounding box around Pune Municipal Corporation (PMC)
PUNE_SEARCH_BBOX = [73.73, 18.38, 74.02, 18.63]

# Scene eligibility thresholds
MAX_SCENE_CLOUD_COVER_PCT = 20.0
MIN_PMC_VALID_PIXEL_PCT = 80.0

# USGS Landsat Collection 2 Level-2 official thermal scaling
LANDSAT_ST_SCALE = 0.00341802
LANDSAT_ST_OFFSET_K = 149.0
KELVIN_TO_CELSIUS = 273.15

LST_FORMULA = (
    "Kelvin = DN * 0.00341802 + 149.0; "
    "Celsius = Kelvin - 273.15; DN 0 = NoData"
)

# USGS Landsat Collection 2 Level-2 Surface Reflectance scaling
LANDSAT_SR_SCALE = 0.0000275
LANDSAT_SR_OFFSET = -0.2

# USGS Landsat Collection 2 Level-2 ST_QA scaling
LANDSAT_ST_QA_SCALE = 0.01

NODATA_F32 = -9999.0


def ensure_directories() -> None:
    """Create directories and initialize Render persistent storage."""

    local_data_dir = PROJECT_ROOT / "data"

    # Initialize persistent storage from GitHub data on first deployment.
    if DATA_DIR.resolve() != local_data_dir.resolve():

        if local_data_dir.exists() and (
            not DATA_DIR.exists() or not any(DATA_DIR.iterdir())
        ):
            DATA_DIR.mkdir(parents=True, exist_ok=True)

            shutil.copytree(
                local_data_dir,
                DATA_DIR,
                dirs_exist_ok=True
            )

    BOUNDARIES_DIR.mkdir(parents=True, exist_ok=True)
    SCENES_DIR.mkdir(parents=True, exist_ok=True)
