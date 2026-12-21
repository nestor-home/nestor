/**
 * The page's live stream tells the server whether the thread is in front of the person: at once, then again and again
 * while it is (the server forgets it otherwise, for a page frozen in the background cannot say it stopped), and that
 * it is not as soon as it is not.
 */
import { act } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/api";
import { fakeStream, renderWithProviders } from "@/test/render";
import { LiveProvider, useViewing } from "./live";

let hide: () => void = () => undefined;

function Thread() {
  const [inFront, setInFront] = useState(true);
  hide = () => setInFront(false);
  useViewing(inFront);
  return null;
}

afterEach(() => {
  vi.useRealTimers();
});

it("says the thread is in front again and again while it is, and at once when it no longer is", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const said = vi.spyOn(api, "viewing").mockResolvedValue(undefined);
  await renderWithProviders(
    <LiveProvider stream={fakeStream()}>
      <Thread />
    </LiveProvider>,
  );
  expect(said.mock.calls).toEqual([["page-test", true]]);

  act(() => vi.advanceTimersByTime(40_000));
  expect(said.mock.calls.map(([, viewing]) => viewing)).toEqual([true, true, true]);
  act(() => hide());
  act(() => vi.advanceTimersByTime(40_000));
  expect(said.mock.calls.map(([, viewing]) => viewing)).toEqual([true, true, true, false]);
});
