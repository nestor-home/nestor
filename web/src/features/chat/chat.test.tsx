/**
 * The thread with the agent: read from the journal (Markdown and files, never its tools), paged backwards, what was
 * not read counted on the rail and marked once seen, a message sent that stays where it appeared, the agent typing
 * (and what it is at) until its answer comes whole, its face following it, a first meeting, and when the thread is off.
 */

import type { InfiniteData } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { type ChatMessage, type ChatThread, keys, type LiveEvent } from "@/api";
import { addMessage } from "@/mocks/chats";
import { db } from "@/mocks/db";
import { server } from "@/mocks/server";
import { renderApp } from "@/test/render";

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

/** The server takes the next message and leaves the rest to the test, which tells the pages what happens; its id. */
function holdAnswer(): { said: () => string } {
  let id = "";
  server.use(
    http.post("/api/v1/chat/messages", async ({ request }) => {
      ({ id } = (await request.json()) as { id: string });
      return HttpResponse.json({ id }, { status: 202 });
    }),
  );
  return { said: () => id };
}

const typing = (tool: string | null = null, site: string | null = null): LiveEvent => ({
  type: "typing",
  typing: true,
  tool,
  site,
});
const done: LiveEvent = { type: "typing", typing: false, tool: null, site: null };
const logged = (message: ChatMessage): LiveEvent => ({ type: "message", message });

describe("the thread", () => {
  afterEach(() => {
    window.innerWidth = WIDTH;
    localStorage.clear();
  });

  it("reads like a messaging app: Markdown and files, and what the agent brought by itself as its messages", async () => {
    renderApp("/chat");
    expect(await screen.findByRole("table")).toHaveTextContent("Omelette");
    expect(screen.getByRole("img", { name: "plant.png" })).toBeInTheDocument();
    expect(screen.getByText("The dishwasher has finished.")).toBeInTheDocument();
  });

  it("keeps a message sent where it appeared, under it what the agent is at, then its answer whole", async () => {
    const answer = holdAnswer();
    const user = userEvent.setup();
    const { stream } = renderApp("/chat");
    await screen.findByRole("table");
    act(() => screen.getByRole("textbox", { name: "Message Richie" }).focus()); // jsdom cannot place a click in it
    await user.keyboard("Any news today?{Enter}");
    const thread = screen.getByRole("list", { name: "Messages with Richie" });
    const sent = (await within(thread).findByText("Any news today?")).closest("li");
    expect(within(thread).getByText("Any news today?")).toHaveClass("opacity-80"); // not taken yet

    await waitFor(() => expect(answer.said()).not.toBe(""));
    stream.live(typing());
    expect(await screen.findByRole("status", { name: "Richie is writing" })).toBeInTheDocument();
    stream.live(logged(addMessage(db.thread, "person", "Any news today?", { id: answer.said() })));
    await waitFor(() => expect(within(thread).getByText("Any news today?")).not.toHaveClass("opacity-80"));
    stream.live(typing("web_search"));
    expect(await screen.findByRole("status", { name: "Richie is at work" })).toHaveTextContent("🔎");
    stream.live(typing("read_page", "bbc.co.uk"));
    expect(await screen.findByRole("status", { name: "Richie is reading bbc.co.uk" })).toHaveTextContent("🌐");
    expect(within(thread).queryByText(/Mild and dry/)).not.toBeInTheDocument(); // nothing of it before it is sent

    stream.live(logged(addMessage(db.thread, "assistant", "Mild and dry until Thursday.")));
    stream.live(done);
    const said = (_: string, element: Element | null) => element?.textContent === "Mild and dry until Thursday.";
    expect(await within(thread).findByText(said, { selector: "p" })).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: /Richie/ })).not.toBeInTheDocument();
    // the journal's version took its place: the same row, nothing drawn twice
    expect([thread.isConnected, sent?.isConnected]).toEqual([true, true]);
    expect(within(thread).getAllByText("Any news today?")).toHaveLength(1);
  });

  it("shows on every device what is sent from another, and the agent typing there too", async () => {
    const { stream } = renderApp("/chat");
    const thread = await screen.findByRole("list", { name: "Messages with Richie" });
    stream.live(logged(addMessage(db.thread, "person", "From my phone", { id: "a".repeat(32) })));
    stream.live(typing());
    expect(await within(thread).findByText("From my phone")).not.toHaveClass("opacity-80");
    expect(await screen.findByRole("status", { name: "Richie is writing" })).toBeInTheDocument();
    stream.live(done); // an answer abandoned: nothing of it shows
    await waitFor(() => expect(screen.queryByRole("status", { name: /Richie/ })).not.toBeInTheDocument());
  });

  it("lets one write while the agent writes: Stop until there is something to send, which then goes", async () => {
    const user = userEvent.setup();
    const { stream } = renderApp("/chat");
    const thread = await screen.findByRole("list", { name: "Messages with Richie" });
    stream.live(typing());
    expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
    act(() => screen.getByRole("textbox", { name: "Message Richie" }).focus());
    await user.keyboard("Actually, the other room");
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(await within(thread).findByText("Actually, the other room")).toBeInTheDocument();
  });

  it("reacts to a message from its actions, held or from the keyboard, and shows the agent's reaction everywhere", async () => {
    const sent: unknown[] = [];
    server.use(
      http.put("/api/v1/chat/messages/:position/reaction", async ({ request, params }) => {
        sent.push([Number(params.position), await request.json()]);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    const { stream } = renderApp("/chat");
    const thread = await screen.findByRole("list", { name: "Messages with Richie" });
    const dishwasher = db.thread.messages.find((m) => m.text === "The dishwasher has finished.");
    const row = (await within(thread).findByText("The dishwasher has finished.")).closest("li") as HTMLElement;
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message Richie" })).toHaveFocus()); // it takes it first

    act(() => row.focus()); // the arrows lead from message to message; Enter opens its actions
    await user.keyboard("{Enter}");
    const menu = await screen.findByRole("dialog", { name: "Message actions" });
    await user.click(within(menu).getByRole("button", { name: "React with ❤️" }));
    expect(await within(row).findByRole("button", { name: "Your reaction, ❤️: take it back" })).toBeInTheDocument();
    await waitFor(() => expect(sent).toEqual([[dishwasher?.position, { emoji: "❤️" }]]));
    expect(screen.queryByRole("dialog", { name: "Message actions" })).not.toBeInTheDocument();

    // the agent reacts to the person's message, on every page: shown under it and said aloud
    const mine = db.thread.messages.findLast((m) => m.role === "person");
    if (!mine) throw new Error("no message of the person's in the mock thread");
    stream.live({ type: "reaction", message: mine.id, by: "assistant", emoji: "🎉" });
    expect(await within(thread).findByRole("img", { name: "Richie reacted 🎉" })).toBeInTheDocument();
    expect(screen.getByText("Richie reacted 🎉", { selector: "[aria-live]" })).toBeInTheDocument(); // said aloud
  });

  it("answers a message: quoted over the composer until sent or Escape, then above the message sent", async () => {
    let body: { reply_to?: number | null } = {};
    server.use(
      http.post("/api/v1/chat/messages", async ({ request }) => {
        body = (await request.json()) as typeof body;
        return HttpResponse.json({ id: "b".repeat(32) }, { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderApp("/chat");
    const thread = await screen.findByRole("list", { name: "Messages with Richie" });
    const dishwasher = db.thread.messages.find((m) => m.text === "The dishwasher has finished.");
    const row = (await within(thread).findByText("The dishwasher has finished.")).closest("li") as HTMLElement;
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message Richie" })).toHaveFocus()); // it takes it first
    const reply = async () => {
      act(() => row.focus());
      await user.keyboard("{Enter}");
      await user.click(
        within(await screen.findByRole("dialog", { name: "Message actions" })).getByRole("button", { name: "Reply" }),
      );
      // once the actions have closed, the composer has the focus, to write the answer
      await waitFor(() => expect(screen.getByRole("textbox", { name: "Message Richie" })).toHaveFocus());
    };

    await reply();
    expect(await screen.findByText("Replying to Richie")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByText("Replying to Richie")).not.toBeInTheDocument();

    await reply();
    await user.keyboard("Empty it then{Enter}");
    await waitFor(() => expect(body.reply_to).toBe(dishwasher?.position));
    expect(screen.queryByText("Replying to Richie")).not.toBeInTheDocument();
    const sent = (await within(thread).findByText("Empty it then")).closest("li") as HTMLElement;
    expect(within(sent).getByText("The dishwasher has finished.")).toBeInTheDocument();
  });

  it("reads the thread again when the stream starts after where it was read, only then", async () => {
    const { stream, queryClient } = renderApp("/chat");
    await screen.findByRole("table");
    const reading = () => queryClient.isFetching({ queryKey: keys.chat });
    const readAt = queryClient.getQueryData<InfiniteData<ChatThread>>(keys.chat)?.pages[0]?.position ?? 0;
    stream.live({ type: "hello", stream: "page-test", resumed: true, position: readAt + 5 }); // nothing missed
    stream.live({ type: "hello", stream: "page-test", resumed: false, position: readAt }); // nothing logged since
    await act(() => Promise.resolve());
    expect(reading()).toBe(0);
    // logged between the thread read and the stream starting: the stream will never bring it
    const between = addMessage(db.thread, "assistant", "Logged in between");
    stream.live({ type: "hello", stream: "page-test", resumed: false, position: between.position });
    expect(await screen.findByText("Logged in between")).toBeInTheDocument();
    await waitFor(() => expect(reading()).toBe(0));
  });

  it("reads the thread again with a message the stream brought while it was being read", async () => {
    const before = await (await fetch("http://localhost:3000/api/v1/chat")).json(); // as read, before the message
    let answer: (() => void) | undefined;
    const read = new Promise<void>((resolve) => {
      answer = resolve;
    });
    let asked = 0;
    server.use(
      http.get("/api/v1/chat", async () => {
        if (asked++) return undefined; // read again: the mock's own
        await read;
        return HttpResponse.json(before);
      }),
    );
    const { stream } = renderApp("/chat");
    await waitFor(() => expect(asked).toBe(1));
    stream.live(logged(addMessage(db.thread, "assistant", "Came while it was read")));
    answer?.();
    expect(await screen.findByText("Came while it was read")).toBeInTheDocument();
  });

  it("gives a message an id where the page is not served over https, and the browser has no randomUUID", async () => {
    const answer = holdAnswer();
    const user = userEvent.setup();
    Object.defineProperty(crypto, "randomUUID", { value: undefined, configurable: true });
    try {
      renderApp("/chat");
      const thread = await screen.findByRole("list", { name: "Messages with Richie" });
      act(() => screen.getByRole("textbox", { name: "Message Richie" }).focus());
      await user.keyboard("Over plain http{Enter}");
      expect(await within(thread).findByText("Over plain http")).toBeInTheDocument();
      await waitFor(() => expect(answer.said()).toMatch(/^[0-9a-f]{32}$/));
    } finally {
      Reflect.deleteProperty(crypto, "randomUUID");
    }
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

    // the agent comes back by itself: the stream says how far the thread is read now, the count follows
    stream.live(logged(addMessage(db.thread, "assistant", "Bread!")));
    stream.live({ type: "read", seen: db.thread.seen, unread: 3 });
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

  it("shows the agent listening while one writes, thinking, at work, then at rest once its answer is sent", async () => {
    holdAnswer();
    const user = userEvent.setup();
    const { stream } = renderApp("/chat");
    await screen.findByRole("table");
    expect(face()).toBe("idle");
    act(() => screen.getByRole("textbox", { name: "Message Richie" }).focus()); // jsdom cannot place a click in it
    await user.keyboard("Turn on the lights");
    expect(face()).toBe("listening");
    await user.keyboard("{Enter}");
    stream.live(typing());
    await waitFor(() => expect(face()).toBe("thinking"));
    stream.live(typing("intent__HassTurnOn"));
    await waitFor(() => expect(face()).toBe("working"));
    stream.live(logged(addMessage(db.thread, "assistant", "Done, the lights are on.")));
    stream.live(done);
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
