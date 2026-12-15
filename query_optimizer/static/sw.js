// Service worker: shows push notifications even when the dashboard tab is closed (browser must be running).
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = {title: 'Query Optimizer', body: e.data ? e.data.text() : ''}; }
  e.waitUntil(self.registration.showNotification(d.title || 'Query Optimizer', {
    body: d.body || '', tag: d.tag || undefined, data: d, renotify: !!d.tag,
    requireInteraction: d.severity === 'critical',
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/';
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    for (const c of list) {
      if (c.url.startsWith(self.location.origin)) { c.postMessage({type: 'open-notification', url}); return c.focus(); }
    }
    return self.clients.openWindow(url);
  }));
});
