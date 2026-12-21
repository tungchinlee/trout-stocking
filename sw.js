// trout-stocking service worker, build 20261221073702
const SHELL_CACHE = "shell-20261221073702";
const PAGE_CACHE = "pages-v1";
const SHELL = ["/trout-stocking/", "/trout-stocking/offline/", "/trout-stocking/assets/app.css", "/trout-stocking/assets/app.js", "/trout-stocking/manifest.webmanifest", "/trout-stocking/assets/icon-192.png", "/trout-stocking/assets/icon-512.png", "/trout-stocking/assets/vendor/leaflet/leaflet.js", "/trout-stocking/assets/vendor/leaflet/leaflet.css", "/trout-stocking/assets/vendor/markercluster/leaflet.markercluster.js", "/trout-stocking/assets/vendor/markercluster/MarkerCluster.css"];
const OFFLINE = "/trout-stocking/offline/";
const MAX_PAGES = 30;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((k) => k.startsWith("shell-") && k !== SHELL_CACHE).map((k) => caches.delete(k))
  )).then(() => self.clients.claim()));
});

async function trim(cache) {
  const keys = await cache.keys();
  for (let i = 0; i < keys.length - MAX_PAGES; i++) await cache.delete(keys[i]);
}

async function networkFirst(request) {
  const cache = await caches.open(PAGE_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) {
      await cache.delete(request);          // re-insert so the key order tracks "last viewed"
      await cache.put(request, response.clone());
      trim(cache);
    }
    return response;
  } catch (err) {
    return (await cache.match(request)) || (await caches.match(request)) || (await caches.match(OFFLINE));
  }
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const u = new URL(req.url);
  if (req.method !== "GET" || u.origin !== self.location.origin) return;
  // Map tiles are cross-origin and never cached here (tile.openstreetmap.org does not allow offline use).
  if (/\.(ics|xml)$/.test(u.pathname) || u.pathname.endsWith("/health.json")) return;
  if (req.mode === "navigate" || u.pathname.endsWith("/") || u.pathname.endsWith(".html") || u.pathname.includes("/map/")) {
    event.respondWith(networkFirst(req));
    return;
  }
  event.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
});
