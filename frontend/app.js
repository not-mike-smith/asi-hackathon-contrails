'use strict';

// ── Constants ──────────────────────────────────────────────────────────────
const TILE_STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
const TRAIL_SECONDS = 180;

const STORM_DEFAULTS = {
  thunderstorm: { heightFt: 40000, fill: [255, 80,  0,   55], line: [255, 80,  0,   220] },
  winter_storm: { heightFt: 15000, fill: [80,  140, 220, 55], line: [80,  140, 220, 220] },
  fog:          { heightFt: 1500,  fill: [200, 180, 80,  55], line: [200, 180, 80,  180] },
};
const STORM_ICONS = { thunderstorm: '⛈', winter_storm: '❄', fog: '🌫' };

// ── Plane icon — drawn synchronously via Path2D ────────────────────────────
function buildPlaneIcon() {
  const S = 64;
  const c = Object.assign(document.createElement('canvas'), { width: S, height: S });
  const ctx = c.getContext('2d');
  ctx.fillStyle = 'white';
  ctx.fill(new Path2D('M32,3 C36,10 37,18 37,30 L37,54 C37,58 35,62 32,63 C29,62 27,58 27,54 L27,30 C27,18 28,10 32,3 Z'));
  ctx.fill(new Path2D('M32,22 L4,40 L11,44 L32,35 L53,44 L60,40 Z'));
  ctx.fill(new Path2D('M32,50 L19,61 L22,63 L32,57 L42,63 L45,61 Z'));
  return { url: c.toDataURL(), width: S, height: S, anchorX: S / 2, anchorY: S / 2 };
}
const PLANE_ICON = buildPlaneIcon();

function planeIconSize(zoom) {
  return Math.min(28, Math.max(3, Math.pow(1.8, zoom - 2)));
}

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
let pinnedFlights = new Set();

// Mode / sidebar
let activeMode = null;   // 'view' | 'storms' | 'filter' | null (closed)
let sidebarOpen = false;

// Storm state
let storms = [];
let selectedStormId = null;
let activeStormType = 'thunderstorm';
let drawingNewStorm = false;
let stormDrawStart = null;   // {lon, lat} of mousedown when drawing
let stormDragging = false;
let stormDragOrigin = null;  // {lon, lat} of mousedown when moving
let stormOrigCenter = null;  // storm.center snapshot at drag start
let drawPreview = null;      // temporary storm shown while drag-drawing

// ── Storm helpers ──────────────────────────────────────────────────────────
function makeStorm(type, center, radiusM) {
  return {
    id: crypto.randomUUID(),
    type,
    center: { lon: center.lon, lat: center.lat },
    radiusM,
    heightFt: STORM_DEFAULTS[type].heightFt,
    scheduledStartSec: null,
    durationSec: null,
    // commands: []  ← reserved for future movement command series
  };
}

function getVisibleStorms(t) {
  return storms.filter(s => {
    if (s.scheduledStartSec !== null && t < s.scheduledStartSec) return false;
    if (s.scheduledStartSec !== null && s.durationSec !== null &&
        t >= s.scheduledStartSec + s.durationSec) return false;
    return true;
  });
}

function formatHHMM(sec) {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0');
}

function parseHHMM(str) {
  const parts = str.trim().split(':');
  if (parts.length !== 2) return null;
  const h = parseInt(parts[0], 10);
  const m = parseInt(parts[1], 10);
  if (isNaN(h) || isNaN(m)) return null;
  return h * 3600 + m * 60;
}

// N-sided polygon approximating a circle of radiusM metres around center.
// Converts radius to lat/lon degrees accounting for longitude compression.
function generateCirclePolygon(center, radiusM, nSides = 32) {
  const latDeg = radiusM / 111320;
  const lonDeg = radiusM / (111320 * Math.cos(center.lat * Math.PI / 180));
  const pts = Array.from({ length: nSides }, (_, i) => {
    const a = (i / nSides) * 2 * Math.PI;
    return [center.lon + lonDeg * Math.cos(a), center.lat + latDeg * Math.sin(a)];
  });
  pts.push(pts[0]);
  return pts;
}

function nearestAirportICAO(lon, lat) {
  if (!airportData.length) return '?';
  let best = airportData[0];
  let bestDist = Infinity;
  for (const a of airportData) {
    const d = haversineMeters(lat, lon, a.lat, a.lon);
    if (d < bestDist) { bestDist = d; best = a; }
  }
  return best.icao;
}

// ── Map init ───────────────────────────────────────────────────────────────
const map = new maplibregl.Map({
  container: 'map',
  style: TILE_STYLE,
  center: [-98, 38],
  zoom: 4,
  antialias: true,
});

// ── deck.gl layers ─────────────────────────────────────────────────────────
let tripsLayer, futurePathLayer, airportDotLayer, airportLabelLayer,
    planeLayer, stormLayer, stormColumnLayer, stormRingLayer, stormLabelLayer;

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
    getPosition: d => [d.lon, d.lat, d.altM],
    getAngle: d => -d.bearing,
    getSize: planeIconSize(4),
    billboard: true,
    pickable: true,
    onClick: ({ object }) => { if (object) togglePinnedFlight(object.tripIndex); },
  });

  // Extruded 3D column rising from surface to echo-top altitude
  stormColumnLayer = new deck.MapboxLayer({
    id: 'storm-columns',
    type: deck.PolygonLayer,
    data: [],
    getPolygon: d => d.polygon,
    getElevation: d => d.heightFt * 0.3048,
    getFillColor: d => { const c = STORM_DEFAULTS[d.type].fill; return [c[0], c[1], c[2], 28]; },
    getLineColor: d => STORM_DEFAULTS[d.type].line,
    extruded: true,
    wireframe: false,
    material: false,
    lineWidthMinPixels: 1,
  });

  // Per-type fill/line colors read from STORM_DEFAULTS[d.type]
  stormLayer = new deck.MapboxLayer({
    id: 'storms',
    type: deck.ScatterplotLayer,
    data: [],
    getPosition: d => [d.center.lon, d.center.lat],
    getRadius: d => d.radiusM,
    getFillColor: d => STORM_DEFAULTS[d.type].fill,
    getLineColor: d => STORM_DEFAULTS[d.type].line,
    stroked: true,
    lineWidthMinPixels: 2,
    radiusUnits: 'meters',
  });

  // White dashed ring drawn around the selected storm
  stormRingLayer = new deck.MapboxLayer({
    id: 'storm-ring',
    type: deck.ScatterplotLayer,
    data: [],
    getPosition: d => [d.center.lon, d.center.lat],
    getRadius: d => d.radiusM + 8000,
    getFillColor: [0, 0, 0, 0],
    getLineColor: [255, 255, 255, 200],
    stroked: true,
    lineWidthMinPixels: 2,
    radiusUnits: 'meters',
  });

  // Height label floating at the echo-top altitude in 3D space
  stormLabelLayer = new deck.MapboxLayer({
    id: 'storm-labels',
    type: deck.TextLayer,
    data: [],
    getPosition: d => [d.center.lon, d.center.lat, d.heightFt * 0.3048],
    getText: d => Math.round(d.heightFt / 1000) + 'k ft',
    getSize: 12,
    getColor: [255, 255, 255, 210],
    getPixelOffset: [0, -8],
    fontFamily: 'monospace',
    billboard: true,
  });

  // Layer order: bottom → top
  map.addLayer(tripsLayer);
  map.addLayer(futurePathLayer);
  map.addLayer(airportDotLayer);
  map.addLayer(airportLabelLayer);
  map.addLayer(planeLayer);
  map.addLayer(stormColumnLayer);
  map.addLayer(stormLayer);
  map.addLayer(stormRingLayer);
  map.addLayer(stormLabelLayer);

  map.on('zoom', () => {
    planeLayer.setProps({ getSize: planeIconSize(map.getZoom()) });
  });

  const canvas = map.getCanvas();
  canvas.addEventListener('mousedown', onMouseDown);
  canvas.addEventListener('mousemove', onMouseMove);
  canvas.addEventListener('mouseup',   onMouseUp);

  fetchScenarios();
});

// ── Storm rendering ────────────────────────────────────────────────────────
function renderStorms() {
  const visible = getVisibleStorms(currentTime);
  const displayData = drawPreview ? [...visible, drawPreview] : visible;
  const columnData = displayData.map(s => ({
    ...s,
    polygon: generateCirclePolygon(s.center, s.radiusM),
  }));
  const sel = storms.find(s => s.id === selectedStormId);
  stormLayer.setProps({ data: displayData });
  stormColumnLayer.setProps({ data: columnData });
  stormRingLayer.setProps({ data: sel ? [sel] : [] });
  stormLabelLayer.setProps({ data: displayData });
  map.triggerRepaint();
}

// ── Utilities ──────────────────────────────────────────────────────────────
function compassBearing(lon1, lat1, lon2, lat2) {
  const toRad = x => x * Math.PI / 180;
  const dLon = toRad(lon2 - lon1);
  const lat1R = toRad(lat1), lat2R = toRad(lat2);
  const y = Math.sin(dLon) * Math.cos(lat2R);
  const x = Math.cos(lat1R) * Math.sin(lat2R) - Math.sin(lat1R) * Math.cos(lat2R) * Math.cos(dLon);
  return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
}

function interpolateFlight(trip, t) {
  const ts = trip.timestamps;
  if (t < ts[0] || t >= ts[ts.length - 1]) return null;
  let lo = 0, hi = ts.length - 2;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ts[mid] <= t) lo = mid; else hi = mid - 1;
  }
  const frac = (t - ts[lo]) / (ts[lo + 1] - ts[lo]);
  const p0 = trip.path[lo], p1 = trip.path[lo + 1];
  return { lon: p0[0] + frac * (p1[0] - p0[0]), lat: p0[1] + frac * (p1[1] - p0[1]), segIdx: lo };
}

function computeActivePlanes(t) {
  const planes = [];
  for (let i = 0; i < tripsData.length; i++) {
    const trip = tripsData[i];
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    const next = Math.min(pos.segIdx + 1, trip.path.length - 1);
    const bearing = compassBearing(
      trip.path[pos.segIdx][0], trip.path[pos.segIdx][1],
      trip.path[next][0],       trip.path[next][1],
    );
    planes.push({ lon: pos.lon, lat: pos.lat, altM: trip.altitude_m, bearing, tripIndex: i });
  }
  return planes;
}

function computeFuturePaths(t) {
  if (!globalFuturePaths && pinnedFlights.size === 0) return [];
  const paths = [];
  for (let i = 0; i < tripsData.length; i++) {
    if (!globalFuturePaths && !pinnedFlights.has(i)) continue;
    const trip = tripsData[i];
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    const remaining = [[pos.lon, pos.lat, trip.altitude_m], ...trip.path.slice(pos.segIdx + 1)];
    if (remaining.length >= 2) paths.push({ path: remaining });
  }
  return paths;
}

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

// ── Storm mouse interaction ────────────────────────────────────────────────
function findStormAtScreenPoint(clientX, clientY) {
  const rect = map.getCanvas().getBoundingClientRect();
  const cx = clientX - rect.left;
  const cy = clientY - rect.top;
  for (const storm of storms) {
    const pt = map.project([storm.center.lon, storm.center.lat]);
    if (Math.hypot(cx - pt.x, cy - pt.y) < 30) return storm;
  }
  return null;
}

function onMouseDown(e) {
  if (activeMode !== 'storms') return;
  e.preventDefault();

  // Reset any stale in-progress state
  drawingNewStorm = false;
  stormDragging = false;
  drawPreview = null;
  stormDrawStart = null;

  const ll = unprojectEvent(e);
  const hitStorm = findStormAtScreenPoint(e.clientX, e.clientY);

  if (hitStorm) {
    // Select and prepare to drag
    selectedStormId = hitStorm.id;
    stormDragging = true;
    stormDragOrigin = { lon: ll.lng, lat: ll.lat };
    stormOrigCenter = { ...hitStorm.center };
    updateStormPanel(hitStorm.id);
    buildStormList();
    renderStorms();
  } else {
    // Click on empty space: deselect any selection, then start drawing
    if (selectedStormId) {
      selectedStormId = null;
      updateStormPanel(null);
      buildStormList();
    }
    drawingNewStorm = true;
    stormDrawStart = { lon: ll.lng, lat: ll.lat };
  }
}

function onMouseMove(e) {
  if (activeMode !== 'storms') return;
  const ll = unprojectEvent(e);

  if (stormDragging && selectedStormId) {
    const storm = storms.find(s => s.id === selectedStormId);
    if (storm) {
      storm.center = {
        lon: stormOrigCenter.lon + (ll.lng - stormDragOrigin.lon),
        lat: stormOrigCenter.lat + (ll.lat - stormDragOrigin.lat),
      };
      renderStorms();
    }
  }

  if (drawingNewStorm && stormDrawStart) {
    const radius = haversineMeters(stormDrawStart.lat, stormDrawStart.lon, ll.lat, ll.lng);
    if (radius >= 1000) {
      drawPreview = makeStorm(activeStormType, stormDrawStart, radius);
      drawPreview.id = '__preview__';
      renderStorms();
    }
  }
}

function onMouseUp(e) {
  if (activeMode !== 'storms') return;
  const ll = unprojectEvent(e);

  if (stormDragging) {
    stormDragging = false;
    stormDragOrigin = null;
    stormOrigCenter = null;
  }

  if (drawingNewStorm) {
    const radius = stormDrawStart
      ? haversineMeters(stormDrawStart.lat, stormDrawStart.lon, ll.lat, ll.lng)
      : 0;
    if (radius >= 1000) {
      const newStorm = makeStorm(activeStormType, stormDrawStart, radius);
      storms.push(newStorm);
      selectedStormId = newStorm.id;
      updateStormPanel(newStorm.id);
    }
    drawingNewStorm = false;
    stormDrawStart = null;
    drawPreview = null;
    buildStormList();
    renderStorms();
  }
}

// ── Storm panel ────────────────────────────────────────────────────────────
function updateStormPanel(stormId) {
  const panel = document.getElementById('storm-properties');
  if (!stormId) {
    panel.classList.add('hidden');
    return;
  }
  const storm = storms.find(s => s.id === stormId);
  if (!storm) { panel.classList.add('hidden'); return; }

  panel.classList.remove('hidden');

  document.querySelectorAll('#selected-type-selector .storm-type-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.type === storm.type);
  });

  document.getElementById('height-slider').value = storm.heightFt;
  document.getElementById('height-display').textContent = storm.heightFt.toLocaleString() + ' ft';
  document.getElementById('storm-start').value =
    storm.scheduledStartSec !== null ? formatHHMM(storm.scheduledStartSec) : '';
  document.getElementById('storm-duration').value =
    storm.durationSec !== null ? formatHHMM(storm.durationSec) : '';
}

function buildStormList() {
  const list = document.getElementById('storm-list');
  document.getElementById('storm-count').textContent = storms.length;
  list.innerHTML = '';
  storms.forEach(storm => {
    const row = document.createElement('div');
    row.className = 'storm-row' + (storm.id === selectedStormId ? ' selected' : '');
    const icao = nearestAirportICAO(storm.center.lon, storm.center.lat);
    const schedText = storm.scheduledStartSec !== null
      ? 'T+' + formatHHMM(storm.scheduledStartSec)
      : 'Now';
    row.textContent = `${STORM_ICONS[storm.type]}  ~${icao}  ${schedText}`;
    row.addEventListener('click', () => {
      selectedStormId = storm.id;
      updateStormPanel(storm.id);
      buildStormList();
      renderStorms();
    });
    list.appendChild(row);
  });
}

// ── Mode / sidebar ─────────────────────────────────────────────────────────
function setMode(mode) {
  if (mode === activeMode) {
    if (sidebarOpen) closeSidebar();
    else openSidebar(mode);
    return;
  }

  exitCurrentMode();
  activeMode = mode;
  if (mode === 'storms') enterStormsMode();
  openSidebar(mode);
}

function enterStormsMode() {
  map.dragPan.disable();
  map.dragRotate.disable();
  document.body.classList.add('storm-mode');
  buildStormList();
}

function exitCurrentMode() {
  if (activeMode === 'storms') {
    map.dragPan.enable();
    map.dragRotate.enable();
    document.body.classList.remove('storm-mode');
    selectedStormId = null;
    drawingNewStorm = false;
    stormDragging = false;
    stormDrawStart = null;
    drawPreview = null;
    renderStorms();
  }
}

function openSidebar(mode) {
  sidebarOpen = true;
  document.querySelectorAll('.mode-panel').forEach(el => el.classList.add('hidden'));
  document.getElementById(`panel-${mode}`).classList.remove('hidden');
  document.getElementById('sidebar-panel').classList.add('open');
  document.body.classList.add('panel-open');
  document.querySelectorAll('.mode-btn').forEach(btn => {
    btn.classList.toggle('mode-active', btn.dataset.mode === mode);
  });
  setTimeout(() => map.resize(), 260);
}

function closeSidebar() {
  exitCurrentMode();
  activeMode = null;
  sidebarOpen = false;
  document.getElementById('sidebar-panel').classList.remove('open');
  document.body.classList.remove('panel-open');
  document.querySelectorAll('.mode-btn').forEach(btn => btn.classList.remove('mode-active'));
  setTimeout(() => map.resize(), 260);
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
  duration   = tripsPayload.duration_seconds;
  windowStart = tripsPayload.window_start;
  currentTime = 0;
  airportData = airportsPayload.airports || [];

  tripsLayer.setProps({ data: tripsData, currentTime: 0 });
  airportDotLayer.setProps({ data: airportData });
  airportLabelLayer.setProps({ data: airportData });
  planeLayer.setProps({ data: [] });
  futurePathLayer.setProps({ data: [] });

  document.getElementById('stat-flights').textContent  = tripsData.length.toLocaleString();
  document.getElementById('stat-airports').textContent = airportData.length.toLocaleString();
  document.getElementById('stat-scenario').textContent =
    name.replace('asked_at_', '').replace('T', ' ').replace(':00Z', ' UTC');
  updateTimeDisplay();
  document.getElementById('btn-play').disabled = false;
  setLoading(false);
}

// ── Animation ──────────────────────────────────────────────────────────────
function tick(ts) {
  if (lastTs !== null) {
    const dt = ((ts - lastTs) / 1000) * speedMultiplier;
    currentTime = (currentTime + dt) % duration;

    const activePlanes = computeActivePlanes(currentTime);
    const futurePaths  = computeFuturePaths(currentTime);

    tripsLayer.setProps({ currentTime });
    planeLayer.setProps({ data: activePlanes });
    futurePathLayer.setProps({ data: futurePaths });
    renderStorms(); // updates storm layers + triggers repaint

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
  const d  = new Date((t0 + currentTime) * 1000);
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const mm = String(d.getUTCMinutes()).padStart(2, '0');
  document.getElementById('time-display').textContent = `${hh}:${mm} UTC`;
}

function togglePinnedFlight(tripIndex) {
  if (pinnedFlights.has(tripIndex)) pinnedFlights.delete(tripIndex);
  else pinnedFlights.add(tripIndex);
  futurePathLayer.setProps({ data: computeFuturePaths(currentTime) });
  map.triggerRepaint();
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

// Mode buttons
document.querySelectorAll('.mode-btn').forEach(btn => {
  btn.addEventListener('click', () => setMode(btn.dataset.mode));
});

// Draw storm type selector
document.querySelectorAll('#storm-type-selector .storm-type-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    activeStormType = btn.dataset.type;
    document.querySelectorAll('#storm-type-selector .storm-type-btn').forEach(b =>
      b.classList.toggle('active', b.dataset.type === activeStormType));
  });
});

// Selected storm type selector (changes existing storm)
document.querySelectorAll('#selected-type-selector .storm-type-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    if (!selectedStormId) return;
    const storm = storms.find(s => s.id === selectedStormId);
    if (!storm) return;
    storm.type = btn.dataset.type;
    storm.heightFt = STORM_DEFAULTS[btn.dataset.type].heightFt;
    updateStormPanel(storm.id);
    buildStormList();
    renderStorms();
  });
});

// Height slider — live update
document.getElementById('height-slider').addEventListener('input', e => {
  if (!selectedStormId) return;
  const storm = storms.find(s => s.id === selectedStormId);
  if (!storm) return;
  storm.heightFt = parseInt(e.target.value, 10);
  document.getElementById('height-display').textContent = storm.heightFt.toLocaleString() + ' ft';
  renderStorms();
});

// Schedule start time
document.getElementById('storm-start').addEventListener('change', e => {
  if (!selectedStormId) return;
  const storm = storms.find(s => s.id === selectedStormId);
  if (!storm) return;
  storm.scheduledStartSec = e.target.value.trim() ? parseHHMM(e.target.value) : null;
});

// Schedule duration
document.getElementById('storm-duration').addEventListener('change', e => {
  if (!selectedStormId) return;
  const storm = storms.find(s => s.id === selectedStormId);
  if (!storm) return;
  storm.durationSec = e.target.value.trim() ? parseHHMM(e.target.value) : null;
});

// Delete selected storm
document.getElementById('btn-delete-storm').addEventListener('click', () => {
  if (!selectedStormId) return;
  storms = storms.filter(s => s.id !== selectedStormId);
  selectedStormId = null;
  updateStormPanel(null);
  buildStormList();
  renderStorms();
});

// Clear all storms
document.getElementById('btn-clear-storms').addEventListener('click', () => {
  storms = [];
  selectedStormId = null;
  drawPreview = null;
  updateStormPanel(null);
  buildStormList();
  renderStorms();
});

// Airport visibility toggle
document.getElementById('btn-airports').addEventListener('click', () => {
  showAirports = !showAirports;
  airportDotLayer.setProps({ visible: showAirports });
  airportLabelLayer.setProps({ visible: showAirports });
  map.triggerRepaint();
  document.getElementById('btn-airports').classList.toggle('toggled', showAirports);
});

// Future paths toggle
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
