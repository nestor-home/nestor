import { renderHook } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/mocks/server";
import { useViewingThread, VIEWING_EVERY_MS } from "./push";

/** Every word the page sends that the thread is in front of the person. */
function told(): { count: number } {
  const said = { count: 0 };
  server.use(
    http.post("/api/v1/chat/viewing", () => {
      said.count += 1;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return said;
}

function shown(visible: boolean, focused: boolean) {
  Object.defineProperty(document, "visibilityState", { value: visible ? "visible" : "hidden", configurable: true });
  vi.spyOn(document, "hasFocus").mockReturnValue(focused);
}

afterEach(() => {
  Reflect.deleteProperty(document, "visibilityState");
  vi.useRealTimers();
});

describe("the page of the thread says when it is in front of the person", () => {
  it("on opening, then every 20 seconds, then no more once it is left", async () => {
    vi.useFakeTimers();
    const said = told();
    shown(true, true);
    const page = renderHook(() => useViewingThread());
    await vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS * 2);
    expect(said.count).toBe(3);
    page.unmount();
    await vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS * 2);
    expect(said.count).toBe(3);
  });

  it("not while hidden or behind another window, and again as soon as it is back in front", async () => {
    vi.useFakeTimers();
    const said = told();
    shown(false, false);
    renderHook(() => useViewingThread());
    await vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS);
    expect(said.count).toBe(0);
    shown(true, true);
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
    expect(said.count).toBe(1);
  });
});
