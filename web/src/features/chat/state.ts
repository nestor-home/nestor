/**
 * What the live stream says of the thread that the journal does not log: whether the agent is writing (and the tool
 * it uses). Everything else comes from the server's pages (`chatQuery`), joined by the stream's `message` events, a
 * message sent on any of the person's devices included. The only thing this page makes up is the message it just
 * sent, until the stream brings it logged. And how far in the journal the thread, as read, must reach for the stream
 * to have missed nothing of it (`reach`): read before the stream started, or before a message the stream brought
 * while it was being read, it is read again. Kept in the query cache (`keys.chatLive`), never fetched: the stream
 * (`features/shell/live`) and the composer change it.
 */
import { type QueryClient, queryOptions, skipToken, useQuery } from "@tanstack/react-query";
import {
  type ChatDraft,
  type ChatFileIn,
  type ChatQuote,
  keys,
  type LiveHello,
  type LiveReaction,
  type LiveTyping,
} from "@/api";

/** A message this page sent, not logged yet: shown fainter. */
export interface Pending {
  id: string;
  text: string;
  files: Omit<ChatFileIn, "data">[];
  at: string;
  /** what it answers, when this page sent it so */
  quote: ChatQuote | null;
}

export interface Doing {
  tool: string;
  site: string | null;
}

export interface ChatLive {
  /** since when the agent writes, `null` when it does not */
  typing: string | null;
  doing: Doing | null;
  /** oldest first */
  pending: Pending[];
  /** the agent's latest reaction heard live, for a screen reader to say */
  reacted: string | null;
  /** the journal position the thread as read must reach (`ChatThread.position`), else it is read again */
  reach: number;
}

const IDLE: ChatLive = { typing: null, doing: null, pending: [], reacted: null, reach: 0 };

export const chatLiveQuery = queryOptions<ChatLive>({
  queryKey: keys.chatLive,
  queryFn: skipToken,
  staleTime: Number.POSITIVE_INFINITY,
  gcTime: Number.POSITIVE_INFINITY, // kept while the thread is closed: the agent may still be writing
});

export function useChatLive(): ChatLive {
  return useQuery(chatLiveQuery).data ?? IDLE;
}

function change(queryClient: QueryClient, next: (live: ChatLive) => ChatLive): void {
  queryClient.setQueryData<ChatLive>(keys.chatLive, (live = IDLE) => next(live));
}

/** This page sends a message, answering `quote` if it does: shown at once, until the server takes it. */
export function sending(queryClient: QueryClient, id: string, body: ChatDraft, quote: ChatQuote | null): void {
  const files = (body.files ?? []).map(({ data: _, ...file }) => file);
  const sent: Pending = { id, text: body.text ?? "", files, at: new Date().toISOString(), quote };
  change(queryClient, (live) => ({ ...live, pending: [...live.pending, sent] }));
}

/** The server refused the message `id`, or the journal logged it: this page no longer shows it as its own. */
export function settled(queryClient: QueryClient, id: string): void {
  change(queryClient, (live) =>
    live.pending.some((p) => p.id === id) ? { ...live, pending: live.pending.filter((p) => p.id !== id) } : live,
  );
}

export function typing(queryClient: QueryClient, event: LiveTyping): void {
  change(queryClient, (live) => ({
    ...live,
    typing: event.typing ? (live.typing ?? new Date().toISOString()) : null,
    doing: event.typing && event.tool ? { tool: event.tool, site: event.site } : null,
  }));
}

/** A reaction was heard live: the agent's is said to a screen reader. */
export function reacted(queryClient: QueryClient, event: LiveReaction): void {
  if (event.by === "assistant" && event.emoji) change(queryClient, (live) => ({ ...live, reacted: event.emoji }));
}

/**
 * The stream (re)connected: it says again how the thread stands, so what it said before is forgotten, but for the
 * messages this page sent that it has not named yet. Not where it was, it brings what is logged after `position`
 * only: the thread must have been read there at least.
 */
export function restart(queryClient: QueryClient, event: LiveHello): void {
  change(queryClient, (live) => ({
    ...IDLE,
    pending: live.pending,
    reach: event.resumed ? live.reach : Math.max(live.reach, event.position),
  }));
}

/** The stream brought a message logged at `position` before the thread was read: it must be read again with it. */
export function unjoined(queryClient: QueryClient, position: number): void {
  change(queryClient, (live) => (live.reach < position ? { ...live, reach: position } : live));
}
