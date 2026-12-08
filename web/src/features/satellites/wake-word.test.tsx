import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { renderApp } from "@/test/render";

afterEach(() => server.events.removeAllListeners());

const section = () => screen.findByRole("region", { name: "Wake word" });

/** The bodies the admin sends to a path of the wake word. */
function sent(method: string, path: string): unknown[] {
  const bodies: unknown[] = [];
  server.events.on("request:start", async ({ request }) => {
    if (request.method === method && new URL(request.url).pathname.endsWith(path))
      bodies.push(await request.clone().json());
  });
  return bodies;
}

describe("the household's wake word", () => {
  it("warns while no model is trained for it, and changes with its variants and sensitivity in a dialog", async () => {
    const bodies = sent("PUT", "/wake-word");
    const user = userEvent.setup();
    renderApp("/satellites");
    const shown = await section();
    expect(within(shown).getByText("Richie")).toBeVisible();
    expect(within(shown).getByRole("alert")).toHaveTextContent("wake more often by mistake");
    expect(within(shown).getByRole("link", { name: /Documentation/ })).toHaveAttribute(
      "href",
      "https://nestorhome.dev/docs/satellites/#wake-word",
    );
    expect(within(shown).getAllByText("keywords").length).toBeGreaterThan(0);

    await user.click(within(shown).getByRole("button", { name: "Change" }));
    const dialog = await screen.findByRole("dialog", { name: "Change the wake word" });
    const field = within(dialog).getByRole("textbox", { name: "Word" });
    await user.clear(field);
    await user.type(field, "Hey Richie");
    await user.type(within(dialog).getByRole("textbox", { name: "Variants" }), "Hey Ritchie,  hey  Richi , ");
    await user.click(within(dialog).getByRole("combobox", { name: "Sensitivity" }));
    await user.click(await screen.findByRole("option", { name: "Fewer false wakes" }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Devices now listen for “Hey Richie”.")).toBeVisible();
    expect(bodies).toEqual([{ word: "Hey Richie", variants: ["Hey Ritchie", "hey Richi"], sensitivity: 0.3 }]);
    const changed = await section();
    expect(within(changed).getByText("Hey Richie")).toBeVisible();
    expect(within(changed).getByText("Hey Ritchie")).toBeVisible();
    expect(within(changed).getByText("Fewer false wakes")).toBeVisible();
    expect(within(changed).getAllByText("not applied yet").length).toBeGreaterThan(0);
  });

  it("takes a model with its format, then stops warning", async () => {
    const bodies = sent("PUT", "/wake-word/model");
    const user = userEvent.setup();
    renderApp("/satellites");
    await user.click(within(await section()).getByRole("button", { name: "Upload a model" }));
    const dialog = await screen.findByRole("dialog", { name: "Upload a wake word model" });
    await user.type(within(dialog).getByRole("textbox", { name: "Format" }), "livekit-v2");
    await user.upload(
      within(dialog).getByLabelText("Model file"),
      new File([new Uint8Array([1, 2, 3])], "richie.onnx"),
    );
    await user.click(within(dialog).getByRole("button", { name: "Upload" }));

    expect(
      await screen.findByText("Devices that read its format now use the model trained for “Richie”."),
    ).toBeVisible();
    const shown = await section();
    expect(within(shown).queryByRole("alert")).not.toBeInTheDocument();
    expect(within(shown).getByText("livekit-v2")).toBeVisible();
    expect(bodies).toEqual([{ format: "livekit-v2", model: "AQID" }]);
  });
});
