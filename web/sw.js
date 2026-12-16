/* Orbitly service worker: network first, so you always get the latest,
   with the last good copy as a fallback when the server cannot be reached. */
const CACHE = 'orbitly-v12';
const SHELL = ['/', '/style.css', '/app.js', '/manifest.webmanifest', '/icon.svg', '/icon-192.png', '/icon-512.png', '/fonts/DMSans-Variable.woff', '/fonts/Inter-Digits-Light.woff', '/fonts/Inter-Digits-Regular.woff'];

const STATIC = new Set(SHELL.concat(['/index.html']));

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  const url = new URL(request.url);
  // Only the app's own files are kept. Anything personal (shifts, meetings, exports, sign-in) goes straight
  // to the server and is never copied, so nothing stays on a shared phone after sign-out.
  if (request.method !== 'GET' || url.origin !== self.location.origin || !STATIC.has(url.pathname)) return;
  event.respondWith(
    fetch(request)
      .then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(request, copy));
        }
        return response;
      })
      .catch(() => caches.match(request)),
  );
});
