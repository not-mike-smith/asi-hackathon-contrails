'use strict';

// ── Constants ──────────────────────────────────────────────────────────────
const TILE_STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
const TRAIL_SECONDS = 180;

// ── Plane icon (canvas-drawn, north-pointing silhouette) ───────────────────
function buildPlaneIcon() {
  const c = Object.assign(document.createElement('canvas'), { width: 32, height: 32 });
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.beginPath();
  ctx.moveTo(16, 2);    // nose
  ctx.lineTo(28, 20);   // right wingtip
  ctx.lineTo(20, 17);   // right wing root
  ctx.lineTo(20, 28);   // right tail tip
  ctx.lineTo(16, 25);   // tail centre
  ctx.lineTo(12, 28);   // left tail tip
  ctx.lineTo(12, 17);   // left wing root
  ctx.lineTo(4, 20);    // left wingtip
  ctx.closePath();
  ctx.fill();
  return { url: c.toDataURL(), width: 32, height: 32, anchorX: 16, anchorY: 16 };
}
const PLANE_ICON = buildPlaneIcon();

// ── State ──────────────────────────────────────────────────────────────────
let tripsData = [];
let duration = 0;
let windowStart = null;
let currentTime = 0;
let playing = false;
let speedMultiplier = 60;
let lastTs = null;
let rafId = null;

let airportData = [];
let showAirports = true;
let globalFuturePaths = false;
let pinnedFlights = new Set();   // Set of trip indices

let stormMode = false;
let stormCenter = null;
let storms = [];
let dragging = false;

// ── Map init ───────────────────────────────────────────────────────────────
const map = new maplibregl.Map({
  container: 'map',
  style: TILE_STYLE,
  center: [-98, 38],
  zoom: 4,
  antialias: true,
});

// ── deck.gl layers ─────────────────────────────────────────────────────────
let tripsLayer, futurePathLayer, airportDotLayer, airportLabelLayer, planeLayer, stormLayer;

map.on('load', () => {
  tripsLayer = new deck.MapboxLayer({
    id: 'flights-trips',
    type: deck.TripsLayer,
    data: [],
    getPath: d => d.path,
    getTimestamps: d => d.timestamps,
    getColor: [0, 212, 255],
    opacity: 0.85,
    widthMinPixels: 2,
    rounded: true,
    trailLength: TRAIL_SECONDS,
    currentTime: 0,
  });

  futurePathLayer = new deck.MapboxLayer({
    id: 'future-paths',
    type: deck.PathLayer,
    data: [],
    getPath: d => d.path,
    getColor: [255, 200, 50, 130],
    widthMinPixels: 1,
    getWidth: 2,
  });

  airportDotLayer = new deck.MapboxLayer({
    id: 'airport-dots',
    type: deck.ScatterplotLayer,
    data: [],
    getPosition: d => [d.lon, d.lat],
    getFillColor: [255, 200, 0, 200],
    getLineColor: [255, 220, 80, 255],
    stroked: true,
    lineWidthMinPixels: 1,
    getRadius: 4000,
    radiusUnits: 'meters',
    visible: showAirports,
  });

  airportLabelLayer = new deck.MapboxLayer({
    id: 'airport-labels',
    type: deck.TextLayer,
    data: [],
    getPosition: d => [d.lon, d.lat],
    getText: d => d.icao,
    getSize: 11,
    getColor: [255, 220, 80, 255],
    getPixelOffset: [0, -16],
    fontFamily: 'monospace',
    fontWeight: 'bold',
    visible: showAirports,
  });

  planeLayer = new deck.MapboxLayer({
    id: 'planes',
    type: deck.IconLayer,
    data: [],
    getIcon: () => PLANE_ICON,
    getPosition: d => [d.lon, d.lat],
    getAngle: d => -d.bearing,   // deck.gl CCW; negate compass bearing (CW)
    getSize: 20,
    sizeMinPixels: 3,
    sizeMaxPixels: 20,
    pickable: true,
    onClick: ({ object }) => { if (object) togglePinnedFlight(object.tripIndex); },
  });

  stormLayer = new deck.MapboxLayer({
    id: 'storms',
    type: deck.ScatterplotLayer,
    data: [],
    getPosition: d => [d.lon, d.lat],
    getRadius: d => d.radius,
    getFillColor: [255, 80, 0, 55],
    getLineColor: [255, 80, 0, 220],
    stroked: true,
    lineWidthMinPixels: 2,
    radiusUnits: 'meters',
  });

  // Layer order: bottom → top
  map.addLayer(tripsLayer);
  map.addLayer(futurePathLayer);
  map.addLayer(airportDotLayer);
  map.addLayer(airportLabelLayer);
  map.addLayer(planeLayer);
  map.addLayer(stormLayer);

  const canvas = map.getCanvas();
  canvas.addEventListener('mousedown', onMouseDown);
  canvas.addEventListener('mousemove', onMouseMove);
  canvas.addEventListener('mouseup', onMouseUp);

  fetchScenarios();
});

// ── Utilities ──────────────────────────────────────────────────────────────

// Clockwise compass bearing in degrees from point 1 → point 2
function compassBearing(lon1, lat1, lon2, lat2) {
  const toRad = x => x * Math.PI / 180;
  const dLon = toRad(lon2 - lon1);
  const lat1R = toRad(lat1), lat2R = toRad(lat2);
  const y = Math.sin(dLon) * Math.cos(lat2R);
  const x = Math.cos(lat1R) * Math.sin(lat2R) - Math.sin(lat1R) * Math.cos(lat2R) * Math.cos(dLon);
  return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
}

// Interpolate a trip at time t.
// Returns { lon, lat, segIdx } or null if not yet departed / already landed.
function interpolateFlight(trip, t) {
  const ts = trip.timestamps;
  if (t < ts[0] || t >= ts[ts.length - 1]) return null;
  // Binary search for the segment containing t
  let lo = 0, hi = ts.length - 2;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ts[mid] <= t) lo = mid; else hi = mid - 1;
  }
  const frac = (t - ts[lo]) / (ts[lo + 1] - ts[lo]);
  const p0 = trip.path[lo], p1 = trip.path[lo + 1];
  return {
    lon: p0[0] + frac * (p1[0] - p0[0]),
    lat: p0[1] + frac * (p1[1] - p0[1]),
    segIdx: lo,
  };
}

// Build activePlanes array for the IconLayer
function computeActivePlanes(t) {
  const planes = [];
  for (let i = 0; i < tripsData.length; i++) {
    const trip = tripsData[i];
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    const next = Math.min(pos.segIdx + 1, trip.path.length - 1);
    const bearing = compassBearing(
      trip.path[pos.segIdx][0], trip.path[pos.segIdx][1],
      trip.path[next][0], trip.path[next][1],
    );
    planes.push({ lon: pos.lon, lat: pos.lat, bearing, tripIndex: i });
  }
  return planes;
}

// Build future paths for the PathLayer
function computeFuturePaths(t) {
  if (!globalFuturePaths && pinnedFlights.size === 0) return [];
  const paths = [];
  for (let i = 0; i < tripsData.length; i++) {
    if (!globalFuturePaths && !pinnedFlights.has(i)) continue;
    const trip = tripsData[i];
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    const remaining = [[pos.lon, pos.lat], ...trip.path.slice(pos.segIdx + 1)];
    if (remaining.length >= 2) paths.push({ path: remaining });
  }
  return paths;
}

// ── Scenario loading ───────────────────────────────────────────────────────
async function fetchScenarios() {
  const res = await fetch('/api/scenarios');
  const json = await res.json();
  const sel = document.getElementById('scenario-select');
  json.scenarios.forEach(name => {
    const opt = document.createElement('option');
    opt.value = name;
    opt.textContent = name.replace('asked_at_', '').replace('T', ' ').replace(':00Z', ' UTC');
    sel.appendChild(opt);
  });
}

async function loadScenario(name) {
  setLoading(true);
  stopAnimation();
  pinnedFlights = new Set();

  const [tripsRes, airportsRes] = await Promise.all([
    fetch(`/api/scenarios/${encodeURIComponent(name)}/trips`),
    fetch(`/api/scenarios/${encodeURIComponent(name)}/airports`),
  ]);
  if (!tripsRes.ok) { setLoading(false); return; }

  const [tripsPayload, airportsPayload] = await Promise.all([
    tripsRes.json(),
    airportsRes.ok ? airportsRes.json() : Promise.resolve({ airports: [] }),
  ]);

  tripsData = tripsPayload.trips;
  duration = tripsPayload.duration_seconds;
  windowStart = tripsPayload.window_start;
  currentTime = 0;

  airportData = airportsPayload.airports || [];

  tripsLayer.setProps({ data: tripsData, currentTime: 0 });
  airportDotLayer.setProps({ data: airportData });
  airportLabelLayer.setProps({ data: airportData });
  planeLayer.setProps({ data: [] });
  futurePathLayer.setProps({ data: [] });

  document.getElementById('stat-flights').textContent = tripsData.length.toLocaleString();
  document.getElementById('stat-airports').textContent = airportData.length.toLocaleString();
  document.getElementById('stat-scenario').textContent =
    name.replace('asked_at_', '').replace('T', ' ').replace(':00Z', ' UTC');
  updateTimeDisplay();

  ['btn-play', 'btn-storm', 'btn-airports', 'btn-future'].forEach(id => {
    document.getElementById(id).disabled = false;
  });
  setLoading(false);
}

// ── Animation ──────────────────────────────────────────────────────────────
function tick(ts) {
  if (lastTs !== null) {
    const dt = ((ts - lastTs) / 1000) * speedMultiplier;
    currentTime = (currentTime + dt) % duration;

    const activePlanes = computeActivePlanes(currentTime);
    const futurePaths = computeFuturePaths(currentTime);

    tripsLayer.setProps({ currentTime });
    planeLayer.setProps({ data: activePlanes });
    futurePathLayer.setProps({ data: futurePaths });
    map.triggerRepaint();
    updateTimeDisplay();
    document.getElementById('stat-active').textContent = activePlanes.length.toLocaleString();
  }
  lastTs = ts;
  if (playing) rafId = requestAnimationFrame(tick);
}

function startAnimation() {
  playing = true;
  lastTs = null;
  document.getElementById('btn-play').textContent = 'Pause';
  document.getElementById('btn-play').classList.add('playing');
  rafId = requestAnimationFrame(tick);
}

function stopAnimation() {
  playing = false;
  if (rafId) { cancelAnimationFrame(rafId); rafId = null; }
  document.getElementById('btn-play').textContent = 'Play';
  document.getElementById('btn-play').classList.remove('playing');
}

function updateTimeDisplay() {
  if (!windowStart) return;
  const t0 = new Date(windowStart).getTime() / 1000;
  const d = new Date((t0 + currentTime) * 1000);
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const mm = String(d.getUTCMinutes()).padStart(2, '0');
  document.getElementById('time-display').textContent = `${hh}:${mm} UTC`;
}

// ── Future path toggle ─────────────────────────────────────────────────────
function togglePinnedFlight(tripIndex) {
  if (pinnedFlights.has(tripIndex)) pinnedFlights.delete(tripIndex);
  else pinnedFlights.add(tripIndex);
  // Rebuild immediately (even when paused)
  futurePathLayer.setProps({ data: computeFuturePaths(currentTime) });
  map.triggerRepaint();
}

// ── Storm drag-and-drop ────────────────────────────────────────────────────
function haversineMeters(lat1, lon1, lat2, lon2) {
  const R = 6_371_000;
  const toRad = x => x * Math.PI / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function unprojectEvent(e) {
  const canvas = map.getCanvas();
  const rect = canvas.getBoundingClientRect();
  return map.unproject([e.clientX - rect.left, e.clientY - rect.top]);
}

function onMouseDown(e) {
  if (!stormMode) return;
  e.preventDefault();
  e.stopPropagation();
  const ll = unprojectEvent(e);
  stormCenter = { lon: ll.lng, lat: ll.lat };
  dragging = true;
}

function onMouseMove(e) {
  if (!stormMode || !dragging || !stormCenter) return;
  const ll = unprojectEvent(e);
  const radius = haversineMeters(stormCenter.lat, stormCenter.lon, ll.lat, ll.lng);
  if (radius < 1000) return;
  const live = { lon: stormCenter.lon, lat: stormCenter.lat, radius, live: true };
  stormLayer.setProps({ data: [...storms.filter(s => !s.live), live] });
  map.triggerRepaint();
}

function onMouseUp(e) {
  if (!stormMode || !dragging) return;
  const ll = unprojectEvent(e);
  const radius = haversineMeters(stormCenter.lat, stormCenter.lon, ll.lat, ll.lng);
  if (radius >= 1000) {
    storms = [...storms.filter(s => !s.live), { lon: stormCenter.lon, lat: stormCenter.lat, radius }];
  } else {
    storms = storms.filter(s => !s.live);
  }
  stormLayer.setProps({ data: storms });
  map.triggerRepaint();
  stormCenter = null;
  dragging = false;
  document.getElementById('btn-clear').disabled = storms.length === 0;
}

// ── UI wiring ──────────────────────────────────────────────────────────────
document.getElementById('scenario-select').addEventListener('change', e => {
  if (e.target.value) loadScenario(e.target.value);
});

document.getElementById('btn-play').addEventListener('click', () => {
  if (playing) stopAnimation(); else startAnimation();
});

document.getElementById('speed-select').addEventListener('change', e => {
  speedMultiplier = Number(e.target.value);
});

document.getElementById('btn-storm').addEventListener('click', () => {
  stormMode = !stormMode;
  const btn = document.getElementById('btn-storm');
  btn.textContent = stormMode ? 'Storm ON' : 'Add Storm';
  btn.classList.toggle('active', stormMode);
  document.body.classList.toggle('storm-mode', stormMode);
  if (stormMode) {
    map.dragPan.disable();
    map.dragRotate.disable();
  } else {
    map.dragPan.enable();
    map.dragRotate.enable();
    dragging = false;
    stormCenter = null;
  }
});

document.getElementById('btn-clear').addEventListener('click', () => {
  storms = [];
  stormLayer.setProps({ data: [] });
  map.triggerRepaint();
  document.getElementById('btn-clear').disabled = true;
});

document.getElementById('btn-airports').addEventListener('click', () => {
  showAirports = !showAirports;
  airportDotLayer.setProps({ visible: showAirports });
  airportLabelLayer.setProps({ visible: showAirports });
  map.triggerRepaint();
  document.getElementById('btn-airports').classList.toggle('toggled', showAirports);
});

document.getElementById('btn-future').addEventListener('click', () => {
  globalFuturePaths = !globalFuturePaths;
  document.getElementById('btn-future').classList.toggle('toggled', globalFuturePaths);
  futurePathLayer.setProps({ data: computeFuturePaths(currentTime) });
  map.triggerRepaint();
});

// ── Helpers ────────────────────────────────────────────────────────────────
function setLoading(on) {
  document.getElementById('loading').classList.toggle('hidden', !on);
}
