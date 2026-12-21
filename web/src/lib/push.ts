/**
 * This browser and Web Push: whether it can take Nestor's notifications, and subscribing it with the key the server
 * gives. The service worker (`public/sw.js`, registered by `main.tsx` in a build) shows every one it receives; the
 * server sends none while one of the person's pages has the thread in front of them (`useViewing`), and what rang is
 * closed once the thread is read on any of their devices (`closeNotifications`).
 */

/** Close what rang on this device: the thread was read, here or on another of the person's devices. */
export async function closeNotifications(): Promise<void> {
  if (!("serviceWorker" in navigator)) return;
  const registration = await navigator.serviceWorker.getRegistration();
  for (const notification of (await registration?.getNotifications()) ?? []) notification.close();
}

/** Why this browser cannot take notifications. */
export type Blocked =
  | "insecure" // not https (nor localhost): browsers keep push to secure pages
  | "home-screen" // an iPhone or an iPad: only the app added to the home screen takes them
  | "unsupported" // no push in this browser (an iPhone before iOS 16.4)
  | "denied"; // the person refused notifications to this site: only the browser's settings undo it

const apple = () =>
  /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.userAgent.includes("Mac") && navigator.maxTouchPoints > 1);

/** Opened from the home screen rather than in a tab. */
const installed = () =>
  window.matchMedia?.("(display-mode: standalone)").matches ||
  (navigator as Navigator & { standalone?: boolean }).standalone === true;

export function blocked(): Blocked | null {
  if (!window.isSecureContext) return "insecure";
  if (apple() && !installed()) return "home-screen";
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window))
    return "unsupported";
  if (Notification.permission === "denied") return "denied";
  return null;
}

/** The subscription of this browser, if it has one. */
async function subscription(): Promise<PushSubscription | null> {
  if (!("serviceWorker" in navigator)) return null;
  const registration = await navigator.serviceWorker.getRegistration();
  return (await registration?.pushManager.getSubscription()) ?? null;
}

/** The address this browser takes notifications at, to know itself among the person's devices. */
export async function endpoint(): Promise<string | null> {
  return (await subscription())?.endpoint ?? null;
}

const bytes = (base64url: string) => {
  const text = atob(base64url.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(text, (c) => c.charCodeAt(0));
};

/**
 * Asks the person (the browser's own prompt: only ever from their click), then subscribes this browser with the
 * server's key. `"denied"` when they refused.
 */
export async function subscribe(publicKey: string): Promise<PushSubscriptionJSON | "denied"> {
  if ((await Notification.requestPermission()) !== "granted") return "denied";
  const registration = await navigator.serviceWorker.ready;
  const kept = await registration.pushManager.getSubscription();
  // subscribed with another key (another instance on this address): only the server's own will be heard
  if (kept && !same(kept.options.applicationServerKey, publicKey)) await kept.unsubscribe();
  const made = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: bytes(publicKey),
  });
  return made.toJSON();
}

function same(key: ArrayBuffer | null, publicKey: string): boolean {
  if (!key) return false;
  const wanted = bytes(publicKey);
  const had = new Uint8Array(key);
  return had.length === wanted.length && had.every((b, i) => b === wanted[i]);
}

/** This browser stops taking notifications. */
export async function unsubscribe(): Promise<void> {
  await (await subscription())?.unsubscribe();
}

/** What the person knows this device by: its browser and its system, as their names go (never translated). */
export function browserName(agent = navigator.userAgent): string {
  const browser = /Edg\//.test(agent)
    ? "Edge"
    : /Firefox\/|FxiOS/.test(agent)
      ? "Firefox"
      : /Chrome\/|CriOS/.test(agent)
        ? "Chrome"
        : /Safari\//.test(agent)
          ? "Safari"
          : null;
  const system = /iPhone/.test(agent)
    ? "iPhone"
    : /iPad/.test(agent)
      ? "iPad"
      : /Android/.test(agent)
        ? "Android"
        : /Mac OS X|Macintosh/.test(agent)
          ? "Mac"
          : /Windows/.test(agent)
            ? "Windows"
            : /Linux|CrOS/.test(agent)
              ? "Linux"
              : null;
  return [browser, system].filter(Boolean).join(" · ");
}
