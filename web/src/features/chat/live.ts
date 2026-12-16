/**
 * The answer being written in the thread, kept outside React: leaving the page does not stop following it, and
 * coming back shows it where it is. It is read from the API's stream (one `ChatStreamOut` per line) until `done`;
 * the page then reads the messages from the journal and the answer is dismissed. The stream names the message it
 * answers and each message it writes by the ids they take in the thread: the page knows them there once logged.
 */
import { useSyncExternalStore } from "react";
import { type ChatMessageIn, type ChatStreamPart, messageOf } from "@/api";
import { ApiError, client, toError } from "@/api/client";
import { tr } from "@/i18n/runtime";

/** A tool the agent is using between two messages, and the public site it reads. */
export interface Doing {
  tool: string;
  site: string | null;
}

export interface LiveAnswer {
  /** this answer among those followed from this page: what its rows are keyed by */
  key: number;
  /** what was sent, shown until the thread has it; none when following an answer started elsewhere */
  sent: ChatMessageIn | null;
  /** the id of the message it answers in the thread, once the stream names it */
  said: string | null;
  /** its messages, the last one still being written while `writing` */
  messages: string[];
  /** the id each of its messages takes in the thread, once it is complete */
  ids: (string | null)[];
  writing: boolean;
  /** the tool it is using between two messages, until its next words */
  working: Doing | null;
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

/** Forget the answer (a failed one, once the thread has been read again). */
export function dismiss(): void {
  if (!current) return;
  current = null;
  notify();
}

/**
 * The row each message of the answers followed from this page had before it was logged, by its id in the thread:
 * logged, it keeps it, and nothing is drawn again. Kept for as long as the page is open.
 */
const rows = new Map<string, string>();

/** The row of the answer's message `index` (the message it answers: `"sent"`), before and after it is logged. */
export const rowOf = (answer: LiveAnswer, index: number | "sent"): string => `answer-${answer.key}-${index}`;

/** The row a message of the thread had while it was being sent or written from this page, if it had one. */
export const keptRow = (id: string): string | undefined => rows.get(id);

let frame = 0;

/** Tell the page, once per frame however many words came: a fast stream does not render each one. */
function notify(): void {
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    for (const listener of listeners) listener();
  });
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
 * still being written). `settled` runs once the answer is over, before it is dismissed: the page then reads its messages.
 */
export async function send(body: ChatMessageIn, settled: () => Promise<void>): Promise<void> {
  const call = client.POST("/api/v1/chat/messages", { body, parseAs: "stream" });
  await follow(body, call, settled);
}

/** Follow the answer being written, from its start, if there is one. */
export async function rejoin(settled: () => Promise<void>): Promise<void> {
  if (current) return;
  const call = client.GET("/api/v1/chat/answer", { parseAs: "stream" });
  await follow(null, call, settled);
}

let followed = 0;

/** Starts following: resolves once the server took the message (or has no answer to follow), then reads on. */
async function follow(
  sent: ChatMessageIn | null,
  call: Promise<{ response: Response }>,
  settled: () => Promise<void>,
): Promise<void> {
  followed += 1;
  current = {
    key: followed,
    sent,
    said: null,
    messages: [],
    ids: [],
    writing: false,
    working: null,
    state: "waiting",
    error: null,
  };
  notify();
  let response: Response;
  try {
    ({ response } = await call);
  } catch {
    dismiss();
    throw new ApiError(0, "network", tr("error-network"), "error-network");
  }
  if (response.status === 204) return dismiss();
  if (!response.ok || !response.body) {
    dismiss();
    throw toError(response.status, await response.json().catch(() => undefined));
  }
  void read(response.body, settled);
}

async function read(body: ReadableStream<Uint8Array>, settled: () => Promise<void>): Promise<void> {
  try {
    for await (const part of parts(body))
      set((answer) => {
        if (part.type === "said" && part.id) rows.set(part.id, rowOf(answer, "sent"));
        if (part.type === "end" && part.id) rows.set(part.id, rowOf(answer, answer.ids.length));
        return step(answer, part);
      });
  } catch (error) {
    set((answer) => ({ ...answer, writing: false, state: "failed", error: messageOf(error) }));
  }
  await settled();
  if (current?.state !== "failed") dismiss();
}

function step(answer: LiveAnswer, part: ChatStreamPart): LiveAnswer {
  switch (part.type) {
    case "said":
      return { ...answer, said: part.id ?? null };
    case "text": {
      const messages = answer.writing ? answer.messages.slice(0, -1) : answer.messages;
      const written = answer.writing ? (answer.messages.at(-1) ?? "") : "";
      const text = written + (part.text ?? "");
      return { ...answer, messages: [...messages, text], writing: true, working: null, state: "writing" };
    }
    case "end":
      return { ...answer, writing: false, ids: [...answer.ids, part.id ?? null] };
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
