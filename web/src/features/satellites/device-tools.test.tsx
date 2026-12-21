import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { db } from "@/mocks/db";
import { renderApp } from "@/test/render";

describe("the tools a satellite offers the assistant", () => {
  it("are listed on its capabilities, each with what it does and its risk", async () => {
    renderApp("/satellites/reachy-living-room/capabilities");
    const tools = await screen.findByRole("region", { name: /Its tools/ });
    const row = within(tools).getByText("look_toward").closest("li") as HTMLElement;
    expect(within(row).getByText("Turn the small robot's head toward a direction of the room.")).toBeVisible();
    expect(within(row).getByText("write")).toBeVisible();
  });

  it("are not shown for a satellite that offers none", async () => {
    renderApp("/satellites/pi-bedroom/capabilities");
    expect(await screen.findByText("microphone")).toBeVisible();
    expect(screen.queryByRole("region", { name: /Its tools/ })).toBeNull();
  });

  it("are shown for a satellite granted nothing else, since they come with its connection", async () => {
    const robot = db.satellites.find((s) => s.id === "reachy-living-room");
    if (!robot) throw new Error("the mock Reachy is missing");
    robot.capabilities = [];
    renderApp("/satellites/reachy-living-room/capabilities");
    const tools = await screen.findByRole("region", { name: /Its tools/ });
    expect(within(tools).getByText("look_toward")).toBeVisible();
  });
});
