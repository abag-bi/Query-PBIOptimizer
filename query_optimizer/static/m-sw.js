// QOA app telefono (v8.2): notifiche push e copia offline della pagina. Scope: /m/
const CACHE = 'qoa-m-v950';
const SHELL = ['/m/', '/m/tools.js', '/m/manifest.webmanifest', '/m/icon-192.png', '/m/icon.svg'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).catch(() => {}).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('qoa-m-') && k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim())));

// Pagina: prima la rete (sempre la versione aggiornata), senza rete l'ultima copia. Le API non passano dalla cache:
// gli eventi offline li tiene la pagina stessa nel registro del telefono (IndexedDB).
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== self.location.origin || !SHELL.includes(u.pathname)) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok && !r.redirected) { const cp = r.clone(); caches.open(CACHE).then(c => c.put(e.request, cp)); }
    return r;
  }).catch(() => caches.match(e.request, {ignoreSearch: true})));
});

// Registro condiviso con la pagina (stesso database): un avviso arrivato ad app chiusa viene registrato lo stesso.
function logPush(d) {
  if (!d || !d.anomaly_id) return Promise.resolve();
  return new Promise(ok => {
    const q = indexedDB.open('qoa-registro', 2);
    q.onupgradeneeded = () => { const db = q.result; if (!db.objectStoreNames.contains('ev')) { const s = db.createObjectStore('ev', {keyPath: 'key'}); s.createIndex('ts', 'ts'); }
      if (!db.objectStoreNames.contains('kv')) db.createObjectStore('kv'); };
    q.onerror = () => ok();
    q.onsuccess = () => {
      const db = q.result, t = db.transaction('ev', 'readwrite'), s = t.objectStore('ev'), key = 's' + d.anomaly_id, g = s.get(key);
      g.onsuccess = () => { if (!g.result) s.put({key, id: d.anomaly_id, ts: Date.now() / 1000, kind: d.kind || '', severity: d.severity || 'info',
        title: String(d.title || '').replace(/^⚠\s*[^:]*:\s*/, ''), what: d.body || '', via: 'push'}); };
      t.oncomplete = () => { db.close(); ok(); }; t.onerror = () => { db.close(); ok(); };
    };
  });
}

self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = {title: 'QOA', body: e.data ? e.data.text() : ''}; }
  const url = d.murl || d.url || '/m/';
  e.waitUntil(Promise.all([
    self.registration.showNotification(d.title || 'QOA', {
      body: d.body || '', tag: d.tag || undefined, renotify: !!d.tag, data: {...d, url},
      icon: '/m/icon-192.png', badge: '/m/icon-192.png',
      requireInteraction: d.severity === 'critical', vibrate: d.severity === 'critical' ? [200, 100, 200, 100, 400] : [150],
    }),
    logPush(d),
    self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => list.forEach(c => c.postMessage({type: 'push', data: d}))),
  ]));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  let url = (e.notification.data && e.notification.data.url) || '/m/';
  if (!url.startsWith('/m')) url = '/m/';
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    for (const c of list) {
      if (new URL(c.url).pathname.startsWith('/m')) { c.postMessage({type: 'open', url}); return c.focus(); }
    }
    return self.clients.openWindow(url);
  }));
});
