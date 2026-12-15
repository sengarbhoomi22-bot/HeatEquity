import React, { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import { apiUrl } from "../utils/api.js";
import { sampleInspectGrid } from "../utils/gridInspector.js";

const BASEMAPS = {
  osm: {
    label: "OpenStreetMap",
    url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution: "&copy; OpenStreetMap contributors",
  },
  satellite: {
    label: "Satellite (Esri)",
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution: "Tiles &copy; Esri",
  },
};

const COLORMAPS = {
  inferno:
    "linear-gradient(90deg, #000004 0%, #420a68 25%, #932667 50%, #dd513a 75%, #fca50a 90%, #fcffa4 100%)",
  YlGn:
    "linear-gradient(90deg, #ffffe5 0%, #d9f0a3 35%, #78c679 68%, #238443 90%, #004529 100%)",
  RdYlBu_r:
    "linear-gradient(90deg, #313695 0%, #74add1 25%, #ffffbf 50%, #f46d43 75%, #a50026 100%)",
};

function interpretPixel(sample) {
  if (!sample || sample.lst_c == null) return "Outside Pune / Cloud-masked";
  if (sample.ndvi != null && sample.ndvi >= 0.4) return "Dense Vegetation / Canopy";
  if (sample.ndbi != null && sample.ndbi > 0.05) return "Built-Up / Impervious";
  if (sample.ndvi != null && sample.ndvi < 0.0) return "Water / Moist Surface";
  return "Mixed Urban / Semi-Vegetated";
}

export default function PuneHeatMap({
  sceneId,
  metadata,
  verification,
  overlayManifest,
  wardsGeoJson,
  boundaryGeoJson,
  gridState,
  focusedWardNum,
  onSelectWard,
}) {
  const mapContainerRef = useRef(null);
  const mapRef = useRef(null);
  const baseLayerRef = useRef(null);
  const imageLayerRef = useRef(null);
  const boundaryLayerRef = useRef(null);
  const wardsLayerRef = useRef(null);
  const pinMarkerRef = useRef(null);

  const [activeLayer, setActiveLayer] = useState("lst");
  const [basemap, setBasemap] = useState("osm");
  const [opacity, setOpacity] = useState(0.82);
  const [showWards, setShowWards] = useState(true);
  const [hoverPixel, setHoverPixel] = useState(null);
  const [pinnedPixel, setPinnedPixel] = useState(null);

  const layerConfig = useMemo(() => {
    if (!overlayManifest?.layers) return null;
    return overlayManifest.layers[activeLayer] || overlayManifest.layers.lst;
  }, [overlayManifest, activeLayer]);

  useEffect(() => {
    if (!mapContainerRef.current || mapRef.current) return;
    const map = L.map(mapContainerRef.current, {
      center: [18.515, 73.865],
      zoom: 11,
      zoomControl: true,
    });
    const tile = L.tileLayer(BASEMAPS.osm.url, {
      attribution: BASEMAPS.osm.attribution,
      maxZoom: 19,
    }).addTo(map);
    baseLayerRef.current = tile;
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (baseLayerRef.current) {
      map.removeLayer(baseLayerRef.current);
    }
    const cfg = BASEMAPS[basemap];
    baseLayerRef.current = L.tileLayer(cfg.url, {
      attribution: cfg.attribution,
      maxZoom: 19,
    }).addTo(map);
    baseLayerRef.current.bringToBack();
  }, [basemap]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !overlayManifest || !layerConfig) return;
    if (imageLayerRef.current) {
      map.removeLayer(imageLayerRef.current);
    }
    const bounds = overlayManifest.bounds_leaflet;
    const overlay = L.imageOverlay(apiUrl(layerConfig.url), bounds, {
      opacity,
      interactive: false,
    }).addTo(map);
    imageLayerRef.current = overlay;

    if (!map._heatequityFitDone) {
      map.fitBounds(bounds, { padding: [18, 18] });
      map._heatequityFitDone = true;
    }
  }, [overlayManifest, layerConfig]);

  useEffect(() => {
    if (imageLayerRef.current) {
      imageLayerRef.current.setOpacity(opacity);
    }
  }, [opacity]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !boundaryGeoJson) return;
    if (boundaryLayerRef.current) {
      map.removeLayer(boundaryLayerRef.current);
    }
    boundaryLayerRef.current = L.geoJSON(boundaryGeoJson, {
      style: {
        color: "#0f172a",
        weight: 2.2,
        fillOpacity: 0,
        dashArray: "4,3",
      },
      interactive: false,
    }).addTo(map);
  }, [boundaryGeoJson]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (wardsLayerRef.current) {
      map.removeLayer(wardsLayerRef.current);
      wardsLayerRef.current = null;
    }
    if (!showWards || !wardsGeoJson) return;

    wardsLayerRef.current = L.geoJSON(wardsGeoJson, {
      style: (feature) => {
        const isFocused = feature?.properties?.wardnum === focusedWardNum;
        return {
          color: isFocused ? "#0f172a" : "#334155",
          weight: isFocused ? 2.6 : 0.9,
          opacity: isFocused ? 1 : 0.65,
          fillColor: "#ffffff",
          fillOpacity: isFocused ? 0.08 : 0.0,
        };
      },
      onEachFeature: (feature, layer) => {
        const p = feature.properties || {};
        const anomalySign = p.anomaly_vs_city_c >= 0 ? "+" : "";
        layer.bindTooltip(
          `<strong>#${p.wardnum} ${p.name}</strong><br/>Mean LST: <b>${p.mean_lst_c}°C</b> (${anomalySign}${p.anomaly_vs_city_c}°C vs city)<br/>NDVI: ${p.mean_ndvi ?? "—"} | NDBI: ${p.mean_ndbi ?? "—"}`,
          { sticky: true }
        );
        layer.on("click", () => {
          if (onSelectWard && p.wardnum != null) {
            onSelectWard(p.wardnum);
          }
        });
      },
    }).addTo(map);
  }, [wardsGeoJson, showWards, focusedWardNum, onSelectWard]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !wardsLayerRef.current || focusedWardNum == null) return;
    wardsLayerRef.current.eachLayer((layer) => {
      if (layer.feature?.properties?.wardnum === focusedWardNum) {
        map.fitBounds(layer.getBounds(), { padding: [50, 50], maxZoom: 14 });
      }
    });
  }, [focusedWardNum]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    const handleMove = (e) => {
      if (!gridState) return;
      const sample = sampleInspectGrid(gridState, e.latlng.lat, e.latlng.lng);
      setHoverPixel(sample);
    };

    const handleClick = async (e) => {
      if (!sceneId) return;
      try {
        const r = await fetch(
          apiUrl(`/api/inspect?scene_id=${encodeURIComponent(sceneId)}&lat=${e.latlng.lat}&lon=${e.latlng.lng}`)
        );
        if (!r.ok) return;
        const exact = await r.json();
        if (exact && exact.lst_c != null) {
          setPinnedPixel({ ...exact, exact_30m: true });
          if (pinMarkerRef.current) {
            pinMarkerRef.current.setLatLng(e.latlng);
          } else {
            pinMarkerRef.current = L.circleMarker(e.latlng, {
              radius: 6,
              color: "#ffffff",
              weight: 2,
              fillColor: "#0f172a",
              fillOpacity: 1,
            }).addTo(map);
          }
        }
      } catch {
        // Fallback to grid sample if request interrupted
        if (gridState) {
          const sample = sampleInspectGrid(gridState, e.latlng.lat, e.latlng.lng);
          if (sample && sample.lst_c != null) setPinnedPixel(sample);
        }
      }
    };

    map.on("mousemove", handleMove);
    map.on("click", handleClick);
    return () => {
      map.off("mousemove", handleMove);
      map.off("click", handleClick);
    };
  }, [gridState, sceneId]);

  const activeSample = hoverPixel?.lst_c != null ? hoverPixel : pinnedPixel;
  const availableLayers = overlayManifest?.layers ? Object.entries(overlayManifest.layers) : [];

  return (
    <div className="map-pane">
      <div ref={mapContainerRef} style={{ width: "100%", height: "100%" }} />

      {/* Always-visible scene date & verification badge on map */}
      {metadata && (
        <div className="map-date-badge">
          <div style={{ fontWeight: 700, color: "var(--text)" }}>
            {metadata.platform?.toUpperCase()} · {metadata.acquisition_datetime_ist}
          </div>
          <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 2 }}>
            {metadata.scene_id} ·{" "}
            <span
              style={{
                color: verification?.verdict === "MATCHES SOURCE" ? "#15803d" : "#b91c1c",
                fontWeight: 700,
              }}
            >
              {verification?.verdict || "UNVERIFIED"}
            </span>
          </div>
        </div>
      )}

      {/* Layer & Basemap Controls */}
      <div className="map-controls-card">
        <div className="controls-title">Satellite Raster Layer</div>
        <div className="layer-btn-grid">
          {availableLayers.map(([key, cfg]) => {
            const shortNames = {
              lst: "LST (°C)",
              ndvi: "NDVI (Veg)",
              ndbi: "NDBI (Built)",
              hotspots: "Hotspots ±1σ",
            };
            return (
              <button
                key={key}
                type="button"
                className={`layer-btn ${activeLayer === key ? "active" : ""}`}
                onClick={() => setActiveLayer(key)}
                title={cfg.label}
              >
                {shortNames[key] || key}
              </button>
            );
          })}
        </div>

        <div className="control-row">
          <span>Overlay opacity</span>
          <input
            type="range"
            min="0.15"
            max="1"
            step="0.05"
            value={opacity}
            onChange={(e) => setOpacity(parseFloat(e.target.value))}
          />
          <span className="mono">{Math.round(opacity * 100)}%</span>
        </div>

        <div className="control-row">
          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={showWards}
              onChange={(e) => setShowWards(e.target.checked)}
            />
            PMC Wards (58)
          </label>
          <select
            className="season-select"
            style={{ padding: "3px 6px", fontSize: 11 }}
            value={basemap}
            onChange={(e) => setBasemap(e.target.value)}
          >
            {Object.entries(BASEMAPS).map(([k, v]) => (
              <option key={k} value={k}>
                {v.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Dynamic Colorbar Legend */}
      {layerConfig && (
        <div className="legend-card">
          <div className="controls-title" style={{ marginBottom: 2 }}>
            {layerConfig.label}
          </div>
          {activeLayer === "hotspots" ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 6, fontSize: 11.5 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ width: 14, height: 14, background: "#dc2626", borderRadius: 3, display: "inline-block" }} />
                <span>Hotspot (≥ {layerConfig.hotspot_threshold_c}°C, Mean + 1σ)</span>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ width: 14, height: 14, background: "#0ea5e9", borderRadius: 3, display: "inline-block" }} />
                <span>Coolspot (≤ {layerConfig.coolspot_threshold_c}°C, Mean − 1σ)</span>
              </div>
            </div>
          ) : (
            <>
              <div
                className="legend-bar"
                style={{ background: COLORMAPS[layerConfig.colormap] || COLORMAPS.inferno }}
              />
              <div className="legend-ticks">
                <span>
                  {layerConfig.vmin}
                  {layerConfig.unit === "°C" ? "°C" : ""}
                </span>
                <span>
                  {((layerConfig.vmin + layerConfig.vmax) / 2).toFixed(1)}
                  {layerConfig.unit === "°C" ? "°C" : ""}
                </span>
                <span>
                  {layerConfig.vmax}
                  {layerConfig.unit === "°C" ? "°C" : ""}
                </span>
              </div>
            </>
          )}
        </div>
      )}

      {/* Pixel Inspector: LST in °C + Raw DN + NDVI + NDBI */}
      <div className="inspector-card">
        <div className="controls-title" style={{ display: "flex", justifyContent: "space-between", marginBottom: 3 }}>
          <span>Pixel Inspector {activeSample?.exact_30m ? "(30m Exact)" : ""}</span>
          {pinnedPixel && (
            <button
              type="button"
              onClick={() => {
                setPinnedPixel(null);
                if (pinMarkerRef.current && mapRef.current) {
                  mapRef.current.removeLayer(pinMarkerRef.current);
                  pinMarkerRef.current = null;
                }
              }}
              style={{
                border: "none",
                background: "transparent",
                color: "var(--accent)",
                fontSize: 10.5,
                cursor: "pointer",
                padding: 0,
              }}
            >
              Clear pin
            </button>
          )}
        </div>
        {activeSample && activeSample.lst_c != null ? (
          <>
            <div className="mono" style={{ fontSize: 10.5, color: "var(--text-subtle)" }}>
              {activeSample.lat.toFixed(5)}°N, {activeSample.lon.toFixed(5)}°E
            </div>
            <div className="inspector-grid">
              <div className="inspector-metric">
                <div className="lbl">Surface LST</div>
                <div className="val" style={{ color: "var(--hot)" }}>
                  {activeSample.lst_c.toFixed(2)} °C
                </div>
              </div>
              <div className="inspector-metric">
                <div className="lbl">Raw DN (ST_B10)</div>
                <div className="val">
                  {activeSample.raw_dn != null ? Math.round(activeSample.raw_dn) : "—"}
                </div>
              </div>
              <div className="inspector-metric">
                <div className="lbl">Landsat NDVI</div>
                <div className="val" style={{ color: "#15803d" }}>
                  {activeSample.ndvi != null ? activeSample.ndvi.toFixed(3) : "—"}
                </div>
              </div>
              <div className="inspector-metric">
                <div className="lbl">Landsat NDBI</div>
                <div className="val" style={{ color: "#0369a1" }}>
                  {activeSample.ndbi != null ? activeSample.ndbi.toFixed(3) : "—"}
                </div>
              </div>
            </div>
            <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 6 }}>
              {interpretPixel(activeSample)}
              {activeSample.st_uncertainty_c != null ? ` · ST_QA ±${activeSample.st_uncertainty_c.toFixed(2)}°C` : ""}
            </div>
          </>
        ) : (
          <div style={{ fontSize: 11.5, color: "var(--text-subtle)", padding: "6px 0" }}>
            Hover or click inside Pune boundary to inspect real LST (°C), raw DN, NDVI, and NDBI.
          </div>
        )}
      </div>
    </div>
  );
}
