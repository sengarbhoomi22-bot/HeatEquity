const EARTH_RADIUS_M = 6378137.0;
const DEG_TO_RAD = Math.PI / 180.0;

export function latLonTo3857(lat, lon) {
  const x = EARTH_RADIUS_M * (lon * DEG_TO_RAD);
  const clampedLat = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const y =
    EARTH_RADIUS_M * Math.log(Math.tan(Math.PI / 4.0 + (clampedLat * DEG_TO_RAD) / 2.0));
  return [x, y];
}

export function sampleInspectGrid(gridState, lat, lon) {
  if (!gridState || !gridState.buffer || !gridState.meta) return null;
  const { width, height, bounds_3857, nodata, bands } = gridState.meta;
  const [x0, y0, x1, y1] = bounds_3857;
  const [x, y] = latLonTo3857(lat, lon);

  if (x < x0 || x >= x1 || y <= y0 || y > y1) {
    return null;
  }

  const col = Math.floor(((x - x0) / (x1 - x0)) * width);
  const row = Math.floor(((y1 - y) / (y1 - y0)) * height);
  if (col < 0 || col >= width || row < 0 || row >= height) {
    return null;
  }

  const stride = width * height;
  const offset = row * width + col;
  const data = gridState.buffer;
  const result = { lat, lon };

  bands.forEach((b, idx) => {
    const raw = data[idx * stride + offset];
    result[b.key] = raw === nodata ? null : raw / b.scale;
  });
  return result;
}
