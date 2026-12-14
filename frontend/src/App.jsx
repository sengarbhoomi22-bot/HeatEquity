import React, { useEffect, useMemo, useState } from "react";
import PuneHeatMap from "./components/PuneHeatMap.jsx";
import { DecileProfileChart, LstHistogramChart } from "./components/Charts.jsx";

function formatIst(utcIso) {
  if (!utcIso) return "—";
  const d = new Date(utcIso);
  return d.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }) + " IST";
}

export default function App() {
  const [seasonsIndex, setSeasonsIndex] = useState(null);
  const [selectedSeason, setSelectedSeason] = useState(null);
  const [stats, setStats] = useState(null);
  const [mlMetrics, setMlMetrics] = useState(null);
  const [overlayManifest, setOverlayManifest] = useState(null);
  const [wardsGeoJson, setWardsGeoJson] = useState(null);
  const [boundaryGeoJson, setBoundaryGeoJson] = useState(null);
  const [gridState, setGridState] = useState(null);

  const [activeTab, setActiveTab] = useState("overview");
  const [wardSearch, setWardSearch] = useState("");
  const [focusedWardNum, setFocusedWardNum] = useState(null);
  const [error, setError] = useState(null);

  // Load season index & Pune boundary
  useEffect(() => {
    Promise.all([
      fetch("/data/seasons_index.json").then((r) => r.json()),
      fetch("/data/pune_boundary.geojson").then((r) => r.json()),
    ])
      .then(([idx, boundary]) => {
        setSeasonsIndex(idx);
        setBoundaryGeoJson(boundary);
        setSelectedSeason(idx.default_season);
      })
      .catch((err) => setError(`Failed to load processed dataset index: ${err.message}`));
  }, []);

  // Load active season data
  useEffect(() => {
    if (!selectedSeason) return;
    setError(null);
    Promise.all([
      fetch(`/data/${selectedSeason}/heat_statistics.json`).then((r) => r.json()),
      fetch(`/data/${selectedSeason}/ml_metrics.json`).then((r) => r.json()),
      fetch(`/data/${selectedSeason}/overlay_manifest.json`).then((r) => r.json()),
      fetch(`/data/${selectedSeason}/wards_stats.geojson`).then((r) => r.json()),
    ])
      .then(async ([st, ml, ov, wards]) => {
        setStats(st);
        setMlMetrics(ml);
        setOverlayManifest(ov);
        setWardsGeoJson(wards);

        if (ov?.inspect_grid?.url) {
          const buf = await fetch(ov.inspect_grid.url).then((r) => r.arrayBuffer());
          setGridState({
            meta: ov.inspect_grid,
            buffer: new Int16Array(buf),
          });
        }
      })
      .catch((err) => setError(`Failed to load season '${selectedSeason}': ${err.message}`));
  }, [selectedSeason]);

  const filteredWards = useMemo(() => {
    const all = stats?.wards_summary?.all_wards || [];
    const q = wardSearch.trim().toLowerCase();
    if (!q) return all;
    return all.filter(
      (w) => w.name.toLowerCase().includes(q) || String(w.wardnum).includes(q)
    );
  }, [stats, wardSearch]);

  if (error) {
    return (
      <div style={{ padding: 32, maxWidth: 640, margin: "40px auto", background: "#fff", border: "1px solid #fecaca", borderRadius: 8 }}>
        <h2 style={{ marginTop: 0, color: "#b91c1c" }}>HeatEquity Data Load Error</h2>
        <p>{error}</p>
        <p style={{ fontSize: 13, color: "#475569" }}>
          Ensure the Python geospatial pipeline has been executed: <code>python -m pipeline.run_all</code>
        </p>
      </div>
    );
  }

  if (!stats || !overlayManifest) {
    return (
      <div style={{ padding: 48, textAlign: "center", color: "#475569" }}>
        Loading Pune satellite Land Surface Temperature rasters...
      </div>
    );
  }

  const acq = stats.acquisition;
  const lstAll = stats.lst_all_pune_c;
  const lstLand = stats.lst_land_only_c;
  const cov = stats.coverage;

  return (
    <div className="app-shell">
      <header className="top-header">
        <div className="brand-block">
          <h1>
            HeatEquity · Pune Satellite Heat Map
            <span className="brand-badge">Real Satellite LST</span>
          </h1>
          <p>Closing the Gap Between Measured Surface Heat and Lived Heat in Pune (PMC)</p>
        </div>

        <div className="header-meta">
          {seasonsIndex?.seasons?.length > 1 && (
            <select
              className="season-select"
              value={selectedSeason}
              onChange={(e) => setSelectedSeason(e.target.value)}
            >
              {seasonsIndex.seasons.map((s) => (
                <option key={s.season_key} value={s.season_key}>
                  {s.season_label}
                </option>
              ))}
            </select>
          )}
          <div className="meta-pill">
            <span>Satellite:</span>
            <strong>{acq.landsat_platform?.toUpperCase()} C2 L2</strong>
          </div>
          <div className="meta-pill">
            <span>Overpass:</span>
            <strong>{formatIst(acq.landsat_datetime_utc)}</strong>
          </div>
          <div className="meta-pill">
            <span>Resolution:</span>
            <strong>30m (100m TIRS)</strong>
          </div>
        </div>
      </header>

      <div className="caveat-strip">
        <strong>Scientific Reliability Notice:</strong>
        <span>
          Satellite Land Surface Temperature (LST) measures physical skin temperature of rooftops, asphalt, bare soil, and canopy—<strong>not</strong> 2m ambient air temperature or human-perceived heat index. Single daytime overpass snapshot ({formatIst(acq.landsat_datetime_utc)}).
        </span>
      </div>

      <main className="workspace">
        <PuneHeatMap
          overlayManifest={overlayManifest}
          wardsGeoJson={wardsGeoJson}
          boundaryGeoJson={boundaryGeoJson}
          gridState={gridState}
          focusedWardNum={focusedWardNum}
          onSelectWard={setFocusedWardNum}
        />

        <aside className="sidebar">
          <nav className="tab-bar">
            {[
              ["overview", "Overview & Stats"],
              ["wards", `PMC Wards (${stats.wards_summary.total_wards})`],
              ["correlations", "NDVI & NDBI"],
              ["ml", "ML & Methodology"],
            ].map(([id, label]) => (
              <button
                key={id}
                type="button"
                className={`tab-btn ${activeTab === id ? "active" : ""}`}
                onClick={() => setActiveTab(id)}
              >
                {label}
              </button>
            ))}
          </nav>

          <div className="sidebar-scroll">
            {activeTab === "overview" && (
              <>
                <div className="kpi-grid">
                  <div className="kpi-card">
                    <div className="kpi-label">Mean Surface LST</div>
                    <div className="kpi-value" style={{ color: "var(--hot)" }}>
                      {lstAll.mean.toFixed(2)} °C
                    </div>
                    <div className="kpi-sub">
                      Land-only mean: <strong className="mono">{lstLand.mean.toFixed(2)} °C</strong> (±{lstLand.std.toFixed(2)}°C)
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Min / Max LST</div>
                    <div className="kpi-value">
                      {lstAll.min.toFixed(1)}° / {lstAll.max.toFixed(1)}°C
                    </div>
                    <div className="kpi-sub">
                      P10–P90: <span className="mono">{lstAll.p10.toFixed(1)}° – {lstAll.p90.toFixed(1)}°C</span>
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Valid Pixel Coverage</div>
                    <div className="kpi-value">{cov.valid_pixel_pct}%</div>
                    <div className="kpi-sub">
                      {cov.valid_pixels.toLocaleString()} px · Cloud-masked: {cov.cloud_masked_pct}%
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Thermal Hotspots (+1σ)</div>
                    <div className="kpi-value">{stats.thermal_zones.hotspot_area_km2} km²</div>
                    <div className="kpi-sub">
                      ≥ {stats.thermal_zones.hotspot_threshold_c}°C ({stats.thermal_zones.hotspot_pct_of_land}% of land)
                    </div>
                  </div>
                </div>

                <div className="panel-card">
                  <div className="panel-title">
                    <span>LST Distribution (Pune Land Pixels)</span>
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-subtle)" }}>
                      n = {lstLand.count.toLocaleString()}
                    </span>
                  </div>
                  <LstHistogramChart
                    histogram={stats.profiles.lst_histogram}
                    meanC={lstLand.mean}
                    hotspotC={stats.thermal_zones.hotspot_threshold_c}
                    coolspotC={stats.thermal_zones.coolspot_threshold_c}
                  />
                </div>

                <div className="panel-card">
                  <div className="panel-title">Land-Cover Thermal Contrast</div>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Surface Class (Sentinel-2)</th>
                        <th>Share</th>
                        <th>Mean LST</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr>
                        <td>Dense Vegetation (NDVI ≥ 0.40)</td>
                        <td className="mono">{stats.indicators.ndvi_classes.dense_veg_gte_0_4_pct}%</td>
                        <td className="mono tag-cool">
                          {stats.indicators.ndvi_classes.mean_lst_dense_veg_c ?? "—"} °C
                        </td>
                      </tr>
                      <tr>
                        <td>Sparse Veg / Built-Up (NDVI &lt; 0.20)</td>
                        <td className="mono">{stats.indicators.ndvi_classes.sparse_or_builtup_lt_0_2_pct}%</td>
                        <td className="mono tag-hot">
                          {stats.indicators.ndvi_classes.mean_lst_sparse_builtup_c ?? "—"} °C
                        </td>
                      </tr>
                      <tr>
                        <td>Built-Up Impervious (NDBI &gt; 0)</td>
                        <td className="mono">{stats.indicators.ndbi_classes.builtup_positive_ndbi_gt_0_pct}%</td>
                        <td className="mono tag-hot">
                          {stats.indicators.ndbi_classes.mean_lst_builtup_c ?? "—"} °C
                        </td>
                      </tr>
                      <tr>
                        <td>Non-Built-Up (NDBI ≤ 0)</td>
                        <td className="mono">
                          {(100 - stats.indicators.ndbi_classes.builtup_positive_ndbi_gt_0_pct).toFixed(2)}%
                        </td>
                        <td className="mono tag-cool">
                          {stats.indicators.ndbi_classes.mean_lst_non_builtup_c ?? "—"} °C
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>

                <div className="panel-card">
                  <div className="panel-title">Acquisition Provenance</div>
                  <div style={{ fontSize: 12, lineHeight: 1.6, color: "var(--text-muted)" }}>
                    <div><strong>Source:</strong> {acq.data_provider}</div>
                    <div><strong>Landsat Scene:</strong> <span className="mono">{acq.landsat_scene_id}</span> (WRS {acq.landsat_wrs}, Cloud {acq.landsat_cloud_cover_scene_pct}%)</div>
                    <div><strong>Sentinel-2 Scene:</strong> <span className="mono">{acq.sentinel2_scene_id}</span> (MGRS {acq.sentinel2_mgrs_tile}, Cloud {acq.sentinel2_cloud_cover_scene_pct?.toFixed(4)}%)</div>
                    <div><strong>Boundary:</strong> PMC 2022 Wards ({cov.pune_area_km2} km², {cov.crs})</div>
                  </div>
                </div>
              </>
            )}

            {activeTab === "wards" && (
              <div className="panel-card">
                <div className="panel-title">
                  <span>PMC Ward Heat Equity Ranking</span>
                  <span style={{ fontSize: 11, color: "var(--text-subtle)" }}>Click row to zoom</span>
                </div>
                <input
                  type="text"
                  className="search-input"
                  placeholder="Search Pune ward or locality (e.g., Kharadi, Kothrud, Hadapsar)..."
                  value={wardSearch}
                  onChange={(e) => setWardSearch(e.target.value)}
                />
                <div style={{ maxHeight: 520, overflowY: "auto" }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>Ward / Locality</th>
                        <th>Mean</th>
                        <th>Δ City</th>
                        <th>Hot%</th>
                        <th>NDVI</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredWards.map((w) => (
                        <tr
                          key={w.wardnum}
                          onClick={() => setFocusedWardNum(w.wardnum)}
                          style={{
                            background: focusedWardNum === w.wardnum ? "var(--accent-soft)" : undefined,
                          }}
                        >
                          <td className="mono">{w.wardnum}</td>
                          <td>{w.name}</td>
                          <td className="mono">{w.mean_lst_c.toFixed(1)}°</td>
                          <td className={`mono ${w.anomaly_vs_city_c >= 0 ? "tag-hot" : "tag-cool"}`}>
                            {w.anomaly_vs_city_c >= 0 ? "+" : ""}
                            {w.anomaly_vs_city_c.toFixed(1)}°
                          </td>
                          <td className="mono">{w.hotspot_pct}%</td>
                          <td className="mono">{w.mean_ndvi?.toFixed(2) ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {activeTab === "correlations" && (
              <>
                <div className="panel-card">
                  <div className="panel-title">
                    <span>Vegetation Cooling Effect (LST vs. S2 NDVI)</span>
                    <span className="mono" style={{ fontSize: 11.5, color: "#15803d" }}>
                      r = {stats.correlations.lst_vs_s2_ndvi.pearson_r}
                    </span>
                  </div>
                  <p className="panel-sub">
                    Across {stats.correlations.lst_vs_s2_ndvi.n.toLocaleString()} valid land pixels, Spearman ρ ={" "}
                    <strong className="mono">{stats.correlations.lst_vs_s2_ndvi.spearman_rho}</strong>.
                    Higher canopy density lowers daytime radiative skin temperature.
                  </p>
                  <DecileProfileChart
                    data={stats.profiles.lst_by_ndvi_decile}
                    xLabel="Sentinel-2 NDVI Decile Mean"
                    color="#15803d"
                  />
                </div>

                <div className="panel-card">
                  <div className="panel-title">
                    <span>Built-Up Warming Effect (LST vs. S2 NDBI)</span>
                    <span className="mono" style={{ fontSize: 11.5, color: "#dc2626" }}>
                      r = {stats.correlations.lst_vs_s2_ndbi.pearson_r}
                    </span>
                  </div>
                  <p className="panel-sub">
                    Spearman ρ = <strong className="mono">{stats.correlations.lst_vs_s2_ndbi.spearman_rho}</strong>.
                    Higher built-up / bare impervious index corresponds to elevated surface temperatures.
                  </p>
                  <DecileProfileChart
                    data={stats.profiles.lst_by_ndbi_decile}
                    xLabel="Sentinel-2 NDBI Decile Mean"
                    color="#dc2626"
                  />
                </div>

                <div className="panel-card">
                  <div className="panel-title">Cross-Sensor Index Summary</div>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Index</th>
                        <th>Mean</th>
                        <th>Min / Max</th>
                        <th>r vs LST</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr>
                        <td>Sentinel-2 NDVI</td>
                        <td className="mono">{stats.indicators.sentinel2_ndvi.mean.toFixed(3)}</td>
                        <td className="mono">
                          {stats.indicators.sentinel2_ndvi.min.toFixed(2)} / {stats.indicators.sentinel2_ndvi.max.toFixed(2)}
                        </td>
                        <td className="mono">{stats.correlations.lst_vs_s2_ndvi.pearson_r}</td>
                      </tr>
                      <tr>
                        <td>Sentinel-2 NDBI</td>
                        <td className="mono">{stats.indicators.sentinel2_ndbi.mean.toFixed(3)}</td>
                        <td className="mono">
                          {stats.indicators.sentinel2_ndbi.min.toFixed(2)} / {stats.indicators.sentinel2_ndbi.max.toFixed(2)}
                        </td>
                        <td className="mono">{stats.correlations.lst_vs_s2_ndbi.pearson_r}</td>
                      </tr>
                      <tr>
                        <td>Landsat 9 NDVI</td>
                        <td className="mono">{stats.indicators.landsat_ndvi.mean.toFixed(3)}</td>
                        <td className="mono">
                          {stats.indicators.landsat_ndvi.min.toFixed(2)} / {stats.indicators.landsat_ndvi.max.toFixed(2)}
                        </td>
                        <td className="mono">{stats.correlations.lst_vs_landsat_ndvi.pearson_r}</td>
                      </tr>
                      <tr>
                        <td>Landsat 9 NDBI</td>
                        <td className="mono">{stats.indicators.landsat_ndbi.mean.toFixed(3)}</td>
                        <td className="mono">
                          {stats.indicators.landsat_ndbi.min.toFixed(2)} / {stats.indicators.landsat_ndbi.max.toFixed(2)}
                        </td>
                        <td className="mono">{stats.correlations.lst_vs_landsat_ndbi.pearson_r}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </>
            )}

            {activeTab === "ml" && (
              <>
                {mlMetrics && (
                  <div className="panel-card">
                    <div className="panel-title">
                      <span>Spatial ML Model (Anti-Leakage Block CV)</span>
                      <span className="mono" style={{ fontSize: 11, color: "var(--accent)" }}>
                        Best: {mlMetrics.best_model}
                      </span>
                    </div>
                    <p className="panel-sub">{mlMetrics.validation_strategy}</p>
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Model</th>
                          <th>CV MAE</th>
                          <th>CV RMSE</th>
                          <th>CV R²</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(mlMetrics.model_comparison).map(([mName, m]) => (
                          <tr key={mName} style={{ fontWeight: mName === mlMetrics.best_model ? 700 : 400 }}>
                            <td>{mName}</td>
                            <td className="mono">{m.spatial_cv_mae_c.toFixed(2)} °C</td>
                            <td className="mono">{m.spatial_cv_rmse_c.toFixed(2)} °C</td>
                            <td className="mono">{m.spatial_cv_r2.toFixed(3)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>

                    <div style={{ marginTop: 12 }}>
                      <div className="controls-title">Top Spectral Feature Importances</div>
                      {mlMetrics.feature_importance.slice(0, 6).map((f) => (
                        <div key={f.feature} style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4, fontSize: 11.5 }}>
                          <span className="mono" style={{ width: 95 }}>{f.feature}</span>
                          <div style={{ flex: 1, height: 8, background: "#e2e8f0", borderRadius: 4, overflow: "hidden" }}>
                            <div
                              style={{
                                width: `${Math.min(100, f.importance * 220)}%`,
                                height: "100%",
                                background: "var(--accent)",
                              }}
                            />
                          </div>
                          <span className="mono" style={{ width: 42, textAlign: "right" }}>
                            {(f.importance * 100).toFixed(1)}%
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="panel-card">
                  <div className="panel-title">Processing Methodology</div>
                  <ul className="limitation-list">
                    <li>
                      <strong>Thermal Conversion:</strong> USGS Landsat C2 L2 <code>ST_B10</code> scaled via{" "}
                      <code>DN × 0.00341802 + 149.0 − 273.15</code> to degrees Celsius.
                    </li>
                    <li>
                      <strong>Quality Masking:</strong> Landsat <code>QA_PIXEL</code> bits 0–5 (Fill, Dilated Cloud, Cirrus, Cloud, Shadow, Snow) and Sentinel-2 <code>SCL</code> classes &#123;0,1,3,8,9,10,11&#125; masked prior to clipping.
                    </li>
                    <li>
                      <strong>Spatial Alignment:</strong> All layers projected to <code>EPSG:32643</code> (UTM Zone 43N, 30m) and exported to <code>EPSG:3857</code> for sub-pixel Leaflet overlay alignment.
                    </li>
                  </ul>
                </div>

                <div className="panel-card">
                  <div className="panel-title">Scientific Limitations</div>
                  <ul className="limitation-list">
                    {stats.scientific_limitations.map((lim, i) => (
                      <li key={i}>{lim}</li>
                    ))}
                    {mlMetrics?.limitations?.map((lim, i) => (
                      <li key={`ml-${i}`}>{lim}</li>
                    ))}
                  </ul>
                </div>
              </>
            )}
          </div>
        </aside>
      </main>
    </div>
  );
}
