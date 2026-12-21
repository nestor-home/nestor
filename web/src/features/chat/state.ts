/**
 * What the live stream says of the thread that the journal has not logged yet: whether the agent is writing (and the
 * tool it uses), and the person's messages taken but not logged yet (sent from this page, or from another of their
 * devices). Everything else comes from the server's pages (`chatQuery`), joined by the stream's `message` events.
 * The only thing this page makes up is the message it just sent, until the server names it.
 */
import { useSyncExternalStore } from "react";
import type { ChatDraft, ChatQuote, LiveReaction, LiveReceived, LiveTyping } from "@/api";

export interface Pending {
  id: string;
  text: string;
  files: { kind: string; media_type: string; name: string | null }[];
  at: string;
  /** sent from this page and not taken yet: shown fainter */
  local: boolean;
  /** what it answers, when this page sent it so */
  quote: ChatQuote | null;
}

export interface Doing {
  tool: string;
  site: string | null;
}

export interface ChatLive {
  typing: boolean;
  doing: Doing | null;
  /** oldest first */
  pending: Pending[];
  /** the agent's latest reaction heard live, for a screen reader to say */
  reacted: string | null;
}

const IDLE: ChatLive = { typing: false, doing: null, pending: [], reacted: null };
let current: ChatLive = IDLE;
const listeners = new Set<() => void>();

function set(next: ChatLive): void {
  current = next;
  for (const listener of listeners) listener();
}

export function useChatLive(): ChatLive {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => current,
  );
}

/** A random id for a message about to be sent: its id in the thread, once taken. */
export const messageId = (): string => crypto.randomUUID().replaceAll("-", "");

/** This page sends a message, answering `quote` if it does: shown at once, until the server takes it. */
export function sending(id: string, body: ChatDraft, quote: ChatQuote | null = null): void {
  const files = (body.files ?? []).map((f) => ({ kind: f.kind, media_type: f.media_type, name: f.name ?? null }));
  const at = new Date().toISOString();
  set({ ...current, pending: [...current.pending, { id, text: body.text ?? "", files, at, local: true, quote }] });
}

/** The server refused it: it goes. */
export function unsent(id: string): void {
  set({ ...current, pending: current.pending.filter((p) => p.id !== id) });
}

/** A message was taken on one of the person's devices. */
export function received(event: LiveReceived): void {
  const known = current.pending.find((p) => p.id === event.id);
  const taken: Pending = {
    id: event.id,
    text: event.text,
    files: event.files,
    at: event.at,
    local: false,
    quote: known?.quote ?? null,
  };
  set({
    ...current,
    pending: known ? current.pending.map((p) => (p.id === event.id ? taken : p)) : [...current.pending, taken],
  });
}

/** The journal logged the message `id`: the thread shows it from now on. */
export function logged(id: string): void {
  if (current.pending.some((p) => p.id === id))
    set({ ...current, pending: current.pending.filter((p) => p.id !== id) });
}

export function typing(event: LiveTyping): void {
  set({
    ...current,
    typing: event.typing,
    doing: event.typing && event.tool ? { tool: event.tool, site: event.site } : null,
  });
}

/** A reaction was heard live: the agent's is said to a screen reader. */
export function reacted(event: LiveReaction): void {
  if (event.by === "assistant" && event.emoji) set({ ...current, reacted: event.emoji });
}

/**
 * The stream (re)connected: it says again how the thread stands, so what it said before is forgotten, but for the
 * messages this page sent that it has not named yet.
 */
export function restart(): void {
  set({ ...IDLE, pending: current.pending.filter((p) => p.local) });
}

/** For tests: as at the start. */
export function forget(): void {
  set(IDLE);
}
