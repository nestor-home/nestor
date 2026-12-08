import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import { renderApp } from "@/test/render";

afterEach(() => server.events.removeAllListeners());

const section = () => screen.findByRole("region", { name: "Wake word" });

/** What the admin sends to a path of the wake word: its query and its body, as sent. */
function sent(method: string, path: string): { query: string; body: Uint8Array }[] {
  const requests: { query: string; body: Uint8Array }[] = [];
  server.events.on("request:start", async ({ request }) => {
    const url = new URL(request.url);
    if (request.method === method && url.pathname.endsWith(path))
      requests.push({ query: url.search, body: new Uint8Array(await request.clone().arrayBuffer()) });
  });
  return requests;
}

const json = (bytes: Uint8Array) => JSON.parse(new TextDecoder().decode(bytes));

describe("the household's wake word", () => {
  it("warns while no model is trained for it, and changes with its variants and sensitivity in a dialog", async () => {
    const requests = sent("PUT", "/wake-word");
    const user = userEvent.setup();
    renderApp("/satellites");
    const shown = await section();
    expect(within(shown).getByText("Richie")).toBeVisible();
    expect(within(shown).getByRole("alert")).toHaveTextContent("wake more often by mistake");
    expect(within(shown).getByRole("link", { name: /Documentation/ })).toHaveAttribute(
      "href",
      "https://nestorhome.dev/docs/satellites/#wake-word",
    );
    expect(screen.getAllByText("Wake word as keywords").length).toBeGreaterThan(0);

    await user.click(within(shown).getByRole("button", { name: "Change" }));
    const dialog = await screen.findByRole("dialog", { name: "Change the wake word" });
    const field = within(dialog).getByRole("textbox", { name: "Word" });
    await user.clear(field);
    await user.type(field, "Hey Richie");
    const variants = within(dialog).getByRole("combobox", { name: "Variants" });
    await user.type(variants, "Hey Ritchie{Enter}");
    await user.type(variants, "Hey Richi{Enter}");
    await user.click(within(dialog).getByRole("combobox", { name: "Sensitivity" }));
    await user.click(await screen.findByRole("option", { name: "Fewer false wakes" }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Devices now listen for “Hey Richie”.")).toBeVisible();
    expect(requests.map((r) => json(r.body))).toEqual([
      { word: "Hey Richie", variants: ["Hey Ritchie", "Hey Richi"], sensitivity: "low" },
    ]);
    const changed = await section();
    expect(within(changed).getByText("Hey Richie")).toBeVisible();
    expect(within(changed).getByText("Hey Ritchie")).toBeVisible();
    expect(within(changed).getByText("Fewer false wakes")).toBeVisible();
    expect((await screen.findAllByText("Listens for another word")).length).toBeGreaterThan(0);
  });

  it("sends a model as the file it is, with its format, then stops warning", async () => {
    const requests = sent("PUT", "/wake-word/model");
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
    expect(requests.map((r) => [r.query, [...r.body]])).toEqual([["?format=livekit-v2", [1, 2, 3]]]);
  });

  it("keeps the model and the devices' word when only the word's case and spacing change", async () => {
    const user = userEvent.setup();
    renderApp("/satellites");
    await user.click(within(await section()).getByRole("button", { name: "Upload a model" }));
    const upload = await screen.findByRole("dialog", { name: "Upload a wake word model" });
    await user.type(within(upload).getByRole("textbox", { name: "Format" }), "livekit-v2");
    await user.upload(within(upload).getByLabelText("Model file"), new File([new Uint8Array([1])], "richie.onnx"));
    await user.click(within(upload).getByRole("button", { name: "Upload" }));
    expect(await within(await section()).findByText("livekit-v2")).toBeVisible();

    await user.click(within(await section()).getByRole("button", { name: "Change" }));
    const dialog = await screen.findByRole("dialog", { name: "Change the wake word" });
    const field = within(dialog).getByRole("textbox", { name: "Word" });
    await user.clear(field);
    await user.type(field, "RICHIE");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Devices now listen for “RICHIE”.")).toBeVisible();
    const shown = await section();
    expect(within(shown).getByText("livekit-v2")).toBeVisible();
    expect(within(shown).queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText("Listens for another word")).not.toBeInTheDocument();
  });

  it("refuses a model larger than the server takes before sending it", async () => {
    const requests = sent("PUT", "/wake-word/model");
    const user = userEvent.setup();
    renderApp("/satellites");
    await user.click(within(await section()).getByRole("button", { name: "Upload a model" }));
    const dialog = await screen.findByRole("dialog", { name: "Upload a wake word model" });
    const huge = new File([new Uint8Array(1)], "huge.onnx");
    Object.defineProperty(huge, "size", { value: 20_000_001 });
    await user.upload(within(dialog).getByLabelText("Model file"), huge);

    expect(await screen.findByText(/huge\.onnx is too large/)).toBeVisible();
    expect(within(dialog).getByText("No file chosen")).toBeVisible();
    expect(requests).toEqual([]);
  });
});
