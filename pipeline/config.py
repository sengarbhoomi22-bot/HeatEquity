"""Configuration constants and directory layout for HeatEquity."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = PROJECT_ROOT / "data"
BOUNDARIES_DIR = DATA_DIR / "boundaries"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"

OUTPUTS_DIR = PROJECT_ROOT / "outputs"
FIGURES_DIR = OUTPUTS_DIR / "figures"
MODELS_DIR = PROJECT_ROOT / "models"

FRONTEND_DATA_DIR = PROJECT_ROOT / "frontend" / "public" / "data"

PUNE_BOUNDARY_PATH = BOUNDARIES_DIR / "pune_boundary.geojson"
METADATA_PATH = OUTPUTS_DIR / "scene_metadata.json"
STATS_PATH = OUTPUTS_DIR / "heat_statistics.json"
ML_METRICS_PATH = OUTPUTS_DIR / "ml_metrics.json"
ML_MODEL_PATH = MODELS_DIR / "lst_spatial_model.joblib"

# WGS 84 / UTM Zone 43N (covers 72E - 78E, ideal metric CRS for Pune ~73.85E, 18.52N)
TARGET_CRS = "EPSG:32643"
TARGET_RESOLUTION_M = 30.0

# Search bounding box around Pune Municipal Corporation & immediate urban fringe
PUNE_SEARCH_BBOX = [73.73, 18.40, 74.02, 18.66]

# USGS Landsat Collection 2 Level-2 official scaling factors
# Reference: USGS Landsat 8-9 Collection 2 Level-2 Science Product Guide
LANDSAT_ST_SCALE = 0.00341802
LANDSAT_ST_OFFSET_K = 149.0
KELVIN_TO_CELSIUS = 273.15

LANDSAT_SR_SCALE = 0.0000275
LANDSAT_SR_OFFSET = -0.2

# Sentinel-2 L2A reflectance scale factor
SENTINEL2_SR_SCALE = 0.0001

# Physically plausible Land Surface Temperature bounds for Pune (Celsius)
LST_VALID_MIN_C = 5.0
LST_VALID_MAX_C = 70.0


def ensure_directories() -> None:
    """Create required project output directories if they do not exist."""
    for path in (
        BOUNDARIES_DIR,
        RAW_DIR,
        PROCESSED_DIR,
        OUTPUTS_DIR,
        FIGURES_DIR,
        MODELS_DIR,
        FRONTEND_DATA_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)
