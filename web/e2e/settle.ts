import type { Locator, Page } from "@playwright/test";
import { expect } from "@playwright/test";

/** Once `target` and what it holds have finished moving (an opening transition): measured then, never by a delay.
 *  Base UI marks a popup with `data-starting-style` until its transition begins, before any animation exists.
 *  Endless animations (a pulse, a spinner) are left out: they never finish. */
export async function settled(target: Locator) {
  await expect(target).toBeVisible();
  await expect
    .poll(() =>
      target.evaluate(
        (element) =>
          element.querySelector("[data-starting-style]") === null && !element.hasAttribute("data-starting-style"),
      ),
    )
    .toBe(true);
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
