/**
 * The thread with the agent: read from the journal (Markdown and files, never its tools), paged backwards, what was
 * not read counted on the rail and marked once seen, a message sent that stays where it appeared, what the agent is
 * at while it works, its face following its answer, a first meeting, and when the thread is off.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { addMessage } from "@/mocks/chats";
import { db } from "@/mocks/db";
import { server } from "@/mocks/server";
import { liveItem, renderApp } from "@/test/render";
import { dismiss } from "./live";

const WIDTH = window.innerWidth;

// jsdom does not say an element is editable, which the shortcuts ask before taking a key: say it, as browsers do
if (!("isContentEditable" in HTMLElement.prototype) || document.createElement("div").isContentEditable === undefined) {
  Object.defineProperty(HTMLElement.prototype, "isContentEditable", {
    get(this: HTMLElement) {
      return this.closest("[contenteditable='true']") !== null;
    },
  });
}

/** The agent's face at the top of the thread, as it is drawn now. */
function face() {
  const head = screen.getByRole("heading", { level: 1 });
  const figure = head.querySelector("svg[data-state]");
  if (!figure) throw new Error(`no figure in the head: ${head.outerHTML.slice(0, 600)}`);
  return figure.getAttribute("data-state");
}

/** The rail's link to the thread, whatever it says waits there. */
function railLink() {
  const nav = screen.getByRole("navigation", { name: "Sections" });
  return within(nav).getByRole("link", { name: /^Richie/ });
}

/** The server answers the next message as the test says, part by part (`null` ends it); the message is logged. */
function holdAnswer(): (part: object | null) => void {
  let say: (part: object | null) => void = () => undefined;
  server.use(
    http.post("/api/v1/chat/messages", async ({ request }) => {
      const { text } = (await request.json()) as { text: string };
      const sent = addMessage(db.thread, "person", text);
      const encoder = new TextEncoder();
      const body = new ReadableStream({
        start(controller) {
          say = (part) => (part ? controller.enqueue(encoder.encode(`${JSON.stringify(part)}\n`)) : controller.close());
          say({ type: "said", id: sent.id });
        },
      });
      return new HttpResponse(body, { headers: { "Content-Type": "application/x-ndjson" } });
    }),
  );
  return (part) => say(part);
}

describe("the thread", () => {
  afterEach(() => {
    window.innerWidth = WIDTH;
    dismiss();
    localStorage.clear();
  });

  it("reads like a messaging app: Markdown and files, and what the agent brought by itself as its messages", async () => {
    renderApp("/chat");
    expect(await screen.findByRole("table")).toHaveTextContent("Omelette");
    expect(screen.getByRole("img", { name: "plant.png" })).toBeInTheDocument();
    expect(screen.getByText("The dishwasher has finished.")).toBeInTheDocument();
  });

  it("keeps a message sent where it appeared, under it what the agent is at, then its answer, all in place", async () => {
    const say = holdAnswer();
    const user = userEvent.setup();
    renderApp("/chat");
    await screen.findByRole("table");
    act(() => screen.getByRole("textbox", { name: "Message Richie" }).focus()); // jsdom cannot place a click in it
    await user.keyboard("Any news today?{Enter}");
    const thread = screen.getByRole("list", { name: "Messages with Richie" });
    const sent = (await within(thread).findByText("Any news today?")).closest("li");

    act(() => say({ type: "working", tool: "web_search", site: null }));
    expect(await screen.findByRole("status", { name: "Richie is at work" })).toHaveTextContent("🔎");
    act(() => say({ type: "working", tool: "read_page", site: "bbc.co.uk" }));
    expect(await screen.findByRole("status", { name: "Richie is reading bbc.co.uk" })).toHaveTextContent("🌐");
    act(() => say({ type: "text", text: "Mild and dry until Thursday." }));
    const said = (_: string, element: Element | null) => element?.textContent === "Mild and dry until Thursday.";
    const answer = (await within(thread).findByText(said, { selector: "p" })).closest("li");
    expect(screen.queryByRole("status", { name: /Richie/ })).not.toBeInTheDocument();

    const logged = addMessage(db.thread, "assistant", "Mild and dry until Thursday.");
    act(() => {
      say({ type: "end", last: true, id: logged.id });
      say({ type: "done" });
      say(null);
    });
    await waitFor(() => expect(db.thread.messages.at(-1)?.text).toBe("Mild and dry until Thursday."));
    // the journal's versions took their places: the same rows, nothing drawn twice
    await waitFor(() => expect(within(thread).getByText("Any news today?")).not.toHaveClass("opacity-80"));
    expect([thread.isConnected, sent?.isConnected, answer?.isConnected]).toEqual([true, true, true]);
    expect(within(thread).getAllByText(said, { selector: "p" })).toHaveLength(1);
  });

  it("goes back in time, page by page, as far as the first message", async () => {
    const user = userEvent.setup();
    renderApp("/chat");
    await screen.findByRole("table");
    expect(screen.queryByText("Is the back door locked?")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Earlier messages" }));
    expect(await screen.findByText("Is the back door locked?")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /home-insurance-2026\.pdf/ })).toHaveAttribute("download");
    expect(screen.queryByRole("button", { name: "Earlier messages" })).not.toBeInTheDocument();
  });

  it("counts what the agent wrote unread on the rail and the tab, and clears it once seen", async () => {
    const user = userEvent.setup();
    const { stream } = renderApp("/journal");
    await waitFor(() => expect(railLink()).toHaveAccessibleName("Richie, 2 unread messages"));
    expect(document.title).toMatch(/^\(2\)/);

    // the agent comes back by itself: the journal says so, the count follows
    addMessage(db.thread, "assistant", "Bread!");
    stream.emit(liveItem({ type: "conversation.turn.assistant", links: { session: "web:mathis" } }));
    await waitFor(() => expect(railLink()).toHaveAccessibleName("Richie, 3 unread messages"));

    await user.click(railLink());
    expect(await screen.findByText("New messages")).toBeInTheDocument();
    await waitFor(() => expect(railLink()).toHaveAccessibleName("Richie"));
    expect(db.thread.seen).toBe(db.thread.messages.at(-1)?.position);
    expect(document.title).not.toMatch(/^\(/);
  });

  it("opens with the agent introducing itself, and a first suggestion asks for a morning summary", async () => {
    db.thread = { messages: [], seen: 0 };
    const user = userEvent.setup();
    renderApp("/chat");
    expect(await screen.findByText("Hello, I'm Richie.")).toBeInTheDocument();
    const suggestions = screen.getByRole("list", { name: "Things to ask" });
    await user.click(within(suggestions).getByRole("button", { name: "A summary every morning" }));
    expect(await screen.findByText("Every morning at 8, send me a short summary of my day.")).toBeInTheDocument();
    expect(
      await screen.findByText("Done: every morning at 8, a short summary of your day here.", {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(db.thread.messages.map((m) => m.role)).toEqual(["person", "assistant"]);
  });

  it("shows the agent listening while one writes, thinking, at work, writing its answer, then at rest", async () => {
    const say = holdAnswer();
    const user = userEvent.setup();
    renderApp("/chat");
    await screen.findByRole("table");
    expect(face()).toBe("idle");
    act(() => screen.getByRole("textbox", { name: "Message Richie" }).focus()); // jsdom cannot place a click in it
    await user.keyboard("Turn on the lights");
    expect(face()).toBe("listening");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(face()).toBe("thinking"));
    act(() => say({ type: "working", tool: "intent__HassTurnOn", site: null }));
    await waitFor(() => expect(face()).toBe("working"));
    act(() => say({ type: "text", text: "Done, " }));
    await waitFor(() => expect(face()).toBe("speaking"));
    const logged = addMessage(db.thread, "assistant", "Done, the lights are on.");
    act(() => {
      say({ type: "text", text: "the lights are on." });
      say({ type: "end", last: true, id: logged.id });
      say({ type: "done" });
      say(null);
    });
    await waitFor(() => expect(face()).toBe("idle"));
  });

  it("opens the agent's card: what it does for the person, each leading to its page", async () => {
    const user = userEvent.setup();
    renderApp("/chat");
    await screen.findByRole("table");
    await user.click(within(screen.getByRole("heading", { level: 1 })).getByRole("button"));
    const card = await screen.findByRole("dialog", { name: "Richie" });
    expect(await within(card).findByRole("link", { name: /Buy bread/ })).toHaveAttribute("href", "/alerts/a-bread");
    expect(within(card).queryByRole("link", { name: /Bins out/ })).not.toBeInTheDocument(); // Léa's
  });

  it("on a phone, has the whole screen: no bars, a way back beside the agent", async () => {
    window.innerWidth = 375;
    const user = userEvent.setup();
    const { router } = renderApp("/chat");
    await screen.findByRole("table");
    expect(screen.queryByRole("navigation", { name: "Sections" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Back to Today" }));
    expect(router.state.location.pathname).toBe("/");
  });

  it("says how to turn the thread on when the instance has none", async () => {
    server.use(
      http.get("/api/v1/chat", () =>
        HttpResponse.json(
          {
            error: {
              code: "chat_off",
              message_id: "error-chat-off",
              message: "The chat is off: add a channel of kind web under channels in the configuration.",
              args: {},
            },
          },
          { status: 404 },
        ),
      ),
    );
    renderApp("/chat");
    expect(await screen.findByText(/The chat is off/)).toBeInTheDocument();
    expect(screen.getByText(/kind: web/)).toBeInTheDocument();
  });
});
