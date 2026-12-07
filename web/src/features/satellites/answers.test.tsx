import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { renderApp } from "@/test/render";

const section = () => screen.findByRole("region", { name: "Questions aloud" });

describe("whether the assistant waits for an answer on a satellite", () => {
  it("is switched on the satellite's page and stays as set", async () => {
    const user = userEvent.setup();
    renderApp("/satellites/reachy-living-room");
    const waits = within(await section()).getByRole("switch", { name: /may wait for an answer here/ });
    expect(waits).toBeChecked();
    await user.click(waits);
    expect(await screen.findByText("Richie no longer waits for answers on Living room Reachy.")).toBeVisible();
    expect(within(await section()).getByRole("switch", { name: /may wait for an answer here/ })).not.toBeChecked();
  });
});
