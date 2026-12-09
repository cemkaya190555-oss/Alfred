const C = 'alfred-v2';
const KABUK = ['./', './index.html', './manifest.json', './icon-192.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(C).then(c => c.addAll(KABUK))); self.skipWaiting(); });
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k)))));
  self.clients.claim();
});
// Önce ağ, internet yoksa önbellek: güncellemeler hemen görünür, çevrimdışı da açılır.
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin) return;
  const anahtar = u.origin + u.pathname;
  // HTTP önbelleğini atla: GitHub Pages dosyaları 10 dk önbelleğe aldırıyor, yeni sürüm hemen gelsin
  e.respondWith(fetch(e.request, { cache: 'no-cache' }).then(r => {
    if (r.ok) { const k = r.clone(); caches.open(C).then(c => c.put(anahtar, k)); }
    return r;
  }).catch(() => caches.match(anahtar).then(r => r || caches.match('./index.html'))));
});
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (x) { d = { title: 'Alfred', body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'Alfred', {
    body: d.body || '', icon: 'icon-192.png', badge: 'icon-192.png', tag: 'okx' + Date.now(), data: { url: d.url || './#trade' }
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const u = (e.notification.data && e.notification.data.url) || './#trade';
  e.waitUntil(clients.matchAll({ type: 'window', includeUncontrolled: true }).then(ws => {
    for (const w of ws) { if ('focus' in w) { w.navigate(u).catch(() => {}); return w.focus(); } }
    return clients.openWindow(u);
  }));
});
