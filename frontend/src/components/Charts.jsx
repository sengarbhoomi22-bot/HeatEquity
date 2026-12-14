import React from "react";

export function LstHistogramChart({ histogram, meanC, hotspotC, coolspotC }) {
  if (!histogram || histogram.length === 0) return null;
  const w = 420;
  const h = 165;
  const pad = { top: 14, right: 14, bottom: 28, left: 34 };
  const plotW = w - pad.left - pad.right;
  const plotH = h - pad.top - pad.bottom;

  const maxPct = Math.max(...histogram.map((d) => d.pct), 1);
  const minX = histogram[0].bin_start_c;
  const maxX = histogram[histogram.length - 1].bin_end_c;
  const xPos = (val) => pad.left + ((val - minX) / Math.max(maxX - minX, 0.1)) * plotW;

  return (
    <svg viewBox={`0 0 ${w} ${h}`} style={{ width: "100%", height: "auto", display: "block" }}>
      <line x1={pad.left} y1={pad.top + plotH} x2={w - pad.right} y2={pad.top + plotH} stroke="#cbd5e1" />
      <line x1={pad.left} y1={pad.top} x2={pad.left} y2={pad.top + plotH} stroke="#cbd5e1" />

      {histogram.map((bin, i) => {
        const x1 = xPos(bin.bin_start_c);
        const x2 = xPos(bin.bin_end_c);
        const barH = (bin.pct / maxPct) * plotH;
        const barColor =
          bin.bin_mid_c >= hotspotC
            ? "#dc2626"
            : bin.bin_mid_c <= coolspotC
            ? "#0284c7"
            : "#ea580c";
        return (
          <rect
            key={i}
            x={x1 + 0.5}
            y={pad.top + plotH - barH}
            width={Math.max(1, x2 - x1 - 1)}
            height={barH}
            fill={barColor}
            opacity="0.86"
          >
            <title>
              {`${bin.bin_start_c.toFixed(1)}–${bin.bin_end_c.toFixed(1)}°C: ${bin.pct}% (${bin.count.toLocaleString()} px)`}
            </title>
          </rect>
        );
      })}

      {[
        { val: coolspotC, color: "#0284c7", label: `-1σ (${coolspotC.toFixed(1)}°)` },
        { val: meanC, color: "#0f172a", label: `Mean (${meanC.toFixed(1)}°)` },
        { val: hotspotC, color: "#b91c1c", label: `+1σ (${hotspotC.toFixed(1)}°)` },
      ].map((m, idx) => {
        const x = xPos(m.val);
        if (x < pad.left || x > w - pad.right) return null;
        return (
          <g key={idx}>
            <line
              x1={x}
              y1={pad.top}
              x2={x}
              y2={pad.top + plotH}
              stroke={m.color}
              strokeWidth="1.4"
              strokeDasharray={idx === 1 ? "none" : "3,2"}
            />
          </g>
        );
      })}

      {[minX, (minX + maxX) / 2, maxX].map((t, i) => (
        <text
          key={i}
          x={xPos(t)}
          y={h - 8}
          fontSize="10"
          fill="#64748b"
          textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"}
          fontFamily="var(--mono)"
        >
          {t.toFixed(1)}°C
        </text>
      ))}
      <text x={pad.left - 4} y={pad.top + 8} fontSize="9.5" fill="#64748b" textAnchor="end" fontFamily="var(--mono)">
        {maxPct.toFixed(0)}%
      </text>
    </svg>
  );
}

export function DecileProfileChart({ data, xLabel, color }) {
  if (!data || data.length === 0) return null;
  const w = 420;
  const h = 175;
  const pad = { top: 16, right: 16, bottom: 30, left: 40 };
  const plotW = w - pad.left - pad.right;
  const plotH = h - pad.top - pad.bottom;

  const xs = data.map((d) => d.x_mean);
  const ys = data.map((d) => d.lst_mean_c);
  const p10s = data.map((d) => d.lst_p10_c);
  const p90s = data.map((d) => d.lst_p90_c);

  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const minY = Math.floor(Math.min(...p10s) - 1);
  const maxY = Math.ceil(Math.max(...p90s) + 1);

  const sx = (v) => pad.left + ((v - minX) / Math.max(maxX - minX, 1e-4)) * plotW;
  const sy = (v) => pad.top + plotH - ((v - minY) / Math.max(maxY - minY, 1)) * plotH;

  const meanPath = data
    .map((d, i) => `${i === 0 ? "M" : "L"}${sx(d.x_mean).toFixed(1)},${sy(d.lst_mean_c).toFixed(1)}`)
    .join(" ");

  const bandPoints = [
    ...data.map((d) => `${sx(d.x_mean).toFixed(1)},${sy(d.lst_p90_c).toFixed(1)}`),
    ...[...data].reverse().map((d) => `${sx(d.x_mean).toFixed(1)},${sy(d.lst_p10_c).toFixed(1)}`),
  ].join(" ");

  return (
    <svg viewBox={`0 0 ${w} ${h}`} style={{ width: "100%", height: "auto", display: "block" }}>
      <line x1={pad.left} y1={pad.top + plotH} x2={w - pad.right} y2={pad.top + plotH} stroke="#cbd5e1" />
      <line x1={pad.left} y1={pad.top} x2={pad.left} y2={pad.top + plotH} stroke="#cbd5e1" />

      <polygon points={bandPoints} fill={color} opacity="0.14" />
      <path d={meanPath} fill="none" stroke={color} strokeWidth="2.2" />

      {data.map((d, i) => (
        <circle key={i} cx={sx(d.x_mean)} cy={sy(d.lst_mean_c)} r="3.4" fill={color}>
          <title>
            {`${xLabel} ${d.x_mean.toFixed(2)}: Mean LST ${d.lst_mean_c.toFixed(1)}°C (P10–P90: ${d.lst_p10_c.toFixed(1)}–${d.lst_p90_c.toFixed(1)}°C)`}
          </title>
        </circle>
      ))}

      {[minY, Math.round((minY + maxY) / 2), maxY].map((yv, idx) => (
        <text
          key={idx}
          x={pad.left - 5}
          y={sy(yv) + 3}
          fontSize="9.5"
          fill="#64748b"
          textAnchor="end"
          fontFamily="var(--mono)"
        >
          {yv}°
        </text>
      ))}

      {[minX, (minX + maxX) / 2, maxX].map((xv, idx) => (
        <text
          key={idx}
          x={sx(xv)}
          y={h - 9}
          fontSize="9.5"
          fill="#64748b"
          textAnchor={idx === 0 ? "start" : idx === 2 ? "end" : "middle"}
          fontFamily="var(--mono)"
        >
          {xv.toFixed(2)}
        </text>
      ))}
      <text x={w / 2} y={h - 1} fontSize="10" fill="#475569" textAnchor="middle">
        {xLabel} (P10–P90 shaded, mean line)
      </text>
    </svg>
  );
}
