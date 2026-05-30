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
let showRouteLayers = false;   // master toggle: trails + future paths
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

// Adaptation state
let adaptedPathData = [];
let affectedFlightKeys = new Set();

// Diverted flights panel
let flightTypesMap = {};    // flight_key → {flight_type, operator_name}
let tailChainsMap  = {};    // flight_key → {chain_position, chain_length, has_next_leg}
let divertedList   = [];    // adaptations where action === 'divert'
let divertedTypeFilter = new Set();  // empty = show all; non-empty = show only these types

const FLIGHT_TYPE_LABELS = {
  passenger_mainline: 'Mainline',
  passenger_regional: 'Regional',
  passenger_leisure:  'Leisure',
  cargo:              'Cargo',
  business_jet:       'Bizjet',
  general_aviation:   'GA',
  unknown:            'Other',
};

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
let tripsLayer, futurePathLayer, adaptedPathLayer, airportDotLayer, airportLabelLayer,
    planeLayer, stormLayer, stormColumnLayer, stormRingLayer, stormLabelLayer;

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

  // White ring around the selected storm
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

  // Height label floating at echo-top altitude in 3D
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
  map.addLayer(adaptedPathLayer);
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

function haversineMeters(lat1, lon1, lat2, lon2) {
  const R = 6_371_000;
  const toRad = x => x * Math.PI / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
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

function unprojectEvent(e) {
  const canvas = map.getCanvas();
  const rect = canvas.getBoundingClientRect();
  return map.unproject([e.clientX - rect.left, e.clientY - rect.top]);
}

// ── No-fly / storm geometry (safety engine) ────────────────────────────────
// All functions use our storm model: storm.center.lat, storm.center.lon, storm.radiusM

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
    if (d < nearestDistance) { nearestDistance = d; nearestIdx = idx; }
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
    best = Math.min(best, haversineMeters(lat, lon, storm.center.lat, storm.center.lon));
  }
  return best;
}

function pathIntersectsStorm(path, storm) {
  if (!storm || path.length < 2) return false;
  for (let i = 0; i < path.length; i++) {
    const point = path[i];
    if (haversineMeters(point[1], point[0], storm.center.lat, storm.center.lon) <= storm.radiusM) return true;
    if (i > 0 && segmentMinDistanceToStorm(path[i - 1], point, storm) <= storm.radiusM) return true;
  }
  return false;
}

function pathIntersectsAnyStorm(path) {
  return storms.some(storm => pathIntersectsStorm(path, storm));
}

function pointInsideAnyStorm(point) {
  return storms.some(storm =>
    haversineMeters(point[1], point[0], storm.center.lat, storm.center.lon) <= storm.radiusM
  );
}

function visibleAirports() {
  if (storms.length === 0) return airportData;
  return airportData.filter(airport =>
    !storms.some(storm =>
      haversineMeters(airport.lat, airport.lon, storm.center.lat, storm.center.lon) <= storm.radiusM
    )
  );
}

// Returns tripsData split to exclude segments inside any storm, and skips adapted flights.
function hardNoFlyTrips() {
  if (storms.length === 0) return tripsData;
  return tripsData.flatMap(trip => {
    if (affectedFlightKeys.has(trip.flight_key)) return [];
    return splitTimedTripOutsideStorms(trip);
  });
}

function splitTimedTripOutsideStorms(trip) {
  const segments = [];
  let path = [];
  let timestamps = [];
  for (let i = 0; i < trip.path.length; i++) {
    const point = trip.path[i];
    const pointOutside = !pointInsideAnyStorm(point);
    const segmentOutside = i === 0 || !storms.some(storm =>
      segmentMinDistanceToStorm(trip.path[i - 1], point, storm) <= storm.radiusM
    );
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
    const pointOutside = haversineMeters(point[1], point[0], storm.center.lat, storm.center.lon) > storm.radiusM;
    const segmentOutside = i === 0 || segmentMinDistanceToStorm(path[i - 1], point, storm) > storm.radiusM;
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

// Updates all non-storm layers to reflect current storms/adaptation state.
function applyHardNoFlyDisplay() {
  if (tripsLayer)     tripsLayer.setProps({ data: showRouteLayers ? hardNoFlyTrips() : [], currentTime });
  if (planeLayer)     planeLayer.setProps({ data: computeActivePlanes(currentTime) });
  if (futurePathLayer) futurePathLayer.setProps({ data: showRouteLayers ? computeFuturePaths(currentTime) : [] });
  if (adaptedPathLayer) adaptedPathLayer.setProps({ data: showRouteLayers ? adaptedPathData : [] });
  if (airportDotLayer)   airportDotLayer.setProps({ data: visibleAirports() });
  if (airportLabelLayer) airportLabelLayer.setProps({ data: visibleAirports() });
}

// ── Storm adaptation API ───────────────────────────────────────────────────
async function runStormAdaptation(storm) {
  if (!selectedScenario) return;
  setLoading(true);
  try {
    const res = await fetch(`/api/scenarios/${encodeURIComponent(selectedScenario)}/adaptation`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        current_time_s: currentTime,
        lat: storm.center.lat,
        lon: storm.center.lon,
        radius_m: storm.radiusM,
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
  document.getElementById('stat-active').textContent = computeActivePlanes(currentTime).length.toLocaleString();

  document.getElementById('adapt-affected').textContent  = (summary.affected_flights || 0).toLocaleString();
  document.getElementById('adapt-rerouted').textContent  = (summary.rerouted || 0).toLocaleString();
  document.getElementById('adapt-diverted').textContent  = (summary.diverted || 0).toLocaleString();
  document.getElementById('adapt-delayed').textContent   = (summary.ground_delayed || 0).toLocaleString();
  document.getElementById('adapt-closed').textContent    = (summary.closed_airports || 0).toLocaleString();
  document.getElementById('adapt-backlog').textContent   = (summary.system_backlog_peak || 0).toLocaleString();
  document.getElementById('adapt-delay').textContent     = Math.round(summary.total_ground_delay_min || 0).toLocaleString();
  document.getElementById('adapt-conflicts').textContent =
    `${(summary.separation_conflicts_before || 0).toLocaleString()} → ${(summary.separation_conflicts_after || 0).toLocaleString()}`;
  document.getElementById('adapt-advisories').textContent = (summary.altitude_advisories || 0).toLocaleString();
  document.getElementById('adapt-spacing').textContent    = (summary.spacing_advisories || 0).toLocaleString();
  document.getElementById('adapt-sectors').textContent   = (summary.overloaded_sectors || 0).toLocaleString();
  document.getElementById('adaptation-panel').classList.remove('hidden');
  divertedList = (payload.adaptations || []).filter(d => d.action === 'divert');
  buildDivertedList();
  if (divertedList.length > 0 && activeMode !== 'diverted') setMode('diverted');
  map.triggerRepaint();
}

function clearAdaptation() {
  adaptedPathData = [];
  affectedFlightKeys = new Set();
  if (adaptedPathLayer) adaptedPathLayer.setProps({ data: [] });
  divertedList = [];
  divertedTypeFilter = new Set();
  buildDivertedList();
  applyHardNoFlyDisplay();
  const activeStat = document.getElementById('stat-active');
  if (activeStat) activeStat.textContent = computeActivePlanes(currentTime).length.toLocaleString();
  const panel = document.getElementById('adaptation-panel');
  if (panel) panel.classList.add('hidden');
}

// ── Flight computation ─────────────────────────────────────────────────────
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
    if (affectedFlightKeys.has(trip.flight_key)) continue;
    const pos = interpolateFlight(trip, t);
    if (!pos) continue;
    const remaining = [[pos.lon, pos.lat, trip.altitude_m], ...trip.path.slice(pos.segIdx + 1)];
    if (pathIntersectsAnyStorm(remaining)) continue;
    if (remaining.length >= 2) paths.push({ path: remaining });
  }
  return paths;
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

  drawingNewStorm = false;
  stormDragging = false;
  drawPreview = null;
  stormDrawStart = null;

  const ll = unprojectEvent(e);
  const hitStorm = findStormAtScreenPoint(e.clientX, e.clientY);

  if (hitStorm) {
    selectedStormId = hitStorm.id;
    stormDragging = true;
    stormDragOrigin = { lon: ll.lng, lat: ll.lat };
    stormOrigCenter = { ...hitStorm.center };
    updateStormPanel(hitStorm.id);
    buildStormList();
    renderStorms();
  } else {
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
    applyHardNoFlyDisplay();
    renderStorms();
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
      applyHardNoFlyDisplay();
      runStormAdaptation(newStorm);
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

// ── Diverted flights panel ────────────────────────────────────────────────
function buildDivertedList() {
  const badge     = document.getElementById('diverted-badge');
  const countEl   = document.getElementById('diverted-count');
  const chipsEl   = document.getElementById('diverted-type-chips');
  const listEl    = document.getElementById('diverted-list');

  // Collect which types are present
  const typesPresent = new Set(divertedList.map(d => {
    const info = flightTypesMap[d.flight_key];
    return info ? info.flight_type : 'unknown';
  }));

  // Rebuild type filter chips
  chipsEl.innerHTML = '';
  typesPresent.forEach(type => {
    const label = FLIGHT_TYPE_LABELS[type] || type;
    const chip = document.createElement('button');
    chip.className = 'filter-chip' + (divertedTypeFilter.has(type) ? ' chip-active' : '');
    chip.textContent = label;
    chip.addEventListener('click', () => {
      if (divertedTypeFilter.has(type)) divertedTypeFilter.delete(type);
      else divertedTypeFilter.add(type);
      buildDivertedList();
    });
    chipsEl.appendChild(chip);
  });

  // Filter the list
  const visible = divertedList.filter(d => {
    if (divertedTypeFilter.size === 0) return true;
    const info = flightTypesMap[d.flight_key];
    return divertedTypeFilter.has(info ? info.flight_type : 'unknown');
  });

  countEl.textContent = visible.length;
  badge.textContent   = divertedList.length;
  badge.classList.toggle('hidden', divertedList.length === 0);

  listEl.innerHTML = '';
  visible.forEach(d => {
    const typeInfo  = flightTypesMap[d.flight_key] || {};
    const chainInfo = tailChainsMap[d.flight_key]  || {};
    const typeName  = FLIGHT_TYPE_LABELS[typeInfo.flight_type] || '?';
    const hasNext   = chainInfo.has_next_leg === true;

    const row = document.createElement('div');
    row.className = 'diverted-row';
    row.innerHTML =
      `<div class="diverted-flt">${d.flight_number}</div>` +
      `<div class="diverted-route">${d.origin} → ${d.destination}</div>` +
      `<div class="diverted-meta">` +
        `<span class="type-tag">${typeName}</span>` +
        `<span class="next-leg ${hasNext ? 'has-next' : 'no-next'}">${hasNext ? '+ next leg' : 'last leg'}</span>` +
      `</div>`;
    listEl.appendChild(row);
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
  selectedScenario = name;
  clearAdaptation();

  const [tripsRes, airportsRes, ftRes, tcRes] = await Promise.all([
    fetch(`/api/scenarios/${encodeURIComponent(name)}/trips`),
    fetch(`/api/scenarios/${encodeURIComponent(name)}/airports`),
    fetch(`/api/scenarios/${encodeURIComponent(name)}/flight-types`),
    fetch(`/api/scenarios/${encodeURIComponent(name)}/tail-chains`),
  ]);
  if (!tripsRes.ok) { setLoading(false); return; }

  const [tripsPayload, airportsPayload] = await Promise.all([
    tripsRes.json(),
    airportsRes.ok ? airportsRes.json() : Promise.resolve({ airports: [] }),
  ]);

  flightTypesMap = ftRes.ok ? await ftRes.json() : {};
  tailChainsMap  = tcRes.ok ? await tcRes.json() : {};

  tripsData  = tripsPayload.trips;
  duration   = tripsPayload.duration_seconds;
  windowStart = tripsPayload.window_start;
  currentTime = 0;
  airportData = airportsPayload.airports || [];

  tripsLayer.setProps({ data: showRouteLayers ? tripsData : [], currentTime: 0 });
  airportDotLayer.setProps({ data: airportData });
  airportLabelLayer.setProps({ data: airportData });
  planeLayer.setProps({ data: [] });
  futurePathLayer.setProps({ data: [] });
  adaptedPathLayer.setProps({ data: [] });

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
    const futurePaths  = showRouteLayers ? computeFuturePaths(currentTime) : [];

    tripsLayer.setProps({ data: showRouteLayers ? hardNoFlyTrips() : [], currentTime });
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
  futurePathLayer.setProps({ data: showRouteLayers ? computeFuturePaths(currentTime) : [] });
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

document.getElementById('btn-demo').addEventListener('click', async () => {
  const demoScenario = 'asked_at_2025-06-10T17:00:00Z';
  const sel = document.getElementById('scenario-select');
  if (selectedScenario !== demoScenario) {
    sel.value = demoScenario;
    await loadScenario(demoScenario);
  }
  currentTime = 7200;
  showRouteLayers = true;
  globalFuturePaths = true;
  document.getElementById('btn-future').classList.add('toggled');

  const demoStorm = makeStorm('thunderstorm', { lon: -95.0, lat: 39.0 }, 120000);
  storms = [demoStorm];
  selectedStormId = null;
  buildStormList();
  applyHardNoFlyDisplay();
  updateTimeDisplay();
  document.getElementById('stat-active').textContent = computeActivePlanes(currentTime).length.toLocaleString();
  renderStorms();
  await runStormAdaptation(demoStorm);
  map.flyTo({ center: [-95.0, 39.0], zoom: 4.6, speed: 0.8 });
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
  clearAdaptation();
  renderStorms();
});

// Clear all storms
document.getElementById('btn-clear-storms').addEventListener('click', () => {
  storms = [];
  selectedStormId = null;
  drawPreview = null;
  updateStormPanel(null);
  buildStormList();
  clearAdaptation();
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

// Routes / trails toggle — controls both animated trails and future paths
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
