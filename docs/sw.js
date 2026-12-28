// Service worker — network-first so page updates always reach you when online,
// with cached fallback for offline (e.g. on the train). Bump CACHE to force a
// refresh whenever you change the app shell.
const CACHE = "scout-v14";
const SHELL = ["./", "./index.html", "./barns.html", "./sleepers.html", "./scout.css?v=7", "./fonts/inter-tight.woff2", "./fonts/archivo-wide.woff2", "./shared.js?v=5", "./sync-config.js?v=1", "./together.js?v=1", "./icon-180.png", "./icon-192.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", e => {
  const req = e.request;
  // icons and the plan map rarely change: cache-first. The plan's address carries a version.
  // The shared list is never cached here: it holds private comments, and goes stale. The page keeps its own copy.
  if (/googleapis\.com|firebaseio\.com|firebasedatabase\.app/.test(new URL(req.url).hostname) || req.method !== "GET") return;
  const isImage = req.url.endsWith(".png") || req.url.endsWith(".woff2") || req.url.includes("/plan.dat");
  if (isImage) {
    // icons rarely change — cache-first is fine
    e.respondWith(caches.match(req).then(r => r || fetch(req).then(n => {
      if (n.ok) { const copy = n.clone(); caches.open(CACHE).then(c => c.put(req, copy)); }
      return n; })));
    return;
  }
  // everything else (HTML, JSON) — network-first, fall back to cache offline
  e.respondWith(
    fetch(req).then(r => {
      const copy = r.clone();
      caches.open(CACHE).then(c => c.put(req, copy));
      return r;
    }).catch(() => caches.match(req))
  );
});
