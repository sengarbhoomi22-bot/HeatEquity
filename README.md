# HeatEquity

Closing the Gap Between Measured Heat and Lived Heat in Pune.

HeatEquity is an AI-powered urban heat resilience project that combines satellite-based heat mapping with community heat perception.

---

## Verified Self-Updating Satellite LST Pipeline (`heatmap` branch)

HeatEquity acquires real **USGS Landsat 8 / Landsat 9 Collection 2 Level-2** thermal imagery (`lwir11 / ST_B10`) from Microsoft Planetary Computer STAC (anonymous, no API key required), masks clouds/shadows/cirrus via `QA_PIXEL`, clips to the official **Pune Municipal Corporation (PMC)** 58-ward boundary, independently verifies accuracy with `verify_lst.py`, and automatically updates when newer usable scenes are published.

### Current Latest Scene (Verified)
- **Scene ID:** `LC09_L2SP_147047_20261210_02_T1` (`landsat-9`, WRS `147/047`)
- **Acquisition:** `2026-12-10 10:58:02 IST` (`2026-12-10T05:28:02+00:00`)
- **PMC Coverage:** `98.49%` valid unmasked pixels inside PMC (`1.51%` QA_PIXEL cloud/cirrus masked, `506.93 km²`, `30 m` native grid)
- **LST Summary (All PMC):** Mean `33.52 °C`, Min `24.56 °C`, Max `43.95 °C`
- **Formula:** `Kelvin = DN * 0.00341802 + 149.0; Celsius = Kelvin - 273.15; DN 0 = NoData`
- **Independent Verification (`verify_lst.py`):** `MATCHES SOURCE` (10 fixed Pune landmarks + overall PMC mean/min/max all `< 0.0001 °C` difference vs. raw USGS COG)

> **Scientific Note:** Surface temperature at satellite pass time, not air or felt temperature.

---

## Repository Structure

```text
HeatEquity/
├── pipeline/
│   ├── config.py            # STAC settings, PMC thresholds, USGS scaling constants
│   ├── scene_pipeline.py    # Native-grid COG windowing, QA_PIXEL masking, LST/NDVI/NDBI, overlays
│   ├── updater.py           # Atomic staging + verify_lst.py gate + latest.json pointer
│   └── gee_acquire.py       # Optional Google Earth Engine acquisition adapter
├── backend/
│   └── app.py               # FastAPI + 12h APScheduler + /api/latest, /api/scenes, /api/inspect, /api/check-update
├── frontend/                # React + Vite + Leaflet + OpenStreetMap dashboard (10-min polling)
├── verify_lst.py            # Independent source verification script -> verification_report.json
├── tests/
│   └── test_pipeline.py     # Automated raster, SHA-256, verification, and FastAPI tests
├── data/
│   ├── boundaries/          # PMC dissolved boundary + 58 electoral wards GeoJSON
│   └── scenes/<scene_id>/   # Processed rasters, metadata.json (with SHA-256), stats, overlays, verification_report.json
└── requirements.txt
```

---

## Running Locally

### 1. Python Environment & Initial Scene Fetch
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Fetch, process, and independently verify the newest usable Landsat 8/9 scene
python -m pipeline.updater
```

### 2. Independent Verification
```powershell
python verify_lst.py --write-root-report
# Or verify against a running FastAPI server:
python verify_lst.py --api-url http://127.0.0.1:8000 --write-root-report
```

### 3. Run Backend & Frontend
```powershell
# Terminal 1: FastAPI backend (checks STAC once at startup, every 24h normally, every 3h after +8d expected-pass window)
.venv\Scripts\uvicorn.exe backend.app:app --port 8000

# Terminal 2: React + Vite + Leaflet frontend (SSE push via /api/events + 15-min/tab-focus fallback)
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173`.

### 4. Automated Tests
```powershell
.venv\Scripts\pytest.exe -v
```
