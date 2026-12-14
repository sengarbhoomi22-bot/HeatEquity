# HeatEquity

Closing the Gap Between Measured Heat and Lived Heat in Pune.

HeatEquity is an AI-powered urban heat resilience project that combines satellite-based heat mapping with community heat perception.

---

## Satellite-Based Urban Heat Mapping Feature (`heatmap` branch)

This module builds a reproducible, real-observation **Land Surface Temperature (LST)**, **NDVI**, **NDBI**, and **PMC Ward Heat Equity** mapping system for Pune, Maharashtra, India, backed by official **USGS Landsat 9 Collection 2 Level-2** thermal imagery (`ST_B10`) and **Copernicus Sentinel-2C Level-2A** optical/SWIR data.

### Key Measured Results (Pune Municipal Corporation · 14 April 2026, 10:57 IST)
- **Area & Coverage:** `506.93 km²` across `58` PMC electoral wards (`563,255` pixels at `30 m` resolution, `EPSG:32643`), `100.0%` valid cloud-free coverage.
- **Land Surface Temperature (°C):** Mean **47.62 °C** (Land-only: **47.72 °C ± 3.77 °C**), Min **29.81 °C**, Max **60.70 °C**.
- **Thermal Hotspots ($\ge 51.49\,^\circ\text{C}$, Mean + $1\sigma$):** `88.61 km²` (`17.61%` of Pune land area).
- **Vegetation Cooling:** Dense vegetation ($\text{NDVI} \ge 0.40$) averages **42.88 °C** vs. **49.09 °C** in sparse/built-up zones ($\text{NDVI} < 0.20$) — a **6.21 °C** surface cooling differential ($r = -0.482$ with S2 NDVI; $r = +0.640$ with S2 NDBI).
- **Spatially Validated ML Model:** 5-fold Spatial Block CV (`2.49 km` blocks, zero coordinate leakage) achieves **MAE = 1.56 °C**, **RMSE = 1.98 °C**, **$R^2 = 0.722$** using XGBoost on Sentinel-2 spectral and `3×3` neighborhood features.

> **Scientific Note:** Satellite LST measures physical surface/skin temperature (rooftops, roads, soil, canopy), **not** 2m ambient air temperature or human-perceived heat index. See [docs/TECHNICAL_REPORT.md](docs/TECHNICAL_REPORT.md) for full methodology and limitations.

---

## Repository Structure

```text
HeatEquity/
├── pipeline/
│   ├── config.py            # Paths, CRS (EPSG:32643), USGS scaling constants
│   ├── acquire.py           # Planetary Computer STAC + DataMeet PMC boundaries
│   ├── gee_acquire.py       # Optional Google Earth Engine acquisition adapter
│   ├── preprocess.py        # QA_PIXEL & SCL cloud masking, LST (°C), clipping
│   ├── indicators.py        # LST/NDVI/NDBI stats, correlations, 58-ward metrics, plots
│   ├── ml_model.py          # Spatial Block CV (Ridge, RF, XGBoost) & model artifact
│   ├── raster_export.py     # EPSG:3857 Leaflet PNG overlays & binary inspection grid
│   └── run_all.py           # End-to-end pipeline orchestrator
├── backend/
│   └── app.py               # Optional FastAPI server for live 30m GeoTIFF pixel queries
├── frontend/                # React + Vite + Leaflet interactive research dashboard
├── tests/
│   └── test_pipeline.py     # Automated raster, statistics, ML, and API verification
├── docs/
│   └── TECHNICAL_REPORT.md  # Full scientific methodology, results, and limitations
├── data/                    # Boundaries, cached raw crops, and processed EPSG:32643 GeoTIFFs
├── outputs/                 # JSON stats, ML metrics, and diagnostic figures
├── models/                  # Saved joblib ML model artifact
└── requirements.txt
```

---

## Running Locally

### 1. Python Environment & Geospatial Pipeline
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Run complete acquisition, preprocessing, indicators, ML, and web export
python -m pipeline.run_all --seasons summer_2026
```

*(To also process the December 2026 winter scene independently: `python -m pipeline.run_all --seasons summer_2026 winter_2026`)*

### 2. Optional Google Earth Engine (GEE) Acquisition
The default pipeline uses Microsoft Planetary Computer STAC (official USGS/Copernicus COGs, no account needed). To use `pipeline/gee_acquire.py` instead:
```powershell
earthengine authenticate
set GEE_PROJECT=your-gcp-project-id
python -m pipeline.gee_acquire
```

### 3. Run Verification Tests
```powershell
.venv\Scripts\pytest.exe -v
```

### 4. Start Frontend Dashboard (and Optional API)
```powershell
# Optional FastAPI backend (port 8000)
.venv\Scripts\uvicorn.exe backend.app:app --reload --port 8000

# Frontend React + Vite + Leaflet dashboard (port 5173)
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173` in your browser.
