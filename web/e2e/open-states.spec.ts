import type { Locator, Page } from "@playwright/test";
import { expect, test } from "./clock";
import { tabStaysInside } from "./settle";

/**
 * The open state of each composite widget, in a real browser and both themes: exactly one item
 * highlighted, the pointer moves the highlight, and a dialog keeps Tab inside it.
 */
async function oneHighlighted(items: Locator, attribute: string) {
  const marked = items.locator(`xpath=self::*[@${attribute} and not(@${attribute}="false")]`);
  await expect(marked).toHaveCount(1);
  return marked;
}

async function hoverMoves(_page: Page, items: Locator, attribute: string) {
  const before = await (await oneHighlighted(items, attribute)).textContent();
  const count = await items.count();
  for (let i = 0; i < count; i++) {
    const item = items.nth(i);
    if ((await item.textContent()) === before) continue;
    await item.hover();
    await expect(await oneHighlighted(items, attribute)).toHaveText(((await item.textContent()) ?? "").trim());
    return;
  }
  throw new Error(`no item besides the highlighted one (${before}) to hover`);
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => sessionStorage.clear());
});

test("select", async ({ page }, info) => {
  await page.goto("/accounts/acc-lea");
  await page.getByRole("combobox").first().click();
  const options = page.getByRole("listbox").getByRole("option");
  await page.keyboard.press("ArrowDown");
  await hoverMoves(page, options, "data-highlighted");
  await page.screenshot({ path: info.outputPath("select.png") });
});

test("combobox", async ({ page }, info) => {
  await page.goto("/connections/catalogue?connect=imap");
  await page.getByRole("combobox", { name: "Account of" }).click();
  const options = page.getByRole("listbox").getByRole("option");
  await page.keyboard.press("ArrowDown");
  await hoverMoves(page, options, "data-highlighted");
  await page.screenshot({ path: info.outputPath("combobox.png") });
});

test("command palette", async ({ page }, info) => {
  await page.goto("/journal");
  await expect(page.getByRole("navigation", { name: "Sections" })).toBeVisible();
  await page.keyboard.press("ControlOrMeta+k");
  const items = page.getByRole("dialog").locator("[cmdk-item]");
  await hoverMoves(page, items, "data-selected");
  await page.screenshot({ path: info.outputPath("command.png") });
});

test("dropdown menu", async ({ page }, info) => {
  await page.goto("/journal");
  await page.getByRole("button", { name: /Account menu/ }).click();
  const items = page.getByRole("menu").locator("[role=menuitem], [role=menuitemradio]");
  await page.keyboard.press("ArrowDown");
  await hoverMoves(page, items, "data-highlighted");
  await page.screenshot({ path: info.outputPath("dropdown.png") });
});

test("popover with a command list", async ({ page }, info) => {
  await page.goto("/journal");
  await page.getByRole("button", { name: /^Person/ }).click();
  const items = page.getByRole("dialog", { name: "Person" }).locator("[cmdk-item]");
  await hoverMoves(page, items, "data-selected");
  await page.screenshot({ path: info.outputPath("popover.png") });
});

test("a dialog keeps Tab inside it and gives focus back on Escape", async ({ page }) => {
  await page.goto("/accounts");
  const open = page.getByRole("button", { name: "Invite…" });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "Invite someone" });
  await tabStaysInside(page, dialog, 12);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(open).toBeFocused();
});
