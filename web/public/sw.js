/*
 * The admin's service worker: it shows the notifications Nestor sends (Web Push) and opens the thread on a click.
 * Nothing else: no page is cached, so that every build reaches the browser at once.
 *
 * A notification is the server's, already in the reader's language: { title, body, url, tag }. None shows while the
 * thread is in front of the person, who reads the message as it arrives.
 */

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

const looking = async (url) => {
  const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  return windows.some((w) => w.focused && w.visibilityState === "visible" && new URL(w.url).pathname === url);
};

self.addEventListener("push", (event) => {
  if (!event.data) return;
  const { title, body, url, tag } = event.data.json();
  event.waitUntil(
    (async () => {
      if (await looking(url)) return;
      await self.registration.showNotification(title, {
        body,
        tag,
        renotify: true,
        icon: "/icon-192.png",
        badge: "/icon-192.png",
        data: { url },
      });
    })(),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = event.notification.data?.url ?? "/";
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      const open = windows.find((w) => new URL(w.url).origin === self.location.origin);
      if (open) {
        await open.focus();
        // a window the worker does not control yet cannot be led elsewhere: the thread opens in a new one
        if (new URL(open.url).pathname !== url) await open.navigate(url).catch(() => self.clients.openWindow(url));
        return;
      }
      await self.clients.openWindow(url);
    })(),
  );
});
