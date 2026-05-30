'use strict';

// ── Constants ──────────────────────────────────────────────────────────────
const TILE_STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
const TRAIL_SECONDS = 180;

// ── Plane icon — drawn synchronously via Path2D onto a canvas ─────────────
// North-pointing: teardrop fuselage + swept main wings + horizontal stabilizer.
// Anchor at (32,32) = wing-attachment centre so rotation looks natural.
function buildPlaneIcon() {
  const S = 64;
  const c = Object.assign(document.createElement('canvas'), { width: S, height: S });
  const ctx = c.getContext('2d');
  ctx.fillStyle = 'white';
  // Fuselage: teardrop from nose (top) to tail (bottom)
  ctx.fill(new Path2D('M32,3 C36,10 37,18 37,30 L37,54 C37,58 35,62 32,63 C29,62 27,58 27,54 L27,30 C27,18 28,10 32,3 Z'));
  // Main wings: swept back, widest span at mid-body
  ctx.fill(new Path2D('M32,22 L4,40 L11,44 L32,35 L53,44 L60,40 Z'));
  // Horizontal stabilizer at the tail
  ctx.fill(new Path2D('M32,50 L19,61 L22,63 L32,57 L42,63 L45,61 Z'));
  return { url: c.toDataURL(), width: S, height: S, anchorX: S / 2, anchorY: S / 2 };
}
const PLANE_ICON = buildPlaneIcon();

// ── Zoom-adaptive icon size ────────────────────────────────────────────────
// Exponential curve: ~3px dot at zoom 4, recognisable airplane by zoom 7.
function planeIconSize(zoom) {
  return Math.min(28, Math.max(3, Math.pow(1.8, zoom - 2)));
}

// ── State ──────────────────────────────────────────────────────────────────
let tripsData = [];
let selectedScenario = null;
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
let showRouteLayers = false;
let pinnedFlights = new Set();   // Set of trip indices

let stormMode = false;
let stormCenter = null;
let storms = [];
let dragging = false;
let adaptedPathData = [];
let affectedFlightKeys = new Set();

// ── Map init ───────────────────────────────────────────────────────────────
const map = new maplibregl.Map({
  container: 'map',
  style: TILE_STYLE,
  center: [-98, 38],
  zoom: 4,
  antialias: true,
});

// ── deck.gl layers ─────────────────────────────────────────────────────────
let tripsLayer, futurePathLayer, adaptedPathLayer, airportDotLayer, airportLabelLayer, planeLayer, stormLayer;

map.on('load', () => {
  tripsLayer = new deck.MapboxLayer({
    id: 'flights-trips',
    type: deck.TripsLayer,
    data: [],
    getPath: d => d.path,
    getTimestamps: d => d.timestamps,
    getColor: [0, 212, 255],
    opacity: 0.72,
    widthMinPixels: 1,
    getWidth: 1,
    rounded: true,
    trailLength: TRAIL_SECONDS,
    currentTime: 0,
    visible: showRouteLayers,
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

  adaptedPathLayer = new deck.MapboxLayer({
    id: 'adapted-paths',
    type: deck.PathLayer,
    data: [],
    getPath: d => d.path,
    getColor: d => d.action === 'ground_delay' ? [255, 200, 50, 210] : [0, 255, 170, 220],
    widthMinPixels: 3,
    getWidth: 4,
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
    getAngle: d => -d.bearing,   // deck.gl CCW; negate compass bearing (CW)
    getSize: planeIconSize(4),   // updated live by map 'zoom' listener
    billboard: true,             // always faces the camera, even when map is tilted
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
  map.addLayer(adaptedPathLayer);
  map.addLayer(airportDotLayer);
  map.addLayer(airportLabelLayer);
  map.addLayer(planeLayer);
  map.addLayer(stormLayer);

  // Resize plane icons as the user zooms
  map.on('zoom', () => {
    planeLayer.setProps({ getSize: planeIconSize(map.getZoom()) });
  });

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
    if (affectedFlightKeys.has(trip.flight_key)) continue;
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    if (pointInsideAnyStorm([pos.lon, pos.lat, trip.altitude_m])) continue;
    const next = Math.min(pos.segIdx + 1, trip.path.length - 1);
    const bearing = compassBearing(
      trip.path[pos.segIdx][0], trip.path[pos.segIdx][1],
      trip.path[next][0], trip.path[next][1],
    );
    planes.push({ lon: pos.lon, lat: pos.lat, altM: trip.altitude_m, bearing, tripIndex: i });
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
    if (affectedFlightKeys.has(trip.flight_key)) continue;
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    const remaining = [[pos.lon, pos.lat, trip.altitude_m], ...trip.path.slice(pos.segIdx + 1)];
    if (pathIntersectsAnyStorm(remaining)) continue;
    if (remaining.length >= 2) paths.push({ path: remaining });
  }
  return paths;
}

function distanceDegrees(a, b) {
  const dx = a[0] - b[0];
  const dy = a[1] - b[1];
  return dx * dx + dy * dy;
}

function trimAdaptedPathFromNow(adaptation) {
  const trip = tripsData.find(item => item.flight_key === adaptation.flight_key);
  if (!trip || !Array.isArray(adaptation.adapted_path)) return adaptation.adapted_path || [];
  const pos = interpolateFlight(trip, currentTime);
  if (!pos) return adaptation.adapted_path;

  const currentPoint = [pos.lon, pos.lat, trip.altitude_m];
  let nearestIdx = 0;
  let nearestDistance = Infinity;
  for (let idx = 0; idx < adaptation.adapted_path.length; idx++) {
    const d = distanceDegrees(adaptation.adapted_path[idx], currentPoint);
    if (d < nearestDistance) {
      nearestDistance = d;
      nearestIdx = idx;
    }
  }
  return [currentPoint, ...adaptation.adapted_path.slice(nearestIdx + 1)];
}

function segmentMinDistanceToStorm(a, b, storm) {
  const segmentMeters = haversineMeters(a[1], a[0], b[1], b[0]);
  const steps = Math.max(1, Math.ceil(segmentMeters / 10000));
  let best = Infinity;
  for (let i = 0; i <= steps; i++) {
    const f = i / steps;
    const lon = a[0] + (b[0] - a[0]) * f;
    const lat = a[1] + (b[1] - a[1]) * f;
    best = Math.min(best, haversineMeters(lat, lon, storm.lat, storm.lon));
  }
  return best;
}

function pathIntersectsStorm(path, storm) {
  if (!storm || path.length < 2) return false;
  for (let i = 0; i < path.length; i++) {
    const point = path[i];
    if (haversineMeters(point[1], point[0], storm.lat, storm.lon) <= storm.radius) return true;
    if (i > 0 && segmentMinDistanceToStorm(path[i - 1], point, storm) <= storm.radius) return true;
  }
  return false;
}

function pathIntersectsAnyStorm(path) {
  return storms.some(storm => pathIntersectsStorm(path, storm));
}

function pointInsideAnyStorm(point) {
  return storms.some(storm => haversineMeters(point[1], point[0], storm.lat, storm.lon) <= storm.radius);
}

function visibleAirports() {
  if (storms.length === 0) return airportData;
  return airportData.filter(airport => !storms.some(storm => (
    haversineMeters(airport.lat, airport.lon, storm.lat, storm.lon) <= storm.radius
  )));
}

function hardNoFlyTrips() {
  if (storms.length === 0) return tripsData;
  return tripsData.flatMap(trip => {
    if (affectedFlightKeys.has(trip.flight_key)) return [];
    return splitTimedTripOutsideStorms(trip);
  });
}

function applyHardNoFlyDisplay() {
  if (tripsLayer) tripsLayer.setProps({ data: showRouteLayers ? hardNoFlyTrips() : [], currentTime });
  if (planeLayer) planeLayer.setProps({ data: computeActivePlanes(currentTime) });
  if (futurePathLayer) futurePathLayer.setProps({ data: showRouteLayers ? computeFuturePaths(currentTime) : [] });
  if (adaptedPathLayer) adaptedPathLayer.setProps({ data: showRouteLayers ? adaptedPathData : [] });
  if (airportDotLayer) airportDotLayer.setProps({ data: visibleAirports() });
  if (airportLabelLayer) airportLabelLayer.setProps({ data: visibleAirports() });
}

function splitTimedTripOutsideStorms(trip) {
  const segments = [];
  let path = [];
  let timestamps = [];
  for (let i = 0; i < trip.path.length; i++) {
    const point = trip.path[i];
    const pointOutside = !pointInsideAnyStorm(point);
    const segmentOutside = i === 0 || !storms.some(storm => (
      segmentMinDistanceToStorm(trip.path[i - 1], point, storm) <= storm.radius
    ));
    if (pointOutside && segmentOutside) {
      path.push(point);
      timestamps.push(trip.timestamps[i]);
    } else {
      if (path.length >= 2) segments.push({ ...trip, path, timestamps });
      path = pointOutside ? [point] : [];
      timestamps = pointOutside ? [trip.timestamps[i]] : [];
    }
  }
  if (path.length >= 2) segments.push({ ...trip, path, timestamps });
  return segments;
}

function splitPathOutsideStorm(path, storm, action) {
  if (!storm || path.length < 2) return [{ path, action }];
  const segments = [];
  let current = [];
  for (let i = 0; i < path.length; i++) {
    const point = path[i];
    const pointOutside = haversineMeters(point[1], point[0], storm.lat, storm.lon) > storm.radius;
    const segmentOutside = i === 0 || segmentMinDistanceToStorm(path[i - 1], point, storm) > storm.radius;
    if (pointOutside && segmentOutside) {
      current.push(point);
    } else {
      if (current.length >= 2) segments.push({ path: current, action });
      current = pointOutside ? [point] : [];
    }
  }
  if (current.length >= 2) segments.push({ path: current, action });
  return segments;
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
  selectedScenario = name;
  clearAdaptation();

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

  tripsLayer.setProps({ data: showRouteLayers ? tripsData : [], currentTime: 0 });
  airportDotLayer.setProps({ data: airportData });
  airportLabelLayer.setProps({ data: airportData });
  planeLayer.setProps({ data: [] });
  futurePathLayer.setProps({ data: [] });
  adaptedPathLayer.setProps({ data: [] });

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

async function runStormAdaptation(storm) {
  if (!selectedScenario) return;
  setLoading(true);
  try {
    const res = await fetch(`/api/scenarios/${encodeURIComponent(selectedScenario)}/adaptation`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        current_time_s: currentTime,
        lat: storm.lat,
        lon: storm.lon,
        radius_m: storm.radius,
        start_time_s: currentTime,
        end_time_s: duration || currentTime + 12 * 3600,
        buffer_m: 18520,
      }),
    });
    if (!res.ok) throw new Error(`Adaptation failed: ${res.status}`);
    const payload = await res.json();
    showAdaptation(payload);
  } catch (err) {
    console.error(err);
  } finally {
    setLoading(false);
  }
}

function showAdaptation(payload) {
  const summary = payload.summary || {};
  affectedFlightKeys = new Set((payload.adaptations || []).map(d => d.flight_key).filter(Boolean));
  adaptedPathData = (payload.adaptations || [])
    .filter(d => ['reroute', 'divert'].includes(d.action) && Array.isArray(d.adapted_path) && d.adapted_path.length >= 2)
    .flatMap(d => splitPathOutsideStorm(trimAdaptedPathFromNow(d), storms[0], d.action))
    .filter(d => d.path.length >= 2);
  applyHardNoFlyDisplay();
  const activePlanes = computeActivePlanes(currentTime);
  document.getElementById('stat-active').textContent = activePlanes.length.toLocaleString();

  document.getElementById('adapt-affected').textContent = (summary.affected_flights || 0).toLocaleString();
  document.getElementById('adapt-rerouted').textContent = (summary.rerouted || 0).toLocaleString();
  document.getElementById('adapt-diverted').textContent = (summary.diverted || 0).toLocaleString();
  document.getElementById('adapt-delayed').textContent = (summary.ground_delayed || 0).toLocaleString();
  document.getElementById('adapt-closed').textContent = (summary.closed_airports || 0).toLocaleString();
  document.getElementById('adapt-backlog').textContent = (summary.system_backlog_peak || 0).toLocaleString();
  document.getElementById('adapt-delay').textContent = Math.round(summary.total_ground_delay_min || 0).toLocaleString();
  document.getElementById('adapt-conflicts').textContent =
    `${(summary.separation_conflicts_before || 0).toLocaleString()} -> ${(summary.separation_conflicts_after || 0).toLocaleString()}`;
  document.getElementById('adapt-advisories').textContent = (summary.altitude_advisories || 0).toLocaleString();
  document.getElementById('adapt-spacing').textContent = (summary.spacing_advisories || 0).toLocaleString();
  document.getElementById('adapt-sectors').textContent = (summary.overloaded_sectors || 0).toLocaleString();
  document.getElementById('adaptation-panel').classList.remove('hidden');
  map.triggerRepaint();
}

function clearAdaptation() {
  adaptedPathData = [];
  affectedFlightKeys = new Set();
  applyHardNoFlyDisplay();
  if (adaptedPathLayer) adaptedPathLayer.setProps({ data: [] });
  const activePlanes = computeActivePlanes(currentTime);
  const activeStat = document.getElementById('stat-active');
  if (activeStat) activeStat.textContent = activePlanes.length.toLocaleString();
  const panel = document.getElementById('adaptation-panel');
  if (panel) panel.classList.add('hidden');
}

// ── Animation ──────────────────────────────────────────────────────────────
function tick(ts) {
  if (lastTs !== null) {
    const dt = ((ts - lastTs) / 1000) * speedMultiplier;
    currentTime = (currentTime + dt) % duration;

    const activePlanes = computeActivePlanes(currentTime);
    const futurePaths = showRouteLayers ? computeFuturePaths(currentTime) : [];

    tripsLayer.setProps({ data: showRouteLayers ? hardNoFlyTrips() : [], currentTime });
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
  futurePathLayer.setProps({ data: showRouteLayers ? computeFuturePaths(currentTime) : [] });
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
    const storm = { lon: stormCenter.lon, lat: stormCenter.lat, radius };
    storms = [...storms.filter(s => !s.live), storm];
    applyHardNoFlyDisplay();
    runStormAdaptation(storm);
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
  clearAdaptation();
  map.triggerRepaint();
  document.getElementById('btn-clear').disabled = true;
});

document.getElementById('btn-demo').addEventListener('click', async () => {
  const demoScenario = 'asked_at_2025-06-10T17:00:00Z';
  const sel = document.getElementById('scenario-select');
  if (selectedScenario !== demoScenario) {
    sel.value = demoScenario;
    await loadScenario(demoScenario);
  }
  currentTime = 7200;
  tripsLayer.setProps({ data: showRouteLayers ? hardNoFlyTrips() : [], currentTime });
  planeLayer.setProps({ data: computeActivePlanes(currentTime) });
  futurePathLayer.setProps({ data: showRouteLayers ? computeFuturePaths(currentTime) : [] });
  updateTimeDisplay();
  document.getElementById('stat-active').textContent = computeActivePlanes(currentTime).length.toLocaleString();

  const storm = { lat: 39.0, lon: -95.0, radius: 120000 };
  storms = [storm];
  stormLayer.setProps({ data: storms });
  applyHardNoFlyDisplay();
  document.getElementById('btn-clear').disabled = false;
  await runStormAdaptation(storm);
  map.flyTo({ center: [-95.0, 39.0], zoom: 4.6, speed: 0.8 });
});

document.getElementById('btn-airports').addEventListener('click', () => {
  showAirports = !showAirports;
  airportDotLayer.setProps({ visible: showAirports });
  airportLabelLayer.setProps({ visible: showAirports });
  map.triggerRepaint();
  document.getElementById('btn-airports').classList.toggle('toggled', showAirports);
});

document.getElementById('btn-future').addEventListener('click', () => {
  showRouteLayers = !showRouteLayers;
  globalFuturePaths = showRouteLayers;
  document.getElementById('btn-future').classList.toggle('toggled', showRouteLayers);
  applyHardNoFlyDisplay();
  map.triggerRepaint();
});

// ── Helpers ────────────────────────────────────────────────────────────────
function setLoading(on) {
  document.getElementById('loading').classList.toggle('hidden', !on);
}
