/* God View service worker: Web Push only. No offline cache and no fetch interception: private HTML/API
   always comes straight from the hub. Served from the root so a tap can deep-link to any agent. */
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('push', event => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    data = { body: event.data ? event.data.text() : '' };
  }
  const title = data.title || 'God View';
  const eventName = data.event || '';
  const pane = data.pane || '';
  const tag = data.tag || (pane ? ((eventName || 'agent') + ':' + pane) : 'godview');
  const options = {
    body: data.body || 'Something needs your attention in God View',
    tag: tag,
    renotify: true,
    data: { url: data.url || '/godview', pane: pane, view: data.view || '', event: eventName },
    icon: '/icons/icon-192.png',
    badge: '/icons/icon-192.png',
    actions: eventName === 'blocked' ? [{ action: 'open', title: 'Review' }, { action: 'dismiss', title: 'Dismiss' }] : []
  };
  event.waitUntil((async () => {
    try {                                   // one live notification per tag/pane: replace instead of stacking
      const old = await self.registration.getNotifications();
      for (const n of old) {
        if (n.tag === tag) n.close();
      }
    } catch (e) { /* notification list is best-effort */ }
    await self.registration.showNotification(title, options);
  })());
});

self.addEventListener('message', event => {
  const msg = event.data || {};
  if (msg.type !== 'gv-close' || !msg.pane) return;
  event.waitUntil(self.registration.getNotifications().then(list => {
    for (const n of list) {
      if (n.data && n.data.pane === msg.pane && n.data.event === 'blocked') n.close();
    }
  }).catch(() => {}));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  if (event.action === 'dismiss') return;
  const data = event.notification.data || {};
  let target;
  try {
    target = new URL(data.url || '/godview', self.location.origin);
    if (target.origin !== self.location.origin) target = new URL('/godview', self.location.origin);
  } catch (e) {
    target = new URL('/godview', self.location.origin);
  }
  // from a phone, an alert should open the phone-first page (the pocket), not the desktop God View
  const phone = /Android|iPhone|iPad|iPod|Mobile/i.test((self.navigator && self.navigator.userAgent) || '');
  if (phone && target.pathname === '/godview') target.pathname = '/godview/pocket';
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of wins) {
      try {
        const u = new URL(client.url);
        if (u.origin === self.location.origin && (u.pathname === '/godview' || u.pathname.startsWith('/godview/'))) {
          client.postMessage({ type: 'gv-open', pane: data.pane || '', view: data.view || '',
                               event: data.event || '', url: target.href });
          return client.focus();
        }
      } catch (e) { /* ignore a client with an odd URL */ }
    }
    return self.clients.openWindow(target.href);
  })());
});
