/**
 * The answer being written in the thread, kept outside React: leaving the page does not stop following it, and
 * coming back shows it where it is. It is read from the API's stream (one `ChatStreamOut` per line) until `done`;
 * the page then reads the messages from the journal and the answer is dropped.
 */
import { useSyncExternalStore } from "react";
import { type ChatMessageIn, type ChatStreamPart, messageOf } from "@/api";
import { ApiError, client, toError } from "@/api/client";
import { tr } from "@/i18n/runtime";

export interface LiveAnswer {
  /** what was sent, shown until the thread has it; none when following an answer started elsewhere */
  sent: ChatMessageIn | null;
  /** the journal position this turn's entries come after: the message sent (or followed), then its answer */
  after: number;
  /** its messages, the last one still being written while `writing` */
  messages: string[];
  writing: boolean;
  /** the tool it is using between two messages, and the public site it reads, until its next words */
  working: { tool: string; site: string | null } | null;
  state: "waiting" | "writing" | "failed" | "done";
  error: string | null;
}

let current: LiveAnswer | null = null;
const listeners = new Set<() => void>();

function set(change: (answer: LiveAnswer) => LiveAnswer): void {
  if (!current) return;
  current = change(current);
  notify();
}

function drop(): void {
  if (!current) return;
  current = null;
  notify();
}

let frame = 0;

/** Tell the page, once per frame however many words came: a fast stream does not render each one. */
function notify(): void {
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    for (const listener of listeners) listener();
  });
}

/** The answer being written now, outside React. */
export function currentAnswer(): LiveAnswer | null {
  return current;
}

export function useLiveAnswer(): LiveAnswer | null {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => current,
  );
}

/**
 * Write in the thread and follow the answer; resolves once the message is taken, throws the API's refusal (an answer
 * still being written). `settled` runs once the answer is over, before it is dropped: the page then reads its messages.
 */
export async function send(body: ChatMessageIn, after: number, settled: () => Promise<void>): Promise<void> {
  const call = client.POST("/api/v1/chat/messages", { body, parseAs: "stream" });
  await follow({ sent: body, after }, call, settled);
}

/** Follow the answer being written, from its start, if there is one. */
export async function rejoin(after: number, settled: () => Promise<void>): Promise<void> {
  if (current) return;
  const call = client.GET("/api/v1/chat/answer", { parseAs: "stream" });
  await follow({ sent: null, after }, call, settled);
}

/** Forget a failed answer once the thread has been read again. */
export function dismiss(): void {
  drop();
}

/** Starts following: resolves once the server took the message (or has no answer to follow), then reads on. */
async function follow(
  start: Pick<LiveAnswer, "sent" | "after">,
  call: Promise<{ response: Response }>,
  settled: () => Promise<void>,
): Promise<void> {
  current = { ...start, messages: [], writing: false, working: null, state: "waiting", error: null };
  notify();
  let response: Response;
  try {
    ({ response } = await call);
  } catch {
    drop();
    throw new ApiError(0, "network", tr("error-network"), "error-network");
  }
  if (response.status === 204) return drop();
  if (!response.ok || !response.body) {
    drop();
    throw toError(response.status, await response.json().catch(() => undefined));
  }
  void read(response.body, settled);
}

async function read(body: ReadableStream<Uint8Array>, settled: () => Promise<void>): Promise<void> {
  try {
    for await (const part of parts(body)) set((answer) => step(answer, part));
  } catch (error) {
    set((answer) => ({ ...answer, writing: false, state: "failed", error: messageOf(error) }));
  }
  await settled();
  if (current?.state !== "failed") drop();
}

function step(answer: LiveAnswer, part: ChatStreamPart): LiveAnswer {
  switch (part.type) {
    case "text": {
      const messages = answer.writing ? answer.messages.slice(0, -1) : answer.messages;
      const written = answer.writing ? (answer.messages.at(-1) ?? "") : "";
      const text = written + (part.text ?? "");
      return { ...answer, messages: [...messages, text], writing: true, working: null, state: "writing" };
    }
    case "end":
      return { ...answer, writing: false };
    case "working":
      return { ...answer, working: { tool: part.tool ?? "", site: part.site ?? null } };
    case "failed":
      return { ...answer, writing: false, working: null, state: "failed", error: tr("chat-failed") };
    case "done":
      return answer.state === "failed" ? answer : { ...answer, writing: false, working: null, state: "done" };
  }
}

async function* parts(body: ReadableStream<Uint8Array>): AsyncGenerator<ChatStreamPart> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end = buffer.indexOf("\n");
    while (end >= 0) {
      const line = buffer.slice(0, end).trim();
      buffer = buffer.slice(end + 1);
      if (line) yield JSON.parse(line) as ChatStreamPart;
      end = buffer.indexOf("\n");
    }
  }
}
