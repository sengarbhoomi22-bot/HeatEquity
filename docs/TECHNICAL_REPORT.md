# HeatEquity Technical Report: Satellite-Based Urban Heat Mapping of Pune

**Branch:** `heatmap`  
**Study Area:** Pune Municipal Corporation (PMC), Maharashtra, India (58 electoral wards, 506.93 km²)  
**Target CRS:** `EPSG:32643` (WGS 84 / UTM Zone 43N, 30 m grid)

---

## 1. Objective & Scientific Framing

This module implements a reproducible, real-observation satellite Land Surface Temperature (LST) mapping and urban heat equity analysis pipeline for Pune. It forms the physical remote-sensing baseline for **HeatEquity: Closing the Gap Between Measured Heat and Lived Heat in Pune**.

### Critical Scientific Distinction
- **LST is NOT air temperature:** Satellite thermal infrared sensors measure upwelling radiance from the physical skin of rooftops, roads, bare rock/soil, water, and tree canopies—not 2-meter ambient air temperature ($T_a$).
- **LST is NOT human-perceived heat:** Thermal comfort depends on air temperature, relative humidity, wind speed, mean radiant temperature in shaded street canyons, indoor housing ventilation, and socioeconomic exposure.
- **Temporal Scope:** The primary map reflects a single clear-sky pre-monsoon daytime overpass on **14 April 2026 at 05:27:36 UTC (10:57:36 IST)** and does not represent nocturnal heat islands or seasonal averages.

---

## 2. Data Sources & Acquisition Provenance

All data is acquired programmatically via `pipeline/acquire.py` without hardcoded credentials:

| Dataset | Identifier / Product | Acquisition Timestamp | Cloud Cover | Resolution | Source |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Thermal & Optical** | USGS Landsat 9 C2 L2 (`LC09_L2SP_147047_20260414_02_T1`, WRS 147/047) | `2026-04-14T05:27:36Z` (`10:57 IST`) | `0.0%` | 30 m (100 m native TIRS Band 10) | Microsoft Planetary Computer STAC (`landsat-c2-l2`) |
| **High-Res Optical/SWIR** | Copernicus Sentinel-2C L2A (`S2C_MSIL2A_20260413T053021_R105_T43QCA_20260413T084816`, MGRS `43QCA`) | `2026-04-13T05:30:21Z` (`11:00 IST`) | `0.000169%` | 10 m (`B02–B04`, `B08`), 20 m (`B11`, `SCL`) | Microsoft Planetary Computer STAC (`sentinel-2-l2a`) |
| **Administrative Boundary** | PMC 2022 Final Prabhag Rachna (58 Electoral Wards) | 2022 | — | Vector GeoJSON | DataMeet Municipal Spatial Data (MIT License) |

*(An optional Google Earth Engine acquisition adapter is also provided in `pipeline/gee_acquire.py` for users who authenticate with `earthengine authenticate` and supply a `GEE_PROJECT` ID.)*

---

## 3. Geospatial Preprocessing Methodology (`pipeline/preprocess.py`)

1. **Boundary Clipping & Canonical Grid:** All 58 PMC wards (`EPSG:4326`) were dissolved into a single valid polygon, projected to `EPSG:32643` (UTM Zone 43N), and snapped to an aligned 30 m grid (`871 × 1011` pixels; `563,255` pixels inside PMC = `506.93 km²`).
2. **Landsat `QA_PIXEL` Quality Masking:** Masked bits `0` (Fill), `1` (Dilated Cloud), `2` (Cirrus), `3` (Cloud), `4` (Cloud Shadow), and `5` (Snow). Bit `7` (Water, `4,077` pixels) was tracked separately so reservoirs/rivers (e.g., Khadakwasla, Pashan, Mula-Mutha) are preserved in citywide thermal rasters while excluded from land-only vegetation/built-up regressions (`559,178` land pixels).
3. **Thermal Conversion to °C:** Using USGS Collection 2 Level-2 science scaling factors for `ST_B10` (`lwir11`):
   $$\text{LST}_{\text{K}} = \text{DN} \times 0.00341802 + 149.0, \qquad \text{LST}_{^\circ\text{C}} = \text{LST}_{\text{K}} - 273.15$$
   Pixels outside physical bounds `[5.0, 70.0] °C` are rejected. Result: **100.0% valid cloud-free coverage** across Pune (`0.0%` cloud-masked).
4. **Sentinel-2 `SCL` Masking & Resampling:** Masked Scene Classification Layer (`SCL`) classes `{0, 1, 3, 8, 9, 10, 11}` (No Data, Saturated, Cloud Shadow, Clouds, Cirrus, Snow). Surface reflectance bands were scaled dynamically from STAC `raster:bands` metadata (`scale = 0.0001`, Processing Baseline `offset = -0.1`, clamped `[0, 1]`). 10 m bands (`B02, B03, B04, B08`) were aggregated to 30 m via `Resampling.average`; 20 m `B11` via `Resampling.bilinear`; `SCL` and `QA_PIXEL` via `Resampling.nearest`.
5. **Spectral Indicators:**
   - **NDVI:** $(\text{NIR} - \text{Red}) / (\text{NIR} + \text{Red})$
   - **NDBI:** $(\text{SWIR1} - \text{NIR}) / (\text{SWIR1} + \text{NIR})$
   - **NDWI:** $(\text{Green} - \text{NIR}) / (\text{Green} + \text{NIR})$

---

## 4. Urban Heat Results & Indicator Analysis (`pipeline/indicators.py`)

### A. Land Surface Temperature Summary (14 April 2026)
- **All Pune (`n = 563,255` px):** Mean = **47.62 °C**, Median = **47.45 °C**, Std = **3.94 °C**, Min = **29.81 °C** (water), Max = **60.70 °C**, P10 = **42.93 °C**, P90 = **52.82 °C**.
- **Land-Only (`n = 559,178` px):** Mean = **47.72 °C**, Std = **3.77 °C**, Min = **31.63 °C**, Max = **60.70 °C**.
- **Thermal Hotspots ($\ge \mu_{\text{land}} + 1\sigma = 51.49\,^\circ\text{C}$):** **88.61 km²** (`17.61%` of land area).
- **Thermal Coolspots ($\le \mu_{\text{land}} - 1\sigma = 43.95\,^\circ\text{C}$):** **78.64 km²** (`15.63%` of land area).

### B. Vegetation (NDVI) & Built-Up (NDBI) Relationships
Across `559,178` valid land pixels:
- **LST vs. Sentinel-2 NDVI:** Pearson $r = -0.4816$, Spearman $\rho = -0.4433$ (Landsat NDVI: $r = -0.5666$).
  - Dense vegetation ($\text{NDVI} \ge 0.40$, `5.77%` of land): Mean LST = **42.88 °C**
  - Sparse / built-up ($\text{NDVI} < 0.20$, `59.28%` of land): Mean LST = **49.09 °C** (**6.21 °C** surface cooling differential)
- **LST vs. Sentinel-2 NDBI:** Pearson $r = +0.6395$, Spearman $\rho = +0.6480$ (Landsat NDBI: $r = +0.6258$).
  - Built-up ($\text{NDBI} > 0$, `62.14%` of land): Mean LST = **49.31 °C**
  - Non-built-up ($\text{NDBI} \le 0$, `37.86%` of land): Mean LST = **45.10 °C** (**+4.21 °C** warming differential)

### C. PMC Ward-Level Disparities (58 Wards)
A **8.34 °C** mean LST gap separates Pune's coolest green/institutional wards from its hottest outer-eastern and airport-corridor wards:

- **Hottest 5 Wards:**
  1. `#3 Lohegaon - Vimannagar`: **51.65 °C** (`+3.93 °C` vs city, `54.5%` hotspot area)
  2. `#46 Mohammad wadi - Uruli Devachi`: **51.12 °C** (`+3.41 °C`, `48.4%` hotspot area)
  3. `#4 East Kharadi - Wagholi`: **50.21 °C** (`+2.50 °C`, `35.3%` hotspot area)
  4. `#1 Dhanori - Vishrantwadi`: **49.77 °C** (`+2.05 °C`, `34.3%` hotspot area)
  5. `#47 Kondhva Bk - Yewalewadi`: **49.53 °C** (`+1.81 °C`, `23.3%` hotspot area)
- **Coolest 5 Wards:**
  1. `#16 Fergusson College - Erandwane`: **43.31 °C** (`-4.41 °C` vs city, `0.1%` hotspot area, mean NDVI `0.262`)
  2. `#11 Bopodi - Savitribai Phule Pune University`: **43.42 °C** (`-4.30 °C`, mean NDVI `0.293`)
  3. `#21 Koregaon park - Mundhwa`: **43.59 °C** (`-4.12 °C`)
  4. `#38 Shivdarshan - Padmavati`: **43.72 °C** (`-4.00 °C`)
  5. `#51 Vadgaon Bk - Manikbaug`: **43.86 °C** (`-3.86 °C`)

Diagnostic plots are saved in `outputs/figures/summer_2026/`:
- `lst_distribution.png`
- `lst_vs_ndvi_ndbi.png`
- `ward_heat_extremes.png`

---

## 5. Spatially Validated ML Model (`pipeline/ml_model.py`)

### Justification & Anti-Leakage Validation
To evaluate cross-sensor thermal estimation and gap-filling from Sentinel-2 optical/SWIR reflectance (`B02, B03, B04, B08, B11`, `NDVI`, `NDBI`, `NDWI`, plus `3×3` neighborhood mean indices — **no spatial coordinate features**), we trained models on `80,000` sampled valid land pixels using **5-fold Spatial Block GroupKFold** across `113` spatial blocks (`2.49 km × 2.49 km` each). Spatial blocking prevents adjacent 100 m TIRS pixels from leaking across train/test splits.

| Model | Spatial-CV MAE (°C) | Spatial-CV RMSE (°C) | Spatial-CV $R^2$ |
| :--- | :---: | :---: | :---: |
| Ridge Regression (Baseline) | 1.785 | 2.253 | 0.6407 |
| Random Forest (`120` trees) | 1.570 | 2.002 | 0.7164 |
| **XGBoost (`hist`, best)** | **1.558** | **1.981** | **0.7223** |

- **Full-Pune Comparison (`559,178` land pixels):** MAE = **1.505 °C**, RMSE = **1.910 °C**, $R^2 = \mathbf{0.7432}$, mean bias = **-0.006 °C**.
- **Top Feature Importances (XGBoost):** `S2_NDBI_3x3` (`52.55%`), `S2_NDVI_3x3` (`13.39%`), `S2_NDBI` (`9.58%`), `S2_NDWI_3x3` (`6.07%`). Neighborhood built-up density and canopy cover dominate thermal variance.
- **Limitations:** Passive optical/SWIR reflectance cannot directly resolve metal/concrete roof emissivity, building canyon geometry/shading, soil moisture depth, or industrial point heat sources. Additionally, a single daytime model does not generalize across seasons or nighttime cooling without multi-temporal training data.
