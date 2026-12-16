import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/mocks/server";
import { testQueryClient } from "@/test/render";
import { useViewingThread, VIEWING_EVERY_MS } from "./push";

const PHONE = {
  id: "d1",
  label: "Chrome · Android",
  endpoint: "https://push.example/d1",
  created_at: "",
  last_success_at: null,
};

/** Every word the page sends that the thread is in front of the person, who has `devices` to ring. */
function told(devices: unknown[] = [PHONE]): { count: number } {
  const said = { count: 0 };
  server.use(
    http.get("/api/v1/push/devices", () => HttpResponse.json(devices)),
    http.post("/api/v1/chat/viewing", () => {
      said.count += 1;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return said;
}

function viewing(inFront: boolean) {
  const client = testQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(({ front }) => useViewingThread(front), { initialProps: { front: inFront }, wrapper });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("the page of the thread says when it is in front of the person", () => {
  it("as it comes in front, then every 20 seconds, then no more once it is left", async () => {
    vi.useFakeTimers();
    const said = told();
    const page = viewing(true);
    await act(() => vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS * 2));
    expect(said.count).toBe(3);
    page.unmount();
    await act(() => vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS * 2));
    expect(said.count).toBe(3);
  });

  it("not while it is not in front, and again as soon as it is back", async () => {
    vi.useFakeTimers();
    const said = told();
    const page = viewing(false);
    await act(() => vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS));
    expect(said.count).toBe(0);
    act(() => page.rerender({ front: true }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(said.count).toBe(1);
  });

  it("never for a person with no device to ring", async () => {
    vi.useFakeTimers();
    const said = told([]);
    viewing(true);
    await act(() => vi.advanceTimersByTimeAsync(VIEWING_EVERY_MS * 2));
    expect(said.count).toBe(0);
  });
});
