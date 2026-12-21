/**
 * The page's one live stream (`GET /live`), for the whole admin: the shell shows its status, the journal and the day
 * listen to its items, the agent's activity and the thread are kept current from it. The thread's messages join the
 * server's pages in the cache as they are logged; whether the agent writes and the messages not logged yet are kept in
 * `features/chat/state`; how far the thread was read, in its unread count. The page tells the server whether the thread
 * is in front of the person on it (`useViewing`), again on every connection.
 */
import { type InfiniteData, type QueryClient, useQueryClient } from "@tanstack/react-query";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type ChatMessage,
  type ChatThread,
  type ChatUnread,
  type JournalItem,
  type Kind,
  keys,
  type LiveEvent,
  type LiveStatus,
  type LiveStream,
} from "@/api";
import { withReaction } from "@/features/chat/reactions";
import { logged, reacted, received, restart, typing } from "@/features/chat/state";
import { closeNotifications } from "@/lib/push";

type Listener = (item: JournalItem) => void;

interface Live {
  status: LiveStatus;
  listen: (listener: Listener) => () => void;
  /** Whether the thread is in front of the person on this page. */
  view: (viewing: boolean) => void;
}

const LiveContext = createContext<Live | null>(null);

// what a live item makes stale elsewhere in the admin, by its kind (the journal's categories)
const STALE: Partial<Record<Kind, readonly (readonly unknown[])[]>> = {
  task: [keys.tasks],
  alert: [keys.alerts],
  memory: [keys.allMemories],
  connection: [keys.connections],
  // its list, each satellite and the devices one may watch: a connection, an update reported, who may use it
  satellite: [keys.satellites, keys.home, keys.mediaDevices],
  presence: [keys.people, keys.home],
  delivery: [keys.messages], // a message passed on, delivered or not
  tool: [keys.confirmations], // a confirmation asked or answered
};

export function LiveProvider({ stream, children }: { stream: LiveStream; children: ReactNode }) {
  const [status, setStatus] = useState<LiveStatus>("connecting");
  const listeners = useRef(new Set<Listener>());
  const queryClient = useQueryClient();
  const page = useRef<{ stream: string | null; viewing: boolean }>({ stream: null, viewing: false });

  const tell = useCallback(() => {
    const { stream: id, viewing } = page.current;
    if (id) void api.viewing(id, viewing).catch(() => undefined); // a word lost only lets one notification ring
  }, []);

  useEffect(
    () =>
      stream.subscribe((event) => {
        if (event.type === "item") {
          for (const listener of listeners.current) listener(event.item);
          for (const queryKey of STALE[event.item.kind] ?? []) void queryClient.invalidateQueries({ queryKey });
        } else if (event.type === "hello") {
          page.current.stream = event.stream;
          restart();
          if (!event.resumed) void queryClient.invalidateQueries({ queryKey: keys.chat }); // something may be missed
          tell();
        } else apply(queryClient, event);
      }, setStatus),
    [stream, queryClient, tell],
  );

  const listen = useCallback((listener: Listener) => {
    listeners.current.add(listener);
    return () => {
      listeners.current.delete(listener);
    };
  }, []);

  const view = useCallback(
    (viewing: boolean) => {
      if (page.current.viewing === viewing) return;
      page.current.viewing = viewing;
      tell();
    },
    [tell],
  );

  const value = useMemo<Live>(() => ({ status, listen, view }), [status, listen, view]);
  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

/** What an event of the thread or the agent changes in the cache. */
function apply(queryClient: QueryClient, event: LiveEvent): void {
  switch (event.type) {
    case "activity":
      queryClient.setQueryData(keys.activity, event.activity);
      return;
    case "received":
      received(event);
      return;
    case "typing":
      typing(event);
      return;
    case "message":
      queryClient.setQueryData<InfiniteData<ChatThread>>(keys.chat, (data) => data && joined(data, event.message));
      logged(event.message.id);
      return;
    case "reaction":
      queryClient.setQueryData<InfiniteData<ChatThread>>(keys.chat, (data) =>
        withReaction(data, event.message, event.by, event.emoji),
      );
      reacted(event);
      return;
    case "read":
      read(queryClient, event.unread);
  }
}

/** How far the thread was read moved (here, on another device, or the agent wrote): every count follows. */
function read(queryClient: QueryClient, unread: ChatUnread): void {
  queryClient.setQueryData(keys.chatUnread, unread);
  queryClient.setQueryData<InfiniteData<ChatThread>>(keys.chat, (data) => {
    const [first, ...rest] = data?.pages ?? [];
    return data && first ? { ...data, pages: [{ ...first, unread }, ...rest] } : data;
  });
  if (!unread.unread) void closeNotifications(); // read here or elsewhere: what rang for it is done
}

/**
 * The thread's pages with a message logged or changed: it takes the place of the one of its id (keeping its
 * reactions, which come by themselves), or joins the newest.
 */
function joined(data: InfiniteData<ChatThread>, message: ChatMessage): InfiniteData<ChatThread> {
  const pages = data.pages.map((page) =>
    page.messages.some((m) => m.id === message.id)
      ? {
          ...page,
          messages: page.messages.map((m) => (m.id === message.id ? { ...message, reactions: m.reactions } : m)),
        }
      : page,
  );
  const [first, ...rest] = pages;
  if (!first || pages.some((page, i) => page !== data.pages[i])) return { ...data, pages };
  const start = first.before !== null ? (first.messages[0]?.position ?? 0) : 0;
  if (message.position < start) return data; // of a page not read yet: it comes with it
  const messages = [...first.messages, message].sort((a, b) => a.position - b.position);
  return { ...data, pages: [{ ...first, messages }, ...rest] };
}

export function useLive(): Live {
  const live = useContext(LiveContext);
  if (!live) throw new Error("useLive outside LiveProvider");
  return live;
}

/** Calls `listener` for each new journal item while the component is mounted. */
export function useLiveItems(listener: Listener): void {
  const { listen } = useLive();
  const latest = useRef(listener);
  latest.current = listener;
  useEffect(() => listen((item) => latest.current(item)), [listen]);
}

/** While mounted, tells the server whether the thread is in front of the person (`inFront`); no more once left. */
export function useViewing(inFront: boolean): void {
  const { view } = useLive();
  useEffect(() => {
    view(inFront);
  }, [view, inFront]);
  useEffect(() => () => view(false), [view]);
}
