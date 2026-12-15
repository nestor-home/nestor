import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { db } from "@/mocks/db";
import { server } from "@/mocks/server";
import { renderWithProviders } from "@/test/render";
import { NotificationsDialog } from "./notifications-dialog";

const LAPTOP = "https://fcm.googleapis.com/fcm/send/this-laptop";
const CHROME_ON_MAC =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36";
const SAFARI_ON_IPHONE =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1";

/** A browser with push: its permission prompt, its push manager and the subscription it keeps. */
function browser({ answer = "granted" as NotificationPermission, agent = CHROME_ON_MAC, secure = true } = {}) {
  let kept: { endpoint: string; options: { applicationServerKey: ArrayBuffer | null } } | null = null;
  const asked = vi.fn(async () => answer);
  const subscribe = vi.fn(async ({ applicationServerKey }: { applicationServerKey: Uint8Array }) => {
    kept = {
      endpoint: LAPTOP,
      options: { applicationServerKey: applicationServerKey.buffer as ArrayBuffer },
    };
    const made = kept;
    return {
      ...made,
      toJSON: () => ({ endpoint: made.endpoint, keys: { p256dh: "BCVxsr7N_eNgVRqvHtD0zTZs", auth: "BTBZMqHH6r4T" } }),
      unsubscribe: async () => true,
    };
  });
  const pushManager = {
    subscribe,
    getSubscription: async () =>
      kept && {
        ...kept,
        unsubscribe: async () => {
          kept = null;
          return true;
        },
      },
  };
  const registration = { pushManager };
  vi.stubGlobal("isSecureContext", secure);
  vi.stubGlobal("PushManager", class {});
  vi.stubGlobal("Notification", { permission: "default", requestPermission: asked });
  define("userAgent", agent);
  define("serviceWorker", { ready: Promise.resolve(registration), getRegistration: async () => registration });
  return { asked, subscribe, subscribed: () => kept?.endpoint ?? null };
}

const defined: string[] = [];
function define(name: string, value: unknown) {
  Object.defineProperty(navigator, name, { value, configurable: true });
  defined.push(name);
}

afterEach(() => {
  for (const name of defined.splice(0)) Reflect.deleteProperty(navigator, name);
});

async function open() {
  await renderWithProviders(<NotificationsDialog open onOpenChange={() => {}} />);
  return screen.findByRole("dialog", { name: "Notifications" });
}

describe("notifications on the person's devices", () => {
  it("asks the browser only on a click, then lists this device as one that takes them", async () => {
    const user = userEvent.setup();
    const laptop = browser();
    const dialog = await open();
    const turnOn = await within(dialog).findByRole("button", { name: "Turn on for this device" });
    expect(laptop.asked).not.toHaveBeenCalled();

    await user.click(turnOn);

    expect(await within(dialog).findByText("On for this device")).toBeVisible();
    expect(laptop.asked).toHaveBeenCalledOnce();
    const key = laptop.subscribe.mock.calls[0]?.[0].applicationServerKey;
    expect(key?.length).toBe(65);
    expect(within(dialog).getByText("This device")).toBeVisible();
    expect(db.push.find((d) => d.endpoint === LAPTOP)).toMatchObject({
      account_id: "acc-mathis",
      label: "Chrome · Mac",
    });
  });

  it("turns this device off: the browser forgets it and so does Nestor", async () => {
    const user = userEvent.setup();
    const laptop = browser();
    const dialog = await open();
    await user.click(await within(dialog).findByRole("button", { name: "Turn on for this device" }));
    await user.click(await within(dialog).findByRole("button", { name: "Turn off on this device" }));

    expect(await within(dialog).findByRole("button", { name: "Turn on for this device" })).toBeVisible();
    expect(laptop.subscribed()).toBeNull();
    expect(db.push.some((d) => d.endpoint === LAPTOP)).toBe(false);
  });

  it("turns off another of the person's devices", async () => {
    const user = userEvent.setup();
    browser();
    const dialog = await open();
    await user.click(await within(dialog).findByRole("button", { name: "Turn off notifications on Safari · iPhone" }));

    expect(await within(dialog).findByText("No device takes your notifications yet.")).toBeVisible();
    expect(db.push.filter((d) => d.account_id === "acc-mathis")).toEqual([]);
  });

  it("says nothing was turned on when the person refuses", async () => {
    const user = userEvent.setup();
    const laptop = browser({ answer: "denied" });
    const dialog = await open();
    await user.click(await within(dialog).findByRole("button", { name: "Turn on for this device" }));

    expect(await within(dialog).findByText(/Notifications were refused/)).toBeVisible();
    expect(laptop.subscribe).not.toHaveBeenCalled();
    expect(db.push.some((d) => d.endpoint === LAPTOP)).toBe(false);
  });

  it.each([
    [{ secure: false }, /need the admin on an https address/],
    [{ agent: SAFARI_ON_IPHONE }, /only reach the admin added to the home screen/],
  ])("explains why this browser cannot take them (%o)", async (setup, why) => {
    browser(setup);
    const dialog = await open();
    expect(await within(dialog).findByText(why)).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Turn on for this device" })).not.toBeInTheDocument();
  });

  it("explains that the instance cannot send them without its key", async () => {
    browser();
    server.use(http.get("/api/v1/push", () => HttpResponse.json({ public_key: null, unavailable: "no_secret_key" })));
    const dialog = await open();
    expect(await within(dialog).findByText(/need the instance key \(NESTOR_SECRET_KEY\)/)).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Turn on for this device" })).not.toBeInTheDocument();
  });
});
