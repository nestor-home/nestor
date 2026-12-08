import type { Locator, Page } from "@playwright/test";
import { expect } from "@playwright/test";

/** Once `target` and what it holds have finished moving (an opening transition): measured then, never by a delay.
 *  Endless animations (a pulse, a spinner) are left out: they never finish. */
export async function settled(target: Locator) {
  await target.evaluate((element) =>
    Promise.all(
      element
        .getAnimations({ subtree: true })
        .filter((animation) => animation.effect?.getComputedTiming().iterations !== Number.POSITIVE_INFINITY)
        .map((animation) => animation.finished.catch(() => undefined)),
    ),
  );
}

/** Tab `times` times: focus comes back inside `dialog` after each press. Base UI's focus guards, just outside it,
 *  send focus back in on the next frame, so each press waits for focus to be inside before the next. */
export async function tabStaysInside(page: Page, dialog: Locator, times: number) {
  for (let i = 0; i < times; i++) {
    await page.keyboard.press("Tab");
    await expect.poll(() => dialog.evaluate((d) => d.contains(document.activeElement))).toBe(true);
  }
}
