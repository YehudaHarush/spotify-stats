// Shows saved pages at once, also while the server is still waking up. app.js then refreshes
// them in the background. The pages stay in this browser and are deleted at logout.
const VERSION = "__VERSION__";
const FILES = `files-${VERSION}`;
const PAGES = `pages-${VERSION}`;
const START = ["app.css", "recap.css", "records.css", "app.js"].map((name) => `/static/${name}?v=${VERSION}`);

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(FILES).then((cache) => cache.addAll(START)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys()
    .then((names) => Promise.all(names.filter((n) => n !== FILES && n !== PAGES).map((n) => caches.delete(n))))
    .then(() => self.clients.claim()));
});

async function file(request) {
  const cache = await caches.open(FILES);
  const saved = await cache.match(request);
  if (saved) return saved;
  const response = await fetch(request);
  if (response.ok) cache.put(request, response.clone());
  return response;
}

async function page(request) {
  const saved = await (await caches.open(PAGES)).match(request.url);
  return saved || fetch(request);
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== location.origin) return;
  if (url.searchParams.get("v") === VERSION || url.pathname.startsWith("/static/fonts/")) {
    event.respondWith(file(request));
  } else if (request.mode === "navigate" && request.cache !== "no-cache" && request.cache !== "reload") {
    event.respondWith(page(request)); // app.js decides which pages are saved
  }
});
