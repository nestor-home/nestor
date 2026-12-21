import { expect, test } from "./clock";

/** The thread in a real browser: writing with @ tags, the answer coming whole at the bottom, and stopping it. */
test.describe("the thread", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/chat");
    await page.evaluate(() => sessionStorage.clear());
    await page.goto("/chat");
  });

  test("a message names with @ as tags, stays at the bottom, and the answer comes whole under it", async ({ page }) => {
    const editor = page.getByRole("textbox", { name: "Message Richie" });
    await editor.click();
    await page.keyboard.type("ask @cod");
    await expect(page.getByRole("button", { name: /codex/ })).toBeVisible();
    await page.keyboard.press("Enter");
    await page.keyboard.type("to update the SDK, then check @outl");
    await page.keyboard.press("Tab");
    await expect(editor.getByText("mathis.martin@outlook.com")).toBeVisible();
    await page.keyboard.press("Enter");

    const thread = page.getByRole("list", { name: "Messages with Richie" });
    const sent = thread.getByRole("listitem").filter({ hasText: "ask codex to update the SDK" });
    await expect(sent).toBeInViewport();
    await expect(sent).toContainText("mathis.martin@outlook.com");
    const answer = page.getByText("It's in hand; I'll come back here when it's done.");
    await expect(answer).toBeInViewport();
    await expect(sent).toBeInViewport(); // the view stayed at the bottom
  });

  test("Stop abandons the answer being written: nothing of it shows", async ({ page }) => {
    const editor = page.getByRole("textbox", { name: "Message Richie" });
    await editor.click();
    await page.keyboard.type("what can you do?");
    await page.keyboard.press("Enter");
    const stop = page.getByRole("button", { name: "Stop" });
    await expect(stop).toBeVisible();
    await stop.click();
    await expect(page.getByRole("button", { name: "Record a voice message" })).toBeVisible();
    await expect(page.getByRole("status", { name: /Richie/ })).toHaveCount(0);
    await expect(page.getByText("Here is what I can do")).toHaveCount(0);
  });
    await editor.click();
    await page.keyboard.type("what can you do?");
    await page.keyboard.press("Enter");
    const stop = page.getByRole("button", { name: "Stop" });
    await expect(stop).toBeVisible();
    await expect(page.getByText("Here is what I can do")).toBeVisible();
    await stop.click();
    await expect(page.getByText("Stopped")).toBeVisible();
    await expect(page.getByRole("button", { name: "Record a voice message" })).toBeVisible();
  });
});
