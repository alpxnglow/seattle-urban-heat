/* Land surface temperature heatmap: Leaflet + value-encoded PMTiles.
 *
 * Tile encoding (see pipeline/make_tiles.py):
 *   R,G = uint16 stored value (R high byte); Kelvin = stored * value_scale
 *   B   = 255 if QC good, else 0
 *   A   = 255 data / 0 nodata
 * Tiles are decoded once, cached as raw RGBA, and colored in the browser, so
 * changing units / scale / QC never re-fetches anything.
 */
(() => {
  "use strict";

  const TILE = 256;
  const RAW_CACHE_MAX = 450;            // decoded tiles kept (~256 KB each)
  const K0 = 273.15;

  // Sequential warm ramp (pale yellow -> dark red), lightness strictly decreasing.
  const RAMP = ["#ffeda0", "#fed976", "#feb24c", "#fd8d3c", "#fc4e2a", "#e31a1c", "#bd0026", "#800026", "#4d0019"];

  const $ = (id) => document.getElementById(id);
  const state = {
    manifest: null,
    idx: 0,
    units: "C",
    scaleMode: "fixed",
    hideLowQC: false,
    opacity: 0.9,
    playing: false,
  };

  // ------------------------------------------------------------------ formatting
  const toUnits = (c) => (state.units === "F" ? c * 9 / 5 + 32 : c);
  const fromUnits = (u) => (state.units === "F" ? (u - 32) * 5 / 9 : u);
  const unitSym = () => (state.units === "F" ? "°F" : "°C");
  const fmtT = (c, d = 1) => `${toUnits(c).toFixed(d)} ${unitSym()}`;
  const ymd = (s) => `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const pretty = (s) => `${+s.slice(6, 8)} ${MONTHS[+s.slice(4, 6) - 1]} ${s.slice(0, 4)}`;
  const vScale = () => state.manifest.value_scale || state.manifest.lst_scale;
  const rawToC = (v) => v * vScale() + (state.manifest.lst_offset || 0) - K0;

  // ------------------------------------------------------------------ color LUT
  const hexRgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const RAMP_RGB = RAMP.map(hexRgb);
  function rampColor(t) {
    t = Math.min(1, Math.max(0, t)) * (RAMP_RGB.length - 1);
    const i = Math.min(RAMP_RGB.length - 2, Math.floor(t));
    const f = t - i, a = RAMP_RGB[i], b = RAMP_RGB[i + 1];
    return [0, 1, 2].map((k) => Math.round(a[k] + (b[k] - a[k]) * f));
  }
  // raw uint16 -> packed RGBA (little-endian ABGR) for the current scale.
  const lut = new Uint32Array(65536);
  function currentRangeC() {
    const m = state.manifest;
    if (state.scaleMode === "date") {
      const d = m.dates[state.idx];
      return [d.p2, Math.max(d.p98, d.p2 + 1)];
    }
    return [m.scale.min_c, m.scale.max_c];
  }
  function rebuildLut() {
    const [lo, hi] = currentRangeC();
    const scale = vScale(), off = (state.manifest.lst_offset || 0) - K0;
    const colors = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      const [r, g, b] = rampColor(i / 255);
      colors[i] = (255 << 24) | (b << 16) | (g << 8) | r;
    }
    for (let v = 0; v < 65536; v++) {
      const c = v * scale + off;
      const t = (c - lo) / (hi - lo);
      lut[v] = colors[Math.max(0, Math.min(255, Math.round(t * 255)))];
    }
  }

  // ------------------------------------------------------------------ tile data
  const archives = new Map();
  function archive(file) {
    let a = archives.get(file);
    if (!a) { a = new pmtiles.PMTiles(`tiles/${file}`); archives.set(file, a); }
    return a;
  }

  const scratch = document.createElement("canvas");
  scratch.width = scratch.height = TILE;
  const sctx = scratch.getContext("2d", { willReadFrequently: true });

  // key -> Promise<Uint8ClampedArray|null>; Map order doubles as LRU order.
  const rawCache = new Map();
  function rawKey(file, z, x, y) { return `${file}/${z}/${x}/${y}`; }
  function cachedRaw(file, z, x, y) {
    const p = rawCache.get(rawKey(file, z, x, y));
    return p && p.value !== undefined ? p.value : undefined;
  }
  function getRaw(file, z, x, y) {
    const key = rawKey(file, z, x, y);
    let p = rawCache.get(key);
    if (p) { rawCache.delete(key); rawCache.set(key, p); return p; }
    p = (async () => {
      const res = await archive(file).getZxy(z, x, y);
      if (!res || !res.data) return null;
      const bmp = await createImageBitmap(new Blob([res.data]), {
        premultiplyAlpha: "none", colorSpaceConversion: "none",
      });
      sctx.clearRect(0, 0, TILE, TILE);
      sctx.drawImage(bmp, 0, 0);
      bmp.close();
      return sctx.getImageData(0, 0, TILE, TILE).data;
    })();
    p.then((v) => { p.value = v; }, () => rawCache.delete(key));
    rawCache.set(key, p);
    while (rawCache.size > RAW_CACHE_MAX) rawCache.delete(rawCache.keys().next().value);
    return p;
  }

  function paint(canvas) {
    const raw = canvas._raw;
    const ctx = canvas.getContext("2d");
    if (!raw) { ctx.clearRect(0, 0, TILE, TILE); return; }
    const img = ctx.createImageData(TILE, TILE);
    const out = new Uint32Array(img.data.buffer);
    const hideLow = state.hideLowQC;
    for (let i = 0, j = 0; i < out.length; i++, j += 4) {
      if (raw[j + 3] === 0 || (hideLow && raw[j + 2] === 0)) continue;
      out[i] = lut[(raw[j] << 8) | raw[j + 1]];
    }
    ctx.putImageData(img, 0, 0);
  }

  // ------------------------------------------------------------------ layer
  const LSTLayer = L.GridLayer.extend({
    initialize(file, options) {
      this.file = file;
      L.setOptions(this, options);
    },
    createTile(coords, done) {
      const c = document.createElement("canvas");
      c.width = c.height = TILE;
      getRaw(this.file, coords.z, coords.x, coords.y).then(
        (raw) => { c._raw = raw; paint(c); done(null, c); },
        (err) => done(err, c),
      );
      return c;
    },
    repaint() {
      for (const k in this._tiles) paint(this._tiles[k].el);
    },
  });

  let map, current = null, pending = null;

  function makeLayer(file) {
    const m = state.manifest;
    const [w, s, e, n] = m.bounds;
    return new LSTLayer(file, {
      tileSize: TILE,
      minZoom: 0,
      maxZoom: 14,
      minNativeZoom: m.minzoom,
      maxNativeZoom: m.maxzoom,
      bounds: L.latLngBounds([s, w], [n, e]),
      opacity: state.opacity,
      keepBuffer: 3,
      updateWhenZooming: false,
      className: "lst-layer",
      pane: "heat",
    });
  }

  // Swap to a new date without flicker: load the new layer on top of the
  // old one, then drop the old one when every visible tile is ready.
  function showDate(idx) {
    const file = state.manifest.dates[idx].file;
    if (current && current.file === file && !pending) return Promise.resolve();
    if (pending) { map.removeLayer(pending); pending = null; }
    const layer = makeLayer(file);
    pending = layer;
    $("loading").hidden = false;
    return new Promise((resolve) => {
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        if (pending !== layer) return resolve();
        if (current) map.removeLayer(current);
        current = layer;
        pending = null;
        $("loading").hidden = true;
        prefetchNeighbours();
        resolve();
      };
      layer.once("load", finish);
      layer.addTo(map);
      // Leaflet fires no "load" when the view holds no tiles (e.g. open ocean).
      setTimeout(() => { if (!Object.keys(layer._tiles || {}).length) finish(); }, 0);
    });
  }

  // Tiles of the current viewport for a given date, warmed into the raw cache.
  function viewportTiles() {
    const m = state.manifest;
    const z = Math.max(m.minzoom, Math.min(m.maxzoom, Math.round(map.getZoom())));
    const b = map.getPixelBounds();
    const scale = map.getZoomScale(z, map.getZoom());
    const x0 = Math.floor(b.min.x * scale / TILE), x1 = Math.floor(b.max.x * scale / TILE);
    const y0 = Math.floor(b.min.y * scale / TILE), y1 = Math.floor(b.max.y * scale / TILE);
    const out = [];
    const n = 2 ** z;
    for (let y = Math.max(0, y0); y <= Math.min(n - 1, y1); y++)
      for (let x = Math.max(0, x0); x <= Math.min(n - 1, x1); x++) out.push([z, x, y]);
    return out;
  }
  function prefetch(idx) {
    const d = state.manifest.dates[idx];
    if (!d) return;
    for (const [z, x, y] of viewportTiles()) getRaw(d.file, z, x, y).catch(() => {});
  }
  function prefetchNeighbours() {
    const steps = state.playing ? [1, 2] : [1, -1];
    for (const s of steps) prefetch(state.idx + s);
  }

  // ------------------------------------------------------------------ UI: date
  let switchTimer = null;
  function setDate(idx, { immediate = false } = {}) {
    const dates = state.manifest.dates;
    idx = Math.max(0, Math.min(dates.length - 1, idx));
    state.idx = idx;
    const d = dates[idx];
    $("slider").value = idx;
    $("date-label").textContent = pretty(d.date);
    $("date-range").textContent = `${ymd(d.date)} → ${ymd(d.end)} · median ${fmtT(d.p50)}`;
    document.querySelectorAll("#stats-body tr.current").forEach((r) => r.classList.remove("current"));
    const row = $("stats-body").children[idx];
    if (row) row.classList.add("current");
    if (state.scaleMode === "date") { rebuildLut(); drawLegend(); }
    writeHash();
    clearTimeout(switchTimer);
    const go = () => showDate(idx).then(() => {
      if (state.scaleMode === "date" && current) current.repaint();
    });
    if (immediate) return go();
    switchTimer = setTimeout(go, 60);     // throttle while scrubbing
    return null;
  }

  let playTimer = null;
  async function playLoop() {
    if (!state.playing) return;
    const next = state.idx + 1 >= state.manifest.dates.length ? 0 : state.idx + 1;
    await setDate(next, { immediate: true });
    if (state.playing) playTimer = setTimeout(playLoop, 450);
  }
  function setPlaying(on) {
    state.playing = on;
    $("play").textContent = on ? "❚❚" : "▶";
    $("play").setAttribute("aria-label", on ? "Pause" : "Play");
    clearTimeout(playTimer);
    if (on) playLoop();
  }

  // ------------------------------------------------------------------ UI: legend
  function niceStep(span, target) {
    const raw = span / target, p = 10 ** Math.floor(Math.log10(raw));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= raw) return m * p;
    return 10 * p;
  }
  function drawLegend() {
    const bar = $("legend-bar"), ctx = bar.getContext("2d");
    const img = ctx.createImageData(bar.width, 1);
    for (let x = 0; x < bar.width; x++) {
      const [r, g, b] = rampColor(x / (bar.width - 1));
      img.data.set([r, g, b, 255], x * 4);
    }
    ctx.putImageData(img, 0, 0);

    const [lo, hi] = currentRangeC();
    const ulo = toUnits(lo), uhi = toUnits(hi);
    const step = niceStep(uhi - ulo, 7);
    const ticks = $("legend-ticks");
    ticks.innerHTML = "";
    for (let u = Math.ceil(ulo / step - 1e-9) * step; u <= uhi + 1e-9; u += step) {
      const s = document.createElement("span");
      s.style.left = `${((u - ulo) / (uhi - ulo)) * 100}%`;
      const r = Math.round(u * 10) / 10;
      s.textContent = Number.isInteger(r) ? r : r.toFixed(1);
      ticks.appendChild(s);
    }
    $("legend-title").textContent = `Land surface temperature (${unitSym()})`;
    const range = `${toUnits(lo).toFixed(0)} to ${toUnits(hi).toFixed(0)} ${unitSym()}`;
    $("legend-note").textContent = state.scaleMode === "fixed"
      ? `Fixed ${range} for every date; values beyond are clamped. Blank = no data.`
      : `Stretched to this date (2nd–98th percentile, ${range}). Blank = no data.`;
  }

  function recolor() {
    rebuildLut();
    drawLegend();
    if (current) current.repaint();
    if (pending) pending.repaint();
  }

  // ------------------------------------------------------------------ readout
  function sampleAt(latlng, z, file) {
    const p = map.project(latlng, z);
    const x = Math.floor(p.x / TILE), y = Math.floor(p.y / TILE);
    const px = Math.floor(p.x - x * TILE), py = Math.floor(p.y - y * TILE);
    return { z, x, y, i: (py * TILE + px) * 4, file };
  }
  function readSample(raw, i) {
    if (!raw || raw[i + 3] === 0) return null;
    return { c: rawToC((raw[i] << 8) | raw[i + 1]), good: raw[i + 2] === 255 };
  }

  let hoverFrame = 0, hoverLatLng = null;
  function onHover(e) {
    hoverLatLng = e.latlng;
    if (hoverFrame) return;
    hoverFrame = requestAnimationFrame(() => {
      hoverFrame = 0;
      if (!current || !hoverLatLng) return;
      const m = state.manifest;
      const z = Math.max(m.minzoom, Math.min(m.maxzoom, Math.round(map.getZoom())));
      const s = sampleAt(hoverLatLng, z, current.file);
      const raw = cachedRaw(s.file, s.z, s.x, s.y);
      const v = readSample(raw, s.i);
      const where = `${hoverLatLng.lat.toFixed(3)}, ${hoverLatLng.lng.toFixed(3)}`;
      if (raw === undefined) { $("readout").textContent = `${where} · loading…`; return; }
      if (!v) { $("readout").textContent = `${where} · no data`; return; }
      const avg = z < m.maxzoom ? " (area average — zoom in or click for the exact pixel)" : "";
      const hidden = state.hideLowQC && !v.good ? " · hidden by QC filter" : "";
      $("readout").textContent = `${where} · ${fmtT(v.c)}${v.good ? "" : " · lower quality"}${hidden}${avg}`;
    });
  }

  async function onClick(e) {
    const m = state.manifest;
    const d = m.dates[state.idx];
    const s = sampleAt(e.latlng, m.maxzoom, d.file);
    const popup = L.popup({ maxWidth: 280, autoPanPaddingTopLeft: panelPadding() }).setLatLng(e.latlng).setContent("Reading…").openOn(map);
    let v;
    try { v = readSample(await getRaw(s.file, s.z, s.x, s.y), s.i); }
    catch (err) { popup.setContent(`Could not read tile: ${err.message}`); return; }
    const loc = `${e.latlng.lat.toFixed(4)}, ${e.latlng.lng.toFixed(4)}`;
    if (!v) {
      popup.setContent(`<div><b>No data</b> for ${pretty(d.date)}</div><div class="muted small">${loc}</div>`);
      return;
    }
    const c = v.c, f = c * 9 / 5 + 32, k = c + K0;
    const main = state.units === "F" ? `${f.toFixed(1)} °F` : `${c.toFixed(1)} °C`;
    const other = state.units === "F" ? `${c.toFixed(1)} °C` : `${f.toFixed(1)} °F`;
    popup.setContent(`
      <div class="popup-big">${main}</div>
      <table class="popup-table">
        <tr><td>Also</td><td>${other} · ${k.toFixed(2)} K</td></tr>
        <tr><td>QC</td><td>${v.good ? "Good quality" : "Other (lower) quality"}</td></tr>
        <tr><td>Composite</td><td>${ymd(d.date)} → ${ymd(d.end)}</td></tr>
        <tr><td>Location</td><td>${loc}</td></tr>
      </table>`);
  }

  // ------------------------------------------------------------------ setup
  function buildControls() {
    const m = state.manifest;
    const slider = $("slider");
    slider.max = m.dates.length - 1;
    slider.addEventListener("input", () => setDate(+slider.value));
    $("prev").onclick = () => setDate(state.idx - 1);
    $("next").onclick = () => setDate(state.idx + 1);
    $("play").onclick = () => setPlaying(!state.playing);
    if (m.dates.length < 2) {
      for (const id of ["prev", "next", "play", "slider"]) $(id).disabled = true;
    }

    // Year ticks under the slider: first date of each year (skip the
    // Dec-26 composite that starts the record).
    const ticks = $("slider-ticks");
    let lastYear = null;
    m.dates.forEach((d, i) => {
      const yr = d.date.slice(0, 4);
      if (yr !== lastYear && d.date.slice(4, 6) !== "12") {
        const s = document.createElement("span");
        s.style.left = `${(i / Math.max(1, m.dates.length - 1)) * 100}%`;
        s.textContent = `’${yr.slice(2)}`;
        ticks.appendChild(s);
      }
      lastYear = yr;
    });

    document.querySelectorAll("[data-units]").forEach((b) => b.addEventListener("click", () => {
      state.units = b.dataset.units;
      setSeg("[data-units]", b);
      recolor();
      setDate(state.idx, { immediate: true });
      buildStatsTable();
      writeHash();
    }));
    document.querySelectorAll("[data-scale]").forEach((b) => b.addEventListener("click", () => {
      state.scaleMode = b.dataset.scale;
      setSeg("[data-scale]", b);
      recolor();
      writeHash();
    }));
    $("qc").addEventListener("change", (e) => { state.hideLowQC = e.target.checked; recolor(); writeHash(); });
    $("opacity").addEventListener("input", (e) => {
      state.opacity = +e.target.value;
      if (current) current.setOpacity(state.opacity);
      if (pending) pending.setOpacity(state.opacity);
    });

    const sel = $("area");
    for (const a of m.areas) {
      const o = document.createElement("option");
      o.value = a.id; o.textContent = a.name;
      sel.appendChild(o);
    }
    sel.addEventListener("change", () => goToArea(sel.value, true));

    document.addEventListener("keydown", (e) => {
      if (e.target.matches("input[type=text], select, textarea")) return;
      if (e.key === "ArrowLeft") { setDate(state.idx - 1); e.preventDefault(); }
      else if (e.key === "ArrowRight") { setDate(state.idx + 1); e.preventDefault(); }
      else if (e.key === " " && !e.target.matches("button")) { setPlaying(!state.playing); e.preventDefault(); }
    });

    buildStatsTable();
  }

  let areaOutline = null;
  function goToArea(id, animate) {
    const m = state.manifest;
    if (areaOutline) { map.removeLayer(areaOutline); areaOutline = null; }
    const a = m.areas.find((x) => x.id === id);
    const [w, s, e, n] = a ? a.bbox : m.bounds;
    const bounds = L.latLngBounds([s, w], [n, e]);
    if (a) {
      areaOutline = L.rectangle(bounds, {
        color: "#1f2328", weight: 1.5, dashArray: "4 4", fill: false, interactive: false,
      }).addTo(map);
    }
    const opts = { paddingTopLeft: panelPadding(), paddingBottomRight: [40, 40] };
    if (animate) map.flyToBounds(bounds, { ...opts, duration: 0.8 });
    else map.fitBounds(bounds, { ...opts, animate: false });
    writeHash();
  }

  // Keep fitted areas and popups clear of the control panel on wide screens.
  function panelPadding() {
    return window.innerWidth > 640 ? [$("panel").offsetWidth + 32, 40] : [20, 20];
  }

  function setSeg(sel, on) {
    document.querySelectorAll(sel).forEach((b) => {
      b.classList.toggle("on", b === on);
      b.setAttribute("aria-checked", b === on ? "true" : "false");
    });
  }

  function buildStatsTable() {
    const body = $("stats-body");
    const frag = document.createDocumentFragment();
    state.manifest.dates.forEach((d, i) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td>${ymd(d.date)}</td><td>${fmtT(d.p50)}</td><td>${fmtT(d.p2)}</td>` +
        `<td>${fmtT(d.p98)}</td><td>${Math.round(d.good_frac * 100)}%</td>`;
      if (i === state.idx) tr.classList.add("current");
      tr.addEventListener("click", () => setDate(i));
      frag.appendChild(tr);
    });
    body.replaceChildren(frag);
  }

  async function init() {
    let m;
    try {
      const r = await fetch("tiles/manifest.json", { cache: "no-cache" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      m = await r.json();
    } catch (err) {
      $("date-label").textContent = "No tiles found";
      $("date-range").textContent = "Run: python -m pipeline.make_tiles --dates …";
      return;
    }
    if (!m.dates.length) { $("date-label").textContent = "Manifest has no dates"; return; }
    state.manifest = m;
    if (m.note) $("note").textContent = m.note;

    map = L.map("map", { zoomControl: true, minZoom: 3, maxZoom: 13, worldCopyJump: false, preferCanvas: true });
    map.createPane("heat").style.zIndex = 350;
    map.createPane("labels").style.zIndex = 450;
    map.getPane("labels").style.pointerEvents = "none";
    // Esri Light Gray Canvas: separate base and label layers, no API key.
    const esri = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/{layer}/MapServer/tile/{z}/{y}/{x}";
    const attribution = 'Basemap &copy; Esri, HERE, Garmin, &copy; OpenStreetMap contributors · LST: NASA LP DAAC VNP21A2';
    L.tileLayer(esri, { layer: "World_Light_Gray_Base", maxNativeZoom: 16, maxZoom: 19, attribution }).addTo(map);
    L.tileLayer(esri, { layer: "World_Light_Gray_Reference", maxNativeZoom: 16, maxZoom: 19, pane: "labels" }).addTo(map);

    const [w, s, e, n] = m.bounds;
    map.fitBounds([[s, w], [n, e]], { paddingTopLeft: panelPadding(), paddingBottomRight: [10, 10], animate: false });
    map.setMaxBounds(L.latLngBounds([s - 15, w - 30], [n + 15, e + 30]));

    // Start on the most recent July composite if there is one, else the last date.
    let start = m.dates.length - 1;
    for (let i = m.dates.length - 1; i >= 0; i--) if (m.dates[i].date.slice(4, 6) === "07") { start = i; break; }
    state.idx = start;

    // Shareable state in the URL hash: #d=20180712&area=kansas&units=F&scale=date&qc=1&at=lat,lng
    const h = new URLSearchParams(location.hash.slice(1));
    const hashIdx = m.dates.findIndex((d) => d.date === h.get("d"));
    if (hashIdx >= 0) start = hashIdx;
    state.idx = start;

    rebuildLut();
    drawLegend();
    buildControls();
    if (h.get("units") === "F") document.querySelector('[data-units="F"]').click();
    if (h.get("scale") === "date") document.querySelector('[data-scale="date"]').click();
    if (h.get("qc") === "1") { $("qc").checked = true; $("qc").dispatchEvent(new Event("change")); }
    if (h.get("area") && m.areas.some((a) => a.id === h.get("area"))) {
      $("area").value = h.get("area");
      goToArea(h.get("area"), false);
    }
    map.on("mousemove", onHover);
    map.on("mouseout", () => { hoverLatLng = null; $("readout").textContent = "Hover the map for a value · click for details"; });
    map.on("click", onClick);
    map.on("moveend", prefetchNeighbours);
    await setDate(start, { immediate: true });
    const at = (h.get("at") || "").split(",").map(Number);
    if (at.length === 2 && at.every(Number.isFinite)) onClick({ latlng: L.latLng(at[0], at[1]) });
    hashReady = true;
    writeHash();
  }

  let hashReady = false;
  function writeHash() {
    if (!hashReady) return;
    const p = new URLSearchParams();
    p.set("d", state.manifest.dates[state.idx].date);
    if ($("area").value) p.set("area", $("area").value);
    if (state.units === "F") p.set("units", "F");
    if (state.scaleMode === "date") p.set("scale", "date");
    if (state.hideLowQC) p.set("qc", "1");
    history.replaceState(null, "", `#${p}`);
  }

  init();
})();
