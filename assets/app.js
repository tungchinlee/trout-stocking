/* Trout Stocking map app. Plain JS, no build step, no tracking, nothing sent to any server.
 * Geolocation is requested only when the user presses "Near me"; distances are computed on the device. */
(function () {
  'use strict';
  var BASE = document.documentElement.getAttribute('data-base') || '';

  /* ---------- service worker + install prompt ---------- */
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(BASE + '/sw.js', { scope: BASE + '/' }).catch(function () {});
  }
  var deferredPrompt = null;
  window.addEventListener('beforeinstallprompt', function (e) {
    e.preventDefault(); deferredPrompt = e;
    document.querySelectorAll('.js-install').forEach(function (b) { b.hidden = false; });
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('.js-install');
    if (b && deferredPrompt) { deferredPrompt.prompt(); deferredPrompt = null; b.hidden = true; }
  });

  /* ---------- helpers ---------- */
  var DAY = 864e5;
  function dnum(s) { return Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10)) / DAY; }
  function fromDnum(n) { return new Date(n * DAY).toISOString().slice(0, 10); }
  function fmtDate(s) { return new Date(s + 'T12:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }); }
  function fmtShort(s) { return new Date(s + 'T12:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }); }
  function ago(n) {
    if (n <= 0) return 'today'; if (n === 1) return 'yesterday'; if (n < 14) return n + ' days ago';
    if (n < 60) return Math.round(n / 7) + ' weeks ago'; return Math.round(n / 30) + ' months ago';
  }
  function bucket(n) { return n <= 3 ? 0 : n <= 7 ? 1 : n <= 30 ? 2 : n <= 90 ? 3 : 4; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function spClass(name) {
    var n = name.toLowerCase();
    var keys = ['rainbow', 'brown', 'brook', 'cutthroat', 'tiger', 'kokanee', 'golden'];
    for (var i = 0; i < keys.length; i++) if (n.indexOf(keys[i]) >= 0) return 'sp-' + keys[i];
    return 'sp-other';
  }
  function fish() { return '<svg class="fishico" viewBox="0 0 44 24" aria-hidden="true" focusable="false"><use href="#fish"></use></svg>'; }
  function miles(a, b) {
    var r = Math.PI / 180, dLat = (b[0] - a[0]) * r, dLon = (b[1] - a[1]) * r;
    var h = Math.sin(dLat / 2) * Math.sin(dLat / 2) + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
    return 7917.5 * Math.asin(Math.sqrt(h));
  }
  function distTxt(mi) { return mi < 10 ? mi.toFixed(1) + ' mi away' : Math.round(mi) + ' mi away'; }
  var PREC = {
    agency: function (w) { return 'Location from the ' + w.src + '.'; },
    'agency-approx': function (w) { return 'Location from the ' + w.src + '; the exact section may differ.'; },
    gnis: function () { return 'Approximate location from USGS place names (same name and county). Confirm on the agency map.'; }
  };
  var TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
  var TILE_ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
  function tiles(map) { L.tileLayer(TILE_URL, { maxZoom: 19, attribution: TILE_ATTR, crossOrigin: false }).addTo(map); }

  /* ---------- popup / detail card ---------- */
  function sparkline(w, asOfN) {
    var weeks = 52, bins = new Array(weeks).fill(0), total = 0;
    w.hist.forEach(function (e) {
      var k = Math.floor((asOfN - e.n) / 7);
      if (k >= 0 && k < weeks) { bins[weeks - 1 - k] += 1; total += 1; }
    });
    var max = Math.max.apply(null, bins.concat([1])), bw = 4, gap = 1, h = 28, out = '';
    for (var i = 0; i < weeks; i++) {
      var bh = bins[i] ? Math.max(6, Math.round(h * bins[i] / max)) : 2;
      out += '<rect x="' + (i * (bw + gap)) + '" y="' + (h - bh) + '" width="' + bw + '" height="' + bh + '" rx="1"' +
        (bins[i] ? (i >= weeks - 1 ? ' class="hot"' : '') : ' class="base"') + '></rect>';
    }
    return '<figure class="spark"><svg viewBox="0 0 ' + (weeks * (bw + gap)) + ' ' + h + '" preserveAspectRatio="none" role="img" aria-label="' +
      total + ' stockings in the last 12 months, by week">' + out + '</svg><figcaption>' + total +
      (total === 1 ? ' stocking' : ' stockings') + ' in the last 12 months</figcaption></figure>';
  }
  function cardHTML(w, asOfN, inPanel) {
    var e = w._e || w.hist[0], n = (asOfN != null ? asOfN : w.today) - e.n, b = bucket(n);
    var sp = e.sp.map(function (s) { return '<li class="chip ' + spClass(s) + '">' + fish() + esc(s) + '</li>'; }).join('');
    var dir = w.ll ? 'https://www.google.com/maps/dir/?api=1&destination=' + w.ll[0] + ',' + w.ll[1] : null;
    var prec = w.p ? PREC[w.p](w) : 'The agency does not publish a point for this water. Its county is shaded on the map.';
    var Tag = inPanel ? 'h3' : 'h3';
    return '<article class="card">' +
      '<' + Tag + ' class="card__title">' + esc(w.n) + '</' + Tag + '>' +
      '<p class="card__sub">' + esc(w.c) + ', ' + esc(w.st) + (w.t ? ' · ' + (w.t === 'lake' ? 'Lake / pond' : 'River / stream') : '') + (w.town ? ' · ' + esc(w.town) : '') + '</p>' +
      '<div class="card__row"><span class="badge b' + b + '">Stocked ' + ago(n) + '</span><time datetime="' + e.d + '">' + fmtDate(e.d) + '</time></div>' +
      '<ul class="chips" aria-label="Species">' + sp + '</ul>' +
      (e.q ? '<div class="card__row card__qty">' + e.q.toLocaleString('en-US') + ' fish</div>' : '') +
      sparkline(w, asOfN != null ? asOfN : w.today) +
      '<p class="card__prec">' + esc(prec) + '</p>' +
      '<div class="card__actions">' +
      (dir ? '<a class="btn" href="' + dir + '" target="_blank" rel="noopener">Directions</a>' : '') +
      '<a class="btn btn--ghost" href="' + w.url + 'calendar.ics">Add to calendar</a>' +
      '<a class="btn btn--ghost" href="' + w.url + '">Water page</a>' +
      '</div></article>';
  }

  /* ---------- main map app ---------- */
  var app = document.getElementById('map-app');
  if (app && window.L) initApp(app);
  document.querySelectorAll('.minimap').forEach(function (el) { if (window.L) initMini(el); });

  function initApp(root) {
    var STATES = root.getAttribute('data-states').split(',');
    var LOCK = root.getAttribute('data-lock') || '';
    var panel = root.querySelector('.panel');
    var listEl = root.querySelector('#list');
    var detailEl = root.querySelector('#detail');
    var countEl = root.querySelector('#count');
    var liveEl = root.querySelector('#live');
    var msgEl = root.querySelector('#msg');
    var searchEl = root.querySelector('#q');
    var visEl = root.querySelector('#onlyvis');
    var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var isMobile = function () { return window.matchMedia('(max-width: 899px)').matches; };

    var F = { st: new Set(STATES), sp: '', d: 30, t: 'all', q: '', vis: true, off: 0, tl: false };
    var NEAR = null;
    var waters = [], byKey = {}, species = {}, countyPolys = {}, countyCentroid = {}, docs = {};
    var LIMIT = 80, shown = LIMIT;

    // ---- map
    var bounds0 = JSON.parse(root.getAttribute('data-bounds'));
    var map = L.map(root.querySelector('.mapapp__map'), { zoomControl: false, attributionControl: true, minZoom: 3,
      zoomSnap: 0.5, wheelPxPerZoomLevel: 90, fadeAnimation: !reduceMotion, zoomAnimation: !reduceMotion, markerZoomAnimation: !reduceMotion });
    map.attributionControl.setPrefix('<a href="https://leafletjs.com">Leaflet</a>');
    map.attributionControl.addAttribution('Data: state agencies, USGS GNIS, US Census');
    L.control.zoom({ position: 'topright' }).addTo(map);
    tiles(map);
    var fitPad = function () { return isMobile() ? { paddingTopLeft: [10, 50], paddingBottomRight: [10, 210] } : { paddingTopLeft: [panel ? 420 : 20, 20], paddingBottomRight: [20, 20] }; };
    readHash();
    if (!F._view) map.fitBounds(bounds0, fitPad());
    var countyLayer = L.layerGroup().addTo(map);
    var cluster = L.markerClusterGroup({
      showCoverageOnHover: false, spiderfyOnMaxZoom: true, disableClusteringAtZoom: 12, chunkedLoading: true,
      animate: !reduceMotion, maxClusterRadius: function (z) { return z < 7 ? 70 : z < 10 ? 50 : 36; },
      iconCreateFunction: function (c) {
        var ms = c.getAllChildMarkers(), b = 4;
        for (var i = 0; i < ms.length; i++) if (ms[i].w._b < b) b = ms[i].w._b;
        var n = c.getChildCount(), s = n < 10 ? 34 : n < 50 ? 40 : 48;
        return L.divIcon({ html: '<span>' + n + '</span>', className: 'cl cl-b' + b, iconSize: [s, s] });
      }
    }).addTo(map);
    var youMarker = null;

    // ---- data
    Promise.all(STATES.map(function (st) {
      return fetch(BASE + '/map/' + st + '.json').then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); });
    })).then(function (all) {
      all.forEach(ingest);
      root.classList.add('is-loaded');
      buildSpeciesFilter();
      apply(true);
      map.on('moveend', function () { writeHash(); if (F.vis) renderList(); });
      map.on('zoomend', styleCounties);
      // county shapes are a progressive enhancement: load after the markers are up
      (window.requestIdleCallback || function (f) { setTimeout(f, 300); })(function () {
        STATES.forEach(function (st) {
          fetch(BASE + '/map/' + st + '-counties.json').then(function (r) { return r.json(); }).then(function (cs) { addCounties(st, cs); styleCounties(); }).catch(function () {});
        });
      });
    }).catch(function () {
      root.classList.add('is-loaded');
      showMsg('The map data could not be loaded. The list below still works; try again when you are online.');
    });

    function ingest(doc) {
      docs[doc.key] = doc;
      var today = dnum(doc.today);
      doc.waters.forEach(function (w) {
        w.stKey = doc.key; w.st = doc.state; w.today = today; w.src = doc.geo_label;
        w.url = BASE + '/' + doc.key + '/water/' + w.s + '/';
        w.hist = w.h.map(function (h) { return { d: h[0], n: dnum(h[0]), sp: h[1].map(function (i) { return doc.species[i]; }), q: h[2] }; });
        w.hist.forEach(function (e) { e.sp.forEach(function (s) { species[s] = (species[s] || 0) + 1; }); });
        w.k = doc.key + '/' + w.s;
        w.hay = (w.n + ' ' + (w.on || '') + ' ' + w.c + ' ' + (w.town || '') + ' ' + doc.name).toLowerCase();
        if (w.ll) {
          w.m = L.marker(w.ll, { title: w.n, alt: w.n, keyboard: true, riseOnHover: true, icon: icon(4, w.p) });
          w.m.w = w; w._b = 4;
          w.m.bindPopup(function () { return cardHTML(w, w.today - F.off); }, { maxWidth: 340, minWidth: 260, autoPanPaddingTopLeft: isMobile() ? [10, 60] : [420, 20], autoPanPaddingBottomRight: isMobile() ? [10, 220] : [20, 20] });
          w.m.on('mouseover', function () { hotItem(w, true); });
          w.m.on('mouseout', function () { hotItem(w, false); });
        }
        waters.push(w); byKey[w.k] = w;
      });
    }

    function icon(b, p) {
      var s = [22, 18, 14, 12, 10][b];
      return L.divIcon({ className: 'pin pin-b' + b + (p === 'gnis' || p === 'agency-approx' ? ' pin-approx' : ''), iconSize: [s, s], iconAnchor: [s / 2, s / 2], popupAnchor: [0, -s / 2 - 2],
        html: '<span class="pin__dot"></span>' + (b === 0 ? '<span class="pin__pulse"></span>' : '') });
    }

    // ---- filtering
    function latest(w, asOfN) {
      for (var i = 0; i < w.hist.length; i++) {
        var e = w.hist[i];
        if (e.n > asOfN) continue;
        if (F.sp && e.sp.indexOf(F.sp) < 0) continue;
        return e;
      }
      return null;
    }
    var filtered = [];
    function apply(first) {
      var q = F.q.trim().toLowerCase();
      var markers = [];
      filtered = [];
      waters.forEach(function (w) {
        var asOfN = w.today - F.off;
        var e = F.st.has(w.stKey) && (F.t === 'all' || w.t === F.t) && (!q || w.hay.indexOf(q) >= 0) ? latest(w, asOfN) : null;
        var n = e ? asOfN - e.n : 1e9;
        if (!e || n > F.d) { w._on = false; return; }
        w._on = true; w._e = e; w._ago = n;
        var b = bucket(n);
        if (w.m) { if (w._b !== b) { w._b = b; w.m.setIcon(icon(b, w.p)); } markers.push(w.m); }
        filtered.push(w);
      });
      cluster.clearLayers();
      cluster.addLayers(markers);
      styleCounties();
      shown = LIMIT;
      renderList();
      if (!first) writeHash();
    }

    function inView(w, b) {
      if (w.ll) return b.contains(w.ll);
      var c = countyCentroid[w.stKey + '|' + w.ck];
      return c ? b.contains(c) : true;
    }
    function renderList() {
      if (!listEl) return;
      var b = map.getBounds().pad(0.02);
      var items = F.vis ? filtered.filter(function (w) { return inView(w, b); }) : filtered.slice();
      if (NEAR) {
        items.forEach(function (w) { w._mi = miles(NEAR, w.ll || countyCentroid[w.stKey + '|' + w.ck] || NEAR); });
        items.sort(function (a, c) { return (a.ll ? 0 : 1) - (c.ll ? 0 : 1) || a._mi - c._mi; });
      } else {
        items.sort(function (a, c) { return a._ago - c._ago || a.n.localeCompare(c.n); });
      }
      var total = items.length;
      var lastGroup = null;
      var html = items.slice(0, shown).map(function (w) {
        var g = NEAR ? null : (w._ago <= 7 ? 'This week' : w._ago <= 30 ? 'Earlier this month' : 'Earlier');
        var head = '';
        if (g && g !== lastGroup) { head = '<li role="presentation"><h3>' + g + '</h3></li>'; lastGroup = g; }
        var e = w._e, b = bucket(w._ago);
        var meta = esc(w.c) + ', ' + esc(w.st) + ' · ' + esc(e.sp.join(', ')) + (e.q ? ' · ' + e.q.toLocaleString('en-US') + ' fish' : '');
        return head + '<li><button type="button" class="item" data-k="' + esc(w.k) + '">' +
          '<span class="item__dot ' + (w.ll ? 'b' + b : 'nogeo') + '" aria-hidden="true"></span>' +
          '<span><span class="item__name">' + esc(w.n) + '</span><span class="item__meta">' + meta + (w.ll ? '' : ' · county only') + '</span></span>' +
          '<span class="item__side"><span class="badge b' + b + '">' + ago(w._ago) + '</span>' +
          (NEAR && w._mi != null ? '<span class="item__dist">' + (w.ll ? '' : '~') + distTxt(w._mi) + '</span>' : '') + '</span></button></li>';
      }).join('');
      if (!total) html = '<li class="empty">No stockings match these filters' + (F.vis ? ' in this part of the map. Zoom out or turn off “Only what’s on the map”.' : '.') + '</li>';
      if (total > shown) html += '<li><button type="button" class="btn btn--ghost btn--sm more" id="more">Show ' + Math.min(LIMIT, total - shown) + ' more</button></li>';
      listEl.innerHTML = html;
      var label = F.d === 7 ? 'this week' : 'in the last ' + F.d + ' days';
      var when = F.off ? ' (as of ' + fmtShort(fromDnum(maxToday() - F.off)) + ')' : '';
      if (countEl) countEl.textContent = total + (total === 1 ? ' water stocked ' : ' waters stocked ') + label + when + (F.vis ? ' on this map view' : '');
      if (liveEl) liveEl.textContent = total + ' results';
    }
    function maxToday() { var m = 0; waters.forEach(function (w) { if (w.today > m) m = w.today; }); return m; }

    // ---- list <-> map sync
    function hotItem(w, on) {
      var el = listEl && listEl.querySelector('[data-k="' + CSS.escape(w.k) + '"]');
      if (el) el.classList.toggle('is-hot', on);
    }
    function hotMarker(w, on) {
      if (!w.m) { var poly = countyPolys[w.stKey + '|' + w.ck]; if (poly) poly.setStyle({ weight: on ? 3 : 1 }); return; }
      var vis = cluster.getVisibleParent(w.m);
      var el = vis && vis._icon;
      if (el) el.classList.toggle('is-hot', on);
    }
    function select(w) {
      if (isMobile() && panel) setSheet('peek');
      if (w.m) {
        var z = Math.max(map.getZoom(), 12);
        var go = function () { cluster.zoomToShowLayer(w.m, function () { w.m.openPopup(); }); };
        if (map.getBounds().contains(w.ll) && map.getZoom() >= 12) go();
        else { map.flyTo(w.ll, z, { duration: reduceMotion ? 0 : 0.7 }); map.once('moveend', go); }
      } else {
        showDetail(w);
        var poly = countyPolys[w.stKey + '|' + w.ck];
        if (poly) map.flyToBounds(poly.getBounds(), Object.assign({ duration: reduceMotion ? 0 : 0.7 }, fitPad()));
      }
    }
    function showDetail(w) {
      if (!detailEl) return;
      detailEl.innerHTML = '<button type="button" class="btn btn--ghost btn--sm detail__back" id="back">← Back to list</button>' + cardHTML(w, w.today - F.off, true);
      detailEl.hidden = false; listEl.hidden = true;
      if (isMobile()) setSheet('half');
      detailEl.querySelector('#back').focus();
    }
    function hideDetail() { if (detailEl) { detailEl.hidden = true; listEl.hidden = false; } }

    if (listEl) {
      listEl.addEventListener('mouseover', function (e) { var b = e.target.closest('.item'); if (b && byKey[b.dataset.k]) hotMarker(byKey[b.dataset.k], true); });
      listEl.addEventListener('mouseout', function (e) { var b = e.target.closest('.item'); if (b && byKey[b.dataset.k]) hotMarker(byKey[b.dataset.k], false); });
      listEl.addEventListener('focusin', function (e) { var b = e.target.closest('.item'); if (b && byKey[b.dataset.k]) hotMarker(byKey[b.dataset.k], true); });
      listEl.addEventListener('focusout', function (e) { var b = e.target.closest('.item'); if (b && byKey[b.dataset.k]) hotMarker(byKey[b.dataset.k], false); });
      listEl.addEventListener('click', function (e) {
        if (e.target.id === 'more') { shown += LIMIT; renderList(); return; }
        var b = e.target.closest('.item');
        if (b && byKey[b.dataset.k]) { e.preventDefault(); select(byKey[b.dataset.k]); }
      });
    }
    if (detailEl) detailEl.addEventListener('click', function (e) { if (e.target.id === 'back') { hideDetail(); } });

    // ---- counties (fallback layer for waters without a point)
    function addCounties(st, cs) {
      cs.forEach(function (c) {
        var poly = L.polygon(c.p, { className: 'county-poly', color: '#1b5d8a', weight: 1, opacity: 0.35, fillOpacity: 0, interactive: true, bubblingMouseEvents: false });
        poly.on('click', function () { countyPopup(st, c, poly); });
        countyPolys[st + '|' + c.k] = poly; poly._st = st; poly._k = c.k; poly._n = c.n;
        countyCentroid[st + '|' + c.k] = L.latLng(c.ll);
        countyLayer.addLayer(poly);
      });
      if (F.vis) renderList();
    }
    function styleCounties() {
      var best = {}, cnt = {}, nogeo = {};
      filtered.forEach(function (w) {
        var k = w.stKey + '|' + w.ck;
        best[k] = Math.min(best[k] == null ? 1e9 : best[k], w._ago);
        cnt[k] = (cnt[k] || 0) + 1; if (!w.ll) nogeo[k] = (nogeo[k] || 0) + 1;
      });
      Object.keys(countyPolys).forEach(function (k) {
        var p = countyPolys[k], a = best[k];
        var fill = (a == null ? 0 : a <= 7 ? 0.28 : a <= 30 ? 0.14 : 0.06) * (map.getZoom() >= 10 ? 0.2 : map.getZoom() >= 8 ? 0.6 : 1);
        p.setStyle({ fillColor: a != null && a <= 7 ? '#e8590c' : '#2f9e6b', fillOpacity: fill, opacity: a == null ? 0.18 : 0.5 });
        p._cnt = cnt[k] || 0; p._nogeo = nogeo[k] || 0;
      });
    }
    function countyPopup(st, c, poly) {
      var ws = filtered.filter(function (w) { return w.stKey === st && w.ck === c.k; });
      var html = '<article class="card"><h3 class="card__title">' + esc(c.n) + '</h3><p class="card__sub">' +
        ws.length + ' stocked ' + (F.d === 7 ? 'this week' : 'in the last ' + F.d + ' days') + '</p><ul class="chips">' +
        ws.slice(0, 12).map(function (w) { return '<li><a class="chip" href="' + w.url + '">' + esc(w.n) + (w.ll ? '' : ' *') + '</a></li>'; }).join('') +
        '</ul>' + (ws.some(function (w) { return !w.ll; }) ? '<p class="card__prec">* No exact location published.</p>' : '') + '</article>';
      L.popup({ maxWidth: 320 }).setLatLng(poly.getBounds().getCenter()).setContent(html).openOn(map);
    }

    // ---- filters UI
    function pressed(group, val) {
      root.querySelectorAll('[data-f="' + group + '"]').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.v === String(val))); });
    }
    function buildSpeciesFilter() {
      var box = root.querySelector('#f-sp');
      if (!box) return;
      var names = Object.keys(species).filter(function (s) { return !/not listed/i.test(s); })
        .sort(function (a, b) { return species[b] - species[a]; }).slice(0, 8);
      box.innerHTML = '<button type="button" class="tog" data-f="sp" data-v="">All</button>' + names.map(function (s) {
        return '<button type="button" class="tog ' + spClass(s) + '" data-f="sp" data-v="' + esc(s) + '">' + fish() + esc(s.replace(/ Trout$/, '')) + '</button>';
      }).join('');
      pressed('sp', F.sp);
    }
    root.addEventListener('click', function (e) {
      var b = e.target.closest('[data-f]');
      if (!b) return;
      var f = b.dataset.f, v = b.dataset.v;
      if (f === 'st') { if (F.st.has(v) && F.st.size > 1) F.st.delete(v); else F.st.add(v); b.setAttribute('aria-pressed', String(F.st.has(v))); }
      else if (f === 'd') { F.d = +v; pressed('d', v); }
      else if (f === 't') { F.t = v; pressed('t', v); }
      else if (f === 'sp') { F.sp = v; pressed('sp', v); }
      var dot = root.querySelector('#fdot'); if (dot) dot.hidden = !(F.sp || F.t !== 'all');
      hideDetail(); apply();
      if (f === 'st' && F.st.size === 1 && !LOCK) {
        var pts = waters.filter(function (w) { return w._on && w.ll; }).map(function (w) { return w.ll; });
        if (pts.length) map.flyToBounds(L.latLngBounds(pts), Object.assign({ maxZoom: 9, duration: reduceMotion ? 0 : 0.8 }, fitPad()));
      }
    });
    if (searchEl) {
      var tmr;
      searchEl.addEventListener('input', function () { clearTimeout(tmr); tmr = setTimeout(function () { F.q = searchEl.value; hideDetail(); apply(); }, 120); });
    }
    if (visEl) visEl.addEventListener('change', function () { F.vis = visEl.checked; renderList(); writeHash(); });

    // ---- near me (on click only; nothing leaves the device)
    var nearBtn = root.querySelector('#near');
    if (nearBtn) nearBtn.addEventListener('click', function () {
      if (NEAR) { NEAR = null; nearBtn.setAttribute('aria-pressed', 'false'); if (youMarker) map.removeLayer(youMarker); renderList(); return; }
      if (!navigator.geolocation) { showMsg('Your browser can’t share a location. Pan the map or search by name instead.'); return; }
      nearBtn.disabled = true;
      navigator.geolocation.getCurrentPosition(function (pos) {
        nearBtn.disabled = false;
        NEAR = [pos.coords.latitude, pos.coords.longitude];
        nearBtn.setAttribute('aria-pressed', 'true');
        if (youMarker) map.removeLayer(youMarker);
        youMarker = L.marker(NEAR, { icon: L.divIcon({ className: 'you', iconSize: [18, 18] }), keyboard: false, interactive: false }).addTo(map);
        var close = filtered.filter(function (w) { return w.ll; }).map(function (w) { return [miles(NEAR, w.ll), w]; })
          .sort(function (a, b) { return a[0] - b[0]; }).slice(0, 8).map(function (x) { return x[1].ll; });
        F.vis = false; if (visEl) visEl.checked = false;
        if (close.length) map.flyToBounds(L.latLngBounds(close.concat([NEAR])), Object.assign({ maxZoom: 11, duration: reduceMotion ? 0 : 0.8 }, fitPad()));
        hideMsg(); renderList();
        if (isMobile()) setSheet('half');
      }, function (err) {
        nearBtn.disabled = false;
        showMsg(err.code === 1
          ? 'No problem — location access is off. You can still pan the map or search by water or town. (If you turn it on later, your location stays on this device.)'
          : 'Couldn’t get your location just now. Try again, or pan the map instead.');
      }, { enableHighAccuracy: false, timeout: 12000, maximumAge: 600000 });
    });
    function showMsg(t) { if (msgEl) { msgEl.textContent = t; msgEl.hidden = false; } }
    function hideMsg() { if (msgEl) msgEl.hidden = true; }

    // ---- timeline replay (last 30 days)
    var tlBtn = root.querySelector('#tl-toggle'), tl = root.querySelector('.timeline'), range = root.querySelector('#tl-range'),
      out = root.querySelector('#tl-out'), play = root.querySelector('#tl-play'), timer = null, raf = 0;
    function setOff(off) {
      F.off = off; range.value = String(30 - off);
      out.textContent = off ? 'Up to ' + fmtShort(fromDnum(maxToday() - off)) : 'Today';
      cancelAnimationFrame(raf); raf = requestAnimationFrame(function () { apply(); });
    }
    function stop() { clearInterval(timer); timer = null; play.setAttribute('aria-label', 'Play'); play.innerHTML = '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>'; }
    if (tlBtn && tl) {
      tlBtn.addEventListener('click', function () {
        var open = !tl.classList.contains('is-open');
        tl.classList.toggle('is-open', open); tlBtn.setAttribute('aria-pressed', String(open));
        if (!open) { stop(); setOff(0); }
      });
      range.addEventListener('input', function () { stop(); setOff(30 - (+range.value)); });
      play.addEventListener('click', function () {
        if (timer) { stop(); return; }
        if (F.off === 0) setOff(30);
        play.setAttribute('aria-label', 'Pause'); play.innerHTML = '<svg viewBox="0 0 24 24"><path d="M7 5h4v14H7zm6 0h4v14h-4z"/></svg>';
        timer = setInterval(function () { if (F.off <= 0) { stop(); return; } setOff(F.off - 1); }, reduceMotion ? 600 : 320);
      });
    }

    // ---- bottom sheet (mobile)
    function setSheet(s) { if (panel) panel.setAttribute('data-sheet', s); var h = root.querySelector('.panel__handle'); if (h) h.setAttribute('aria-expanded', String(s !== 'peek')); }
    var handle = root.querySelector('.panel__handle');
    if (handle && panel) {
      var order = ['peek', 'half', 'full'];
      handle.addEventListener('click', function () {
        if (handle._dragged) { handle._dragged = false; return; }
        var i = order.indexOf(panel.getAttribute('data-sheet') || 'peek'); setSheet(order[(i + 1) % 3]);
      });
      var startY = 0, startT = 0, h0 = 0;
      handle.addEventListener('pointerdown', function (e) {
        startY = e.clientY; h0 = panel.getBoundingClientRect().top; startT = Date.now();
        panel.classList.add('is-dragging'); handle.setPointerCapture(e.pointerId);
      });
      handle.addEventListener('pointermove', function (e) {
        if (!panel.classList.contains('is-dragging')) return;
        var dy = e.clientY - startY; if (Math.abs(dy) > 6) handle._dragged = true;
        var top = Math.max(root.getBoundingClientRect().top + 20, h0 + dy) - root.getBoundingClientRect().top - (root.clientHeight - panel.offsetHeight);
        panel.style.transform = 'translateY(' + Math.max(0, top) + 'px)';
      });
      handle.addEventListener('pointerup', function (e) {
        panel.classList.remove('is-dragging'); panel.style.transform = '';
        if (!handle._dragged) return;
        var dy = e.clientY - startY, v = dy / Math.max(1, Date.now() - startT);
        var i = order.indexOf(panel.getAttribute('data-sheet') || 'peek');
        if (dy < -40 || v < -0.5) i = Math.min(2, i + 1); else if (dy > 40 || v > 0.5) i = Math.max(0, i - 1);
        setSheet(order[i]);
      });
    }

    // ---- URL hash: center/zoom + filters
    function writeHash() {
      var c = map.getCenter(), p = new URLSearchParams();
      p.set('m', c.lat.toFixed(4) + ',' + c.lng.toFixed(4) + ',' + map.getZoom());
      if (!LOCK && F.st.size !== STATES.length) p.set('st', Array.from(F.st).join(','));
      if (F.sp) p.set('sp', F.sp); if (F.d !== 30) p.set('d', F.d); if (F.t !== 'all') p.set('t', F.t);
      if (F.q) p.set('q', F.q); if (!F.vis) p.set('all', '1');
      history.replaceState(null, '', '#' + p.toString());
    }
    function readHash() {
      var p = new URLSearchParams(location.hash.slice(1));
      var m = (p.get('m') || '').split(',').map(Number);
      if (m.length === 3 && m.every(isFinite)) { map.setView([m[0], m[1]], m[2]); F._view = true; }
      if (p.get('st')) { var s = p.get('st').split(',').filter(function (x) { return STATES.indexOf(x) >= 0; }); if (s.length) F.st = new Set(s); }
      if (p.get('sp')) F.sp = p.get('sp');
      if ([7, 30, 90].indexOf(+p.get('d')) >= 0) F.d = +p.get('d');
      if (['lake', 'stream'].indexOf(p.get('t')) >= 0) F.t = p.get('t');
      if (p.get('q')) F.q = p.get('q');
      if (p.get('all') === '1') F.vis = false;
      if (searchEl) searchEl.value = F.q;
      if (visEl) visEl.checked = F.vis;
      pressed('d', F.d); pressed('t', F.t);
      root.querySelectorAll('[data-f="st"]').forEach(function (b) { b.setAttribute('aria-pressed', String(F.st.has(b.dataset.v))); });
    }
    if (panel && isMobile()) setSheet('peek');
  }

  /* ---------- water page mini map ---------- */
  function initMini(el) {
    var map = L.map(el, { scrollWheelZoom: false, zoomControl: true, attributionControl: true });
    map.attributionControl.setPrefix('<a href="https://leafletjs.com">Leaflet</a>');
    tiles(map);
    var ll = el.getAttribute('data-ll');
    if (ll) {
      ll = ll.split(',').map(Number);
      var shape = JSON.parse(el.getAttribute('data-shape') || '[]'), kind = el.getAttribute('data-kind');
      var prec = el.getAttribute('data-prec');
      var layers = [];
      if (shape.length) {
        var opts = { color: '#c2410c', weight: 5, opacity: .85, fillOpacity: .25, className: 'reach' };
        layers.push((kind === 'poly' ? L.polygon(shape, opts) : L.polyline(shape, opts)).addTo(map));
      }
      if (prec === 'gnis' || prec === 'agency-approx') layers.push(L.circle(ll, { radius: 600, color: '#1b5d8a', dashArray: '6 6', weight: 2, fillOpacity: .08 }).addTo(map));
      var b = parseInt(el.getAttribute('data-b'), 10); if (isNaN(b)) b = 2;
      layers.push(L.marker(ll, { title: el.getAttribute('data-label'), alt: el.getAttribute('data-label'),
        icon: L.divIcon({ className: 'pin pin-b' + b, iconSize: [20, 20], iconAnchor: [10, 10], html: '<span class="pin__dot"></span>' }) }).addTo(map));
      var grp = L.featureGroup(layers);
      if (shape.length) map.fitBounds(grp.getBounds(), { padding: [24, 24], maxZoom: 14 }); else map.setView(ll, 13);
    } else {
      var st = el.getAttribute('data-state'), ck = el.getAttribute('data-ck');
      map.setView(JSON.parse(el.getAttribute('data-center')), 8);
      fetch(BASE + '/map/' + st + '-counties.json').then(function (r) { return r.json(); }).then(function (cs) {
        cs.forEach(function (c) {
          if (c.k !== ck) return;
          var p = L.polygon(c.p, { color: '#1b5d8a', weight: 2, fillColor: '#2f9e6b', fillOpacity: .2 }).addTo(map);
          map.fitBounds(p.getBounds(), { padding: [16, 16] });
        });
      }).catch(function () {});
    }
  }
})();
