const CACHE = "fleet-driver-v4";
const SHELL = "/driver/shell/";
const ASSETS = [
  "/static/fleet/styles.css", "/static/fleet/driver.js", "/static/fleet/queue.js", "/static/fleet/driver-view.js",
  "/static/fleet/icon-192.png", "/static/fleet/icon-512.png", "/static/fleet/manifest.webmanifest",
];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll([SHELL, ...ASSETS].map((path) => new Request(path, {cache: "reload"})));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith("fleet-driver-") && key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (event.request.mode === "navigate" && url.pathname === "/driver/") {
    event.respondWith(fetch(event.request).catch(async () => (await caches.match(SHELL)) || Response.error()));
  } else if (ASSETS.includes(url.pathname)) {
    event.respondWith(fetch(event.request).catch(async () => (await caches.match(url.pathname)) || Response.error()));
  }
});
