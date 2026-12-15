import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import PuneHeatMap from "./components/PuneHeatMap.jsx";
import { LstHistogramChart } from "./components/Charts.jsx";
import { apiUrl } from "./utils/api.js";

const FALLBACK_POLL_MS = 15 * 60 * 1000; // 15-minute light fallback

export default function App() {
  const [scenesList, setScenesList] = useState([]);
  const [latestSceneId, setLatestSceneId] = useState(null);
  const [selectedSceneId, setSelectedSceneId] = useState(null);

  const [bundle, setBundle] = useState(null);
  const [updateStatus, setUpdateStatus] = useState(null);
  const [wardsGeoJson, setWardsGeoJson] = useState(null);
  const [boundaryGeoJson, setBoundaryGeoJson] = useState(null);
  const [gridState, setGridState] = useState(null);

  const [activeTab, setActiveTab] = useState("provenance");
  const [wardSearch, setWardSearch] = useState("");
  const [focusedWardNum, setFocusedWardNum] = useState(null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [newSceneBanner, setNewSceneBanner] = useState(null);
  const [checkNotice, setCheckNotice] = useState(null);
  const [processingFirstScene, setProcessingFirstScene] = useState(false);
  const [error, setError] = useState(null);

  const selectedSceneRef = useRef(selectedSceneId);
  const latestSceneRef = useRef(latestSceneId);
  selectedSceneRef.current = selectedSceneId;
  latestSceneRef.current = latestSceneId;

  const loadSceneBundle = useCallback(async (sceneId) => {
    setError(null);
    const [sceneRes, wardsRes] = await Promise.all([
      fetch(apiUrl(`/api/scenes/${encodeURIComponent(sceneId)}`)),
      fetch(apiUrl(`/api/scenes/${encodeURIComponent(sceneId)}/wards`)),
    ]);
    if (!sceneRes.ok) {
      const msg = await sceneRes.text();
      throw new Error(`Failed to load scene ${sceneId}: ${msg}`);
    }
    if (!wardsRes.ok) {
      throw new Error(`Failed to load ward statistics for ${sceneId}`);
    }
    const sceneData = await sceneRes.json();
    const wardsData = await wardsRes.json();
    setBundle(sceneData);
    setWardsGeoJson(wardsData);

    const gridUrl = sceneData?.overlay_manifest?.inspect_grid?.url;
    if (gridUrl) {
      const gridResp = await fetch(apiUrl(gridUrl));
      if (gridResp.ok) {
        const buf = await gridResp.arrayBuffer();
        setGridState({
          meta: sceneData.overlay_manifest.inspect_grid,
          buffer: new Float32Array(buf),
        });
      }
    }
  }, []);

  const refreshScenesIndex = useCallback(async () => {
    const r = await fetch(apiUrl("/api/scenes"));
    if (!r.ok) throw new Error("Failed to fetch /api/scenes");
    const data = await r.json();
    setScenesList(data.scenes || []);
    setLatestSceneId(data.latest_scene_id || null);
    if (data.update_status) {
      setUpdateStatus(data.update_status);
    }
    return data;
  }, []);

  const loadInitialData = useCallback(async () => {
    const healthRes = await fetch(apiUrl("/api/health"));
    if (!healthRes.ok) {
      throw new Error(`Backend health check failed (${healthRes.status})`);
    }
    const healthData = await healthRes.json();
    if (healthData.status === "processing first scene") {
      setProcessingFirstScene(true);
      return false;
    }

    const [boundaryRes, latestRes, scenesData] = await Promise.all([
      fetch(apiUrl("/api/boundary")),
      fetch(apiUrl("/api/latest")),
      refreshScenesIndex(),
    ]);

    if (latestRes.status === 503) {
      const errBody = await latestRes.json().catch(() => ({}));
      if (errBody?.detail === "processing first scene") {
        setProcessingFirstScene(true);
        return false;
      }
      throw new Error(errBody?.detail || "No verified Landsat scene published yet.");
    }
    if (!boundaryRes.ok) throw new Error("Failed to load Pune boundary");
    if (!latestRes.ok) {
      const detail = await latestRes.text();
      throw new Error(`Backend /api/latest unavailable (${latestRes.status}): ${detail}`);
    }

    const boundaryData = await boundaryRes.json();
    const latestData = await latestRes.json();

    setProcessingFirstScene(false);
    setBoundaryGeoJson(boundaryData);
    setUpdateStatus(latestData.update_status || scenesData.update_status || null);
    setLatestSceneId(latestData.scene_id);
    setSelectedSceneId(latestData.scene_id);
    setBundle(latestData);

    const [wardsRes, gridRes] = await Promise.all([
      fetch(apiUrl(latestData.urls.wards_geojson)),
      fetch(apiUrl(latestData.urls.inspect_grid)),
    ]);
    if (wardsRes.ok) setWardsGeoJson(await wardsRes.json());
    if (gridRes.ok && latestData.overlay_manifest?.inspect_grid) {
      const buf = await gridRes.arrayBuffer();
      setGridState({
        meta: latestData.overlay_manifest.inspect_grid,
        buffer: new Float32Array(buf),
      });
    }
    return true;
  }, [refreshScenesIndex]);

  const syncLatestFallback = useCallback(async () => {
    try {
      const r = await fetch(apiUrl("/api/latest"));
      if (!r.ok) return;
      const latestData = await r.json();
      if (latestData.update_status) {
        setUpdateStatus(latestData.update_status);
      }
      if (latestData.scene_id && latestData.scene_id !== latestSceneRef.current) {
        const wasViewingLatest = selectedSceneRef.current === latestSceneRef.current;
        setLatestSceneId(latestData.scene_id);
        await refreshScenesIndex();
        if (wasViewingLatest) {
          setSelectedSceneId(latestData.scene_id);
          await loadSceneBundle(latestData.scene_id);
        }
        setNewSceneBanner(
          `New satellite scene loaded: ${latestData.metadata?.acquisition_datetime_ist || latestData.scene_id}`
        );
      }
    } catch {
      // Keep current state; update_status surfaces backend failures
    }
  }, [loadSceneBundle, refreshScenesIndex]);

  // Initial load with friendly auto-retry while backend processes first scene
  useEffect(() => {
    let cancelled = false;
    let retryTimer = null;

    const attemptLoad = async () => {
      try {
        const ready = await loadInitialData();
        if (!cancelled && !ready) {
          retryTimer = setTimeout(attemptLoad, 5000);
        }
      } catch (err) {
        if (!cancelled) {
          setProcessingFirstScene(false);
          setError(err.message);
        }
      }
    };

    attemptLoad();
    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [loadInitialData]);

  // Real-time Server-Sent Events subscription (/api/events)
  useEffect(() => {
    const es = new EventSource(apiUrl("/api/events"));
    es.onmessage = async (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (!payload?.scene_id) return;
        setProcessingFirstScene(false);
        setLatestSceneId(payload.scene_id);
        setSelectedSceneId(payload.scene_id);
        if (!boundaryGeoJson) {
          const bRes = await fetch(apiUrl("/api/boundary"));
          if (bRes.ok) setBoundaryGeoJson(await bRes.json());
        }
        await refreshScenesIndex();
        await loadSceneBundle(payload.scene_id);
        setCheckNotice(null);
        setNewSceneBanner(
          `New satellite scene loaded: ${payload.acquired_ist || payload.scene_id}`
        );
      } catch {
        // Ignore malformed heartbeat or non-JSON frames
      }
    };
    return () => {
      es.close();
    };
  }, [boundaryGeoJson, loadSceneBundle, refreshScenesIndex]);

  // Light fallback: re-fetch /api/latest every 15 minutes and on browser tab focus
  useEffect(() => {
    const timer = setInterval(syncLatestFallback, FALLBACK_POLL_MS);
    const onFocus = () => syncLatestFallback();
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        syncLatestFallback();
      }
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [syncLatestFallback]);

  const handleSelectScene = async (newSceneId) => {
    setSelectedSceneId(newSceneId);
    setFocusedWardNum(null);
    try {
      await loadSceneBundle(newSceneId);
    } catch (err) {
      setError(err.message);
    }
  };

  const handleCheckUpdate = async () => {
    setCheckingUpdate(true);
    setCheckNotice(null);
    try {
      const r = await fetch(apiUrl("/api/check-update"), { method: "POST" });
      const res = await r.json();
      if (res.update_status) {
        setUpdateStatus(res.update_status);
      }
      if (res.status === "updated" && res.scene_id) {
        setLatestSceneId(res.scene_id);
        setSelectedSceneId(res.scene_id);
        await refreshScenesIndex();
        await loadSceneBundle(res.scene_id);
        setNewSceneBanner(
          `New satellite scene loaded: ${res.acquired_ist || res.scene_id}`
        );
      } else if (res.status === "up_to_date") {
        await refreshScenesIndex();
        setCheckNotice(`Already showing newest usable scene (${res.scene_id}).`);
      } else if (res.status === "update_failed") {
        setCheckNotice(null);
      }
    } catch (err) {
      setUpdateStatus((prev) => ({
        ...(prev || {}),
        update_failed: true,
        update_error: err.message,
      }));
    } finally {
      setCheckingUpdate(false);
    }
  };

  const filteredWards = useMemo(() => {
    const all = bundle?.stats?.wards_summary?.all_wards || [];
    const q = wardSearch.trim().toLowerCase();
    if (!q) return all;
    return all.filter(
      (w) => w.name.toLowerCase().includes(q) || String(w.wardnum).includes(q)
    );
  }, [bundle, wardSearch]);

  if (error) {
    return (
      <div style={{ padding: 32, maxWidth: 680, margin: "40px auto", background: "#fff", border: "1px solid #fca5a5", borderRadius: 8 }}>
        <h2 style={{ marginTop: 0, color: "#b91c1c" }}>HeatEquity Real-Data Error</h2>
        <p style={{ color: "#0f172a" }}>{error}</p>
        <p style={{ fontSize: 13, color: "#475569" }}>
          Ensure the FastAPI backend is running and reachable at{" "}
          <code>{apiUrl("/api/health") || "http://127.0.0.1:8000/api/health"}</code>.
        </p>
      </div>
    );
  }

  if (processingFirstScene) {
    return (
      <div style={{ padding: 36, maxWidth: 620, margin: "48px auto", background: "#fff", border: "1px solid #bae6fd", borderRadius: 10, textAlign: "center" }}>
        <h2 style={{ marginTop: 0, color: "#0369a1" }}>Preparing Pune Satellite Heat Map</h2>
        <p style={{ color: "#0f172a", lineHeight: 1.5 }}>
          The backend is currently acquiring, cloud-masking, and independently verifying the newest USGS Landsat 8/9 scene for Pune.
        </p>
        <p style={{ fontSize: 13, color: "#475569", marginBottom: 0 }}>
          First-boot processing takes ~1–3 minutes. This page will load automatically as soon as verification completes.
        </p>
      </div>
    );
  }

  if (!bundle) {
    return (
      <div style={{ padding: 48, textAlign: "center", color: "#475569" }}>
        Loading verified Landsat Land Surface Temperature scene for Pune...
      </div>
    );
  }

  const meta = bundle.metadata;
  const stats = bundle.stats;
  const ver = bundle.verification;
  const lstAll = stats.lst_all_pune_c;
  const lstLand = stats.lst_land_only_c;
  const cov = stats.coverage;

  return (
    <div className="app-shell">
      <header className="top-header">
        <div className="brand-block">
          <h1>
            HeatEquity · Pune Satellite Heat Map
            <span className="brand-badge">Verified Landsat LST</span>
          </h1>
          <p>Closing the Gap Between Measured Surface Heat and Lived Heat in Pune (PMC)</p>
        </div>

        <div className="header-meta">
          <select
            className="season-select"
            value={selectedSceneId || ""}
            onChange={(e) => handleSelectScene(e.target.value)}
            title="Select stored verified Landsat scene date"
          >
            {scenesList.map((s) => (
              <option key={s.scene_id} value={s.scene_id}>
                {s.acquisition_datetime_ist} · {s.platform.toUpperCase()}
                {s.scene_id === latestSceneId ? " (Latest)" : ""}
              </option>
            ))}
          </select>

          <button
            type="button"
            className="check-btn"
            onClick={handleCheckUpdate}
            disabled={checkingUpdate}
          >
            {checkingUpdate ? "Checking STAC..." : "Check for new scene"}
          </button>
        </div>
      </header>

      {updateStatus?.update_failed && (
        <div className="update-error-strip">
          <span>
            <strong>Update failed:</strong> {updateStatus.update_error || "Could not verify or acquire newer scene."} Keeping previous verified scene ({latestSceneId}).
          </span>
        </div>
      )}

      {newSceneBanner && (
        <div
          className="caveat-strip"
          style={{
            background: "#dcfce7",
            borderColor: "#86efac",
            color: "#166534",
            justifyContent: "space-between",
          }}
        >
          <span>
            <strong>{newSceneBanner}</strong>
          </span>
          <button
            type="button"
            onClick={() => setNewSceneBanner(null)}
            style={{
              border: "none",
              background: "transparent",
              color: "#166534",
              fontWeight: 700,
              cursor: "pointer",
            }}
          >
            Dismiss
          </button>
        </div>
      )}

      {checkNotice && !updateStatus?.update_failed && (
        <div className="caveat-strip" style={{ background: "#f0f9ff", borderColor: "#bae6fd", color: "#0c4a6e" }}>
          <span>{checkNotice}</span>
        </div>
      )}

      <div className="caveat-strip">
        <strong>Scientific Note:</strong>
        <span>
          Surface temperature at satellite pass time, not air or felt temperature. ({meta.acquisition_datetime_ist}, {meta.platform?.toUpperCase()}).
        </span>
      </div>

      <main className="workspace">
        <PuneHeatMap
          sceneId={bundle.scene_id}
          metadata={meta}
          verification={ver}
          overlayManifest={bundle.overlay_manifest}
          wardsGeoJson={wardsGeoJson}
          boundaryGeoJson={boundaryGeoJson}
          gridState={gridState}
          focusedWardNum={focusedWardNum}
          onSelectWard={setFocusedWardNum}
        />

        <aside className="sidebar">
          <nav className="tab-bar">
            {[
              ["provenance", "Data Provenance"],
              ["overview", "LST & Stats"],
              ["wards", `PMC Wards (${stats.wards_summary.total_wards})`],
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
            {activeTab === "provenance" && (
              <>
                <div className="panel-card">
                  <div className="panel-title">
                    <span>Data Provenance</span>
                    <span className={`verdict-pill ${ver?.verdict === "MATCHES SOURCE" ? "verdict-pass" : "verdict-fail"}`}>
                      {ver?.verdict || "UNVERIFIED"}
                    </span>
                  </div>
                  <table className="data-table">
                    <tbody>
                      <tr>
                        <td><strong>Satellite</strong></td>
                        <td className="mono">{meta.platform?.toUpperCase()} (WRS {meta.wrs_path}/{meta.wrs_row})</td>
                      </tr>
                      <tr>
                        <td><strong>Scene ID</strong></td>
                        <td className="mono" style={{ fontSize: 11 }}>{meta.scene_id}</td>
                      </tr>
                      <tr>
                        <td><strong>Acquisition (IST)</strong></td>
                        <td className="mono">{meta.acquisition_datetime_ist}</td>
                      </tr>
                      <tr>
                        <td><strong>Band</strong></td>
                        <td className="mono">{meta.band}</td>
                      </tr>
                      <tr>
                        <td><strong>Formula</strong></td>
                        <td className="mono" style={{ fontSize: 11 }}>{meta.formula}</td>
                      </tr>
                      <tr>
                        <td><strong>Cloud-masked %</strong></td>
                        <td className="mono">{meta.cloud_masked_pct}% (Valid in PMC: {meta.valid_pixel_pct}%)</td>
                      </tr>
                      <tr>
                        <td><strong>Accuracy</strong></td>
                        <td>
                          {meta.accuracy_note}
                          {meta.st_uncertainty_mean_c != null && (
                            <span className="mono"> (Scene ST_QA mean: ±{meta.st_uncertainty_mean_c}°C)</span>
                          )}
                        </td>
                      </tr>
                      <tr>
                        <td><strong>Last Checked</strong></td>
                        <td className="mono">{updateStatus?.last_checked_ist || "—"}</td>
                      </tr>
                      <tr>
                        <td><strong>Next Scheduled Check</strong></td>
                        <td className="mono">
                          {updateStatus?.next_scheduled_check_ist || "—"}
                          {updateStatus?.check_interval_hours != null && (
                            <span style={{ color: "var(--text-subtle)", fontSize: 10.5 }}>
                              {" "}
                              (every {updateStatus.check_interval_hours}h
                              {updateStatus.in_expected_pass_window ? " · expected-pass window" : ""})
                            </span>
                          )}
                        </td>
                      </tr>
                      <tr>
                        <td><strong>Expected Next Pass</strong></td>
                        <td className="mono">{meta.next_expected_pass_ist} (~8 days after latest)</td>
                      </tr>
                      <tr>
                        <td><strong>Raster SHA-256</strong></td>
                        <td className="mono" style={{ fontSize: 10.5, wordBreak: "break-all" }}>{meta.sha256}</td>
                      </tr>
                      <tr>
                        <td><strong>Verification Report</strong></td>
                        <td>
                          <a
                            href={apiUrl(bundle.urls.verification_report)}
                            target="_blank"
                            rel="noreferrer"
                            style={{ color: "var(--accent)", fontWeight: 600 }}
                          >
                            View verification_report.json ({ver?.verdict || "N/A"})
                          </a>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>

                {ver && (
                  <div className="panel-card">
                    <div className="panel-title">
                      <span>Independent Verification Summary</span>
                      <span className="mono" style={{ fontSize: 11, color: "var(--text-subtle)" }}>
                        Max diff: {Math.max(ver.max_point_difference_c, ver.max_summary_difference_c).toFixed(5)} °C
                      </span>
                    </div>
                    <p className="panel-sub">
                      Independently re-downloaded raw USGS COG from Planetary Computer STAC and verified 10 Pune landmarks + city mean/min/max within &lt; 0.1 °C.
                    </p>
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Point</th>
                          <th>Raw DN</th>
                          <th>Source °C</th>
                          <th>App °C</th>
                          <th>Diff</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ver.points.map((pt) => (
                          <tr key={pt.name}>
                            <td>{pt.name}</td>
                            <td className="mono">{pt.raw_dn}</td>
                            <td className="mono">{pt.recomputed_c != null ? pt.recomputed_c.toFixed(2) : "MASKED"}</td>
                            <td className="mono">{pt.app_value_c != null ? pt.app_value_c.toFixed(2) : "MASKED"}</td>
                            <td className="mono">{pt.difference_c.toFixed(4)}°</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}

            {activeTab === "overview" && (
              <>
                <div className="kpi-grid">
                  <div className="kpi-card">
                    <div className="kpi-label">Mean Surface LST</div>
                    <div className="kpi-value" style={{ color: "var(--hot)" }}>
                      {lstAll.mean.toFixed(2)} °C
                    </div>
                    <div className="kpi-sub">
                      Land-only: <strong className="mono">{lstLand.mean.toFixed(2)} °C</strong> (±{lstLand.std.toFixed(2)}°C)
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
                    <div className="kpi-label">Valid PMC Coverage</div>
                    <div className="kpi-value">{cov.valid_pixel_pct}%</div>
                    <div className="kpi-sub">
                      {cov.valid_pixels.toLocaleString()} px · Cloud-masked: {cov.cloud_masked_pct}%
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Hotspots (+1σ)</div>
                    <div className="kpi-value">{stats.thermal_zones.hotspot_area_km2} km²</div>
                    <div className="kpi-sub">
                      ≥ {stats.thermal_zones.hotspot_threshold_c}°C ({stats.thermal_zones.hotspot_pct_of_land}% of land)
                    </div>
                  </div>
                </div>

                <div className="panel-card">
                  <div className="panel-title">
                    <span>LST Distribution (This Raster)</span>
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-subtle)" }}>
                      n = {lstAll.count.toLocaleString()}
                    </span>
                  </div>
                  <LstHistogramChart
                    histogram={stats.lst_histogram}
                    meanC={lstLand.mean}
                    hotspotC={stats.thermal_zones.hotspot_threshold_c}
                    coolspotC={stats.thermal_zones.coolspot_threshold_c}
                  />
                </div>

                <div className="panel-card">
                  <div className="panel-title">Land-Cover Thermal Contrast (Same Scene SR)</div>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Surface Class</th>
                        <th>Share</th>
                        <th>Mean LST</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr>
                        <td>Dense Vegetation (NDVI ≥ 0.40)</td>
                        <td className="mono">{stats.land_cover_contrast.dense_veg_ndvi_gte_0_4_pct}%</td>
                        <td className="mono tag-cool">
                          {stats.land_cover_contrast.mean_lst_dense_veg_c ?? "—"} °C
                        </td>
                      </tr>
                      <tr>
                        <td>Sparse / Built-Up (NDVI &lt; 0.20)</td>
                        <td className="mono">{stats.land_cover_contrast.sparse_builtup_ndvi_lt_0_2_pct}%</td>
                        <td className="mono tag-hot">
                          {stats.land_cover_contrast.mean_lst_sparse_builtup_c ?? "—"} °C
                        </td>
                      </tr>
                      <tr>
                        <td>Built-Up (NDBI &gt; 0)</td>
                        <td className="mono">{stats.land_cover_contrast.builtup_ndbi_gt_0_pct}%</td>
                        <td className="mono tag-hot">
                          {stats.land_cover_contrast.mean_lst_builtup_c ?? "—"} °C
                        </td>
                      </tr>
                      <tr>
                        <td>Non-Built-Up (NDBI ≤ 0)</td>
                        <td className="mono">
                          {(100 - stats.land_cover_contrast.builtup_ndbi_gt_0_pct).toFixed(2)}%
                        </td>
                        <td className="mono tag-cool">
                          {stats.land_cover_contrast.mean_lst_non_builtup_c ?? "—"} °C
                        </td>
                      </tr>
                    </tbody>
                  </table>
                  <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 8 }}>
                    Pearson correlations: r(LST, NDVI) = <strong className="mono">{stats.correlations.lst_vs_ndvi.pearson_r}</strong> · r(LST, NDBI) = <strong className="mono">{stats.correlations.lst_vs_ndbi.pearson_r}</strong>
                  </div>
                </div>
              </>
            )}

            {activeTab === "wards" && (
              <div className="panel-card">
                <div className="panel-title">
                  <span>PMC Ward Heat Ranking</span>
                  <span style={{ fontSize: 11, color: "var(--text-subtle)" }}>Click row to zoom</span>
                </div>
                <input
                  type="text"
                  className="search-input"
                  placeholder="Search Pune ward or locality..."
                  value={wardSearch}
                  onChange={(e) => setWardSearch(e.target.value)}
                />
                <div style={{ maxHeight: 540, overflowY: "auto" }}>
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
          </div>
        </aside>
      </main>
    </div>
  );
}
