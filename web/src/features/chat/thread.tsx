/**
 * The thread with the agent, one for good, as on a messaging app: the agent at the top (its face follows what it
 * does: it listens while the person writes, thinks, then speaks as its answer comes in), the messages read from the
 * journal page by page as one scrolls back, what was not read marked once as it opens, the answer being written over
 * them, and the composer. A first meeting opens with the agent introducing itself.
 */

import type { NestorController } from "@nestor-home/character";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronDown, ChevronLeft, Upload } from "lucide-react";
import {
  type DragEvent,
  memo,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { toast } from "sonner";
import { useStickToBottom } from "use-stick-to-bottom";
import {
  api,
  type ChatMessage,
  type ChatMessageIn,
  chatQuery,
  keys,
  type Mention,
  mentionsQuery,
  messageOf,
  type ChatThread as Page,
} from "@/api";
import { ApiError } from "@/api/client";
import { AgentFigure, type FigureState } from "@/components/agent-figure";
import { Failure, Loading, Notice } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useLiveItems } from "@/features/shell/live";
import { visibleSpaces } from "@/features/shell/nav";
import { useInFront } from "@/hooks/use-in-front";
import { useLoadMore } from "@/hooks/use-load-more";
import { useIsMobile } from "@/hooks/use-mobile";
import { useT } from "@/i18n";
import { useViewingThread } from "@/lib/push";
import { useMe } from "@/lib/session";
import { cn } from "@/lib/utils";
import { AgentSheet } from "./agent-sheet";
import { useAlive } from "./alive";
import { Composer, type ComposerHandle } from "./composer";
import { dismiss, keptRow, type LiveAnswer, rejoin, rowOf, send, useLiveAnswer } from "./live";
import { MentionText } from "./mentions";
import { Answer, ARRIVES, Aside, Bubble, CopyAnswer, FailedText, Files, Stamp, Typing, UnreadDivider } from "./message";
import { type Entry, layout, type Row } from "./timeline";

const WEB_CHANNEL = "channels:\n  - kind: web"; // what turns the thread on, in the configuration

export function ChatThread() {
  const t = useT();
  const me = useMe();
  const queryClient = useQueryClient();
  const thread = useInfiniteQuery(chatQuery);
  const live = useLiveAnswer();
  const composer = useRef<ComposerHandle>(null);
  const composerBox = useRef<HTMLDivElement>(null);
  const [sent, setSent] = useState(0); // messages sent from this page
  const [composing, setComposing] = useState(false);
  const [sheet, setSheet] = useState(false);
  const [dragging, setDragging] = useState(false);
  const pages = thread.data?.pages;
  const newest = pages?.[0];
  const messages = useMemo(() => (pages ? pages.toReversed().flatMap((page) => page.messages) : []), [pages]);
  const scroller = useStickToBottom({ initial: "instant", resize: "smooth" });

  // what the thread was when it opened: how far it had been read if something was not (what comes in while it is open
  // is being read), and whether it was a first meeting
  const opened = useRef<{ seen: number | null; first: boolean } | null>(null);
  if (newest && !opened.current) {
    const { seen } = newest.unread;
    const unread = messages.some((m) => m.role !== "person" && m.position > seen);
    opened.current = { seen: unread ? seen : null, first: !messages.length && !newest.before };
  }

  // what is new in the journal joins the thread where it is: the pages already read stay as they are, and so does the
  // view; however much comes in at once, the newest page is read once at a time
  const settled = useMemo(
    () =>
      coalesced(async () => {
        const fresh = await api.chat(null);
        queryClient.setQueryData(chatQuery.queryKey, (data) =>
          data ? { ...data, pages: merged(data.pages, fresh) } : data,
        );
      }),
    [queryClient],
  );

  // the count on the rail follows what the thread read
  const unread = newest?.unread;
  useEffect(() => {
    if (unread) queryClient.setQueryData(keys.chatUnread, unread);
  }, [unread, queryClient]);

  // opened while an answer is being written (another tab, a reload): follow it from its start
  const answering = newest?.answering;
  // biome-ignore lint/correctness/useExhaustiveDependencies: once per answer
  useEffect(() => {
    if (answering) void rejoin(settled).catch(() => undefined);
  }, [answering]);

  // what comes in by itself (an alert, a task's result, a tool called on the way) is read again from the journal
  useLiveItems((item) => {
    if (unread && item.links.session === unread.session) void settled();
  });

  const inFront = useInFront();
  useSeen(messages.at(-1)?.position ?? 0, unread?.seen ?? 0, inFront && scroller.isAtBottom);
  useViewingThread(inFront);
  const older = useOlder(scroller.scrollRef, thread, scroller.isAtBottom);
  const arrived = useMemo(() => messages.filter((m) => m.role === "assistant").length, [messages]);

  const onSend = async (body: ChatMessageIn): Promise<boolean> => {
    if (live?.state === "failed") dismiss();
    try {
      setSent((count) => count + 1);
      await send(body, settled);
      void scroller.scrollToBottom();
      return true;
    } catch (error) {
      toast.error(messageOf(error));
      return false;
    }
  };

  const onStop = () => void api.stopChat().catch((error) => toast.error(messageOf(error)));

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    if (event.dataTransfer.files.length) composer.current?.add(event.dataTransfer.files);
  };

  const figure = figureOf(live, composing);
  const onReady = useAlive({
    figure,
    composer: composerBox,
    sent,
    arrived,
  });

  if (thread.error instanceof ApiError && ["chat_off", "chat_needs_person"].includes(thread.error.code)) {
    return (
      <div className="mx-auto w-full max-w-xl px-4 pt-8 md:pt-16">
        <h1 className="display-2 mb-6 text-ink">{me.assistant}</h1>
        <Notice tone="attention">
          <p>{thread.error.message}</p>
          {thread.error.code === "chat_off" ? <pre className="code-block mt-3">{WEB_CHANNEL}</pre> : null}
        </Notice>
      </div>
    );
  }

  const busy = live !== null && (live.state === "waiting" || live.state === "writing");

  return (
    <section
      className="relative flex min-h-0 flex-1 flex-col"
      aria-label={t("chat-title", { assistant: me.assistant })}
      onDragOver={(event) => {
        if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          setDragging(true);
        }
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={onDrop}
    >
      <Head figure={figure} onOpen={() => setSheet(true)} onReady={onReady} />
      <AgentSheet open={sheet} onOpenChange={setSheet} />
      {thread.isPending ? (
        <div className="mx-auto w-full max-w-3xl px-4 pt-40">
          <Loading lines={4} />
        </div>
      ) : thread.error ? (
        <div className="mx-auto w-full max-w-3xl px-4 pt-40">
          <Failure error={thread.error} retry={thread.refetch} />
        </div>
      ) : (
        <div
          ref={scroller.scrollRef}
          className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain [mask-image:linear-gradient(to_bottom,transparent_calc(5.25rem+env(safe-area-inset-top)),black_calc(8.25rem+env(safe-area-inset-top)))] md:[mask-image:linear-gradient(to_bottom,transparent_6.5rem,black_9.5rem)]"
        >
          <div
            ref={scroller.contentRef}
            className="mx-auto flex w-full max-w-3xl flex-col px-2.5 pt-[calc(8.5rem+env(safe-area-inset-top))] pb-3 sm:px-4 md:pt-40"
          >
            {thread.hasNextPage ? older : null}
            {opened.current?.first ? (
              <FirstMeeting
                assistant={me.assistant}
                onSuggest={(suggestion) =>
                  suggestion.send
                    ? void onSend({ text: suggestion.text, files: [] })
                    : composer.current?.write(suggestion.text)
                }
                offered={!messages.length && !live}
              />
            ) : null}
            <Thread messages={messages} live={live} seen={opened.current?.seen ?? null} assistant={me.assistant} />
          </div>
        </div>
      )}
      {thread.isSuccess ? (
        <div
          ref={composerBox}
          className="relative mx-auto w-full max-w-3xl px-2.5 pt-1 pb-[calc(0.625rem+env(safe-area-inset-bottom))] sm:px-4 md:pb-4"
        >
          {scroller.isAtBottom ? null : (
            <Button
              variant="outline"
              size="icon"
              onClick={() => void scroller.scrollToBottom()}
              aria-label={t("chat-scroll-down")}
              className="absolute -top-12 left-1/2 -translate-x-1/2 animate-in rounded-full bg-paper-raised shadow-(--lift) duration-200 fade-in-0 zoom-in-90 motion-reduce:animate-none"
            >
              <ChevronDown />
            </Button>
          )}
          <Composer
            ref={composer}
            assistant={me.assistant}
            answering={busy}
            onSend={onSend}
            onStop={onStop}
            onComposing={setComposing}
          />
        </div>
      ) : null}
      {dragging ? (
        <div className="pointer-events-none absolute inset-2 z-20 grid animate-in place-items-center rounded-(--radius-surface) border-2 border-dashed border-ember bg-paper/90 duration-150 fade-in-0 motion-reduce:animate-none">
          <p className="flex items-center gap-2 text-ink">
            <Upload className="size-5 text-ember" aria-hidden="true" />
            {t("chat-drop")}
          </p>
        </div>
      ) : null}
    </section>
  );
}

/** The agent's face from what happens: thinking until its first words, speaking while they come, at work while it
 * uses a tool between two messages, concerned when its answer broke off, listening while the person writes. */
function figureOf(live: LiveAnswer | null, composing: boolean): FigureState {
  if (live?.state === "failed") return "concerned";
  if (live?.state === "waiting" || live?.state === "writing") {
    if (live.writing) return "speaking";
    return live.working ? "working" : "thinking";
  }
  return composing ? "listening" : "idle";
}

/**
 * At the top, as in a messaging app, floating over the messages that scroll under a soft fade: the agent's face on a
 * small pill with its name, alive (`useAlive`); the whole opens its sheet. On a phone, where the thread has the whole
 * screen, a way back to the rest of the admin beside it.
 */
function Head({
  figure,
  onOpen,
  onReady,
}: {
  figure: FigureState;
  onOpen: () => void;
  onReady: (controller: NestorController) => void;
}) {
  const t = useT();
  const me = useMe();
  const mobile = useIsMobile();
  const back = visibleSpaces(me.scopes).spaces.find((space) => space.to !== "/chat") ?? null;
  const doing = figure === "idle" ? null : t(`chat-agent-${figure}`);
  return (
    <header className="pointer-events-none absolute inset-x-0 top-0 z-10 flex justify-center px-4 pt-[calc(0.25rem+env(safe-area-inset-top))] md:pt-2">
      {mobile && back ? (
        <Link
          to={back.to}
          aria-label={t("chat-back", { space: t(back.label, { assistant: me.assistant }) })}
          className="pointer-events-auto absolute top-[calc(1.25rem+env(safe-area-inset-top))] left-2 grid size-10 place-items-center rounded-full text-ink-muted transition-colors hover:bg-ink/5 hover:text-ink"
        >
          <ChevronLeft className="size-5" aria-hidden="true" />
        </Link>
      ) : null}
      <h1 className="pointer-events-auto min-w-0">
        <button
          type="button"
          onClick={onOpen}
          aria-haspopup="dialog"
          className="group flex flex-col items-center rounded-2xl outline-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ember"
        >
          <AgentFigure
            state={figure}
            size={mobile ? "head" : "head-lg"}
            live={LIFE}
            onReady={onReady}
            className="relative z-[1] -mb-3"
          />
          <span className="max-w-48 truncate rounded-full bg-paper-raised/90 px-3 pt-0.5 pb-px font-sans text-meta font-medium text-ink shadow-[0_0_0_1px_var(--rule),var(--lift)] backdrop-blur-sm transition-shadow group-hover:shadow-[0_0_0_1px_var(--rule-strong),var(--lift-hover)]">
            {me.assistant}
          </span>
        </button>
      </h1>
      <p className="sr-only" aria-live="polite">
        {doing}
      </p>
    </header>
  );
}

const LIFE = { autoBlink: true, saccades: true }; // blinks and small glances of its own

/**
 * `read` once at a time: called while it runs, it runs once more after, and every call in between waits for that one
 * (what they wait for is read after they asked).
 */
function coalesced(read: () => Promise<void>): () => Promise<void> {
  let running: Promise<void> | null = null;
  let next: Promise<void> | null = null;
  const run = (): Promise<void> => {
    if (!running) {
      running = read().finally(() => {
        running = null;
      });
      return running;
    }
    next ??= running
      .catch(() => undefined)
      .then(() => {
        next = null;
        return run();
      });
    return next;
  };
  return run;
}

/**
 * The person told the server what they have seen, as they see it: the newest message, once the page is in front of
 * them and scrolled to the end (`looking`). The sidebar's count follows.
 */
function useSeen(newest: number, seen: number, looking: boolean) {
  const queryClient = useQueryClient();
  const told = useRef(seen);
  useEffect(() => {
    if (!looking || newest <= Math.max(told.current, seen)) return;
    told.current = newest;
    void api
      .markChatSeen(newest)
      .then((unread) => queryClient.setQueryData(keys.chatUnread, unread))
      .catch(() => {
        told.current = seen; // told again at the next chance
      });
  }, [newest, seen, looking, queryClient]);
}

/**
 * The way to the messages before: a button at the top that loads them as it comes into view once the person scrolls
 * back (or on a click), the reading place kept where it was while they come in above.
 */
function useOlder(
  scrollRef: RefObject<HTMLElement | null>,
  thread: {
    fetchNextPage: () => Promise<unknown>;
    isFetchingNextPage: boolean;
    hasNextPage: boolean;
    data?: { pages: unknown[] };
  },
  atBottom: boolean, // where the thread opens: nothing is read before the person scrolls back
) {
  const t = useT();
  const before = useRef<{ height: number; top: number } | null>(null);
  const { fetchNextPage, isFetchingNextPage, hasNextPage } = thread;
  const count = thread.data?.pages.length ?? 0;

  const load = useCallback(() => {
    const scroll = scrollRef.current;
    if (isFetchingNextPage) return;
    if (scroll) before.current = { height: scroll.scrollHeight, top: scroll.scrollTop };
    void fetchNextPage();
  }, [scrollRef, fetchNextPage, isFetchingNextPage]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: once the page before has come in
  useLayoutEffect(() => {
    const scroll = scrollRef.current;
    if (!scroll || !before.current) return;
    scroll.scrollTop = before.current.top + (scroll.scrollHeight - before.current.height);
    before.current = null;
  }, [count]);

  const button = useLoadMore<HTMLButtonElement>(load, {
    more: hasNextPage && !isFetchingNextPage && !atBottom,
    margin: "200px 0px 0px 0px",
    root: scrollRef,
  });

  return (
    <div className="flex justify-center pt-2 pb-4">
      <Button ref={button} variant="ghost" size="sm" onClick={load} disabled={isFetchingNextPage}>
        {t(isFetchingNextPage ? "chat-earlier-loading" : "chat-earlier")}
      </Button>
    </div>
  );
}

/**
 * The newest page read again, joined to the pages in the cache: what it has beyond the first page joins it, what both
 * have is taken from it (a message stopped since), and the first page keeps where the older pages start.
 */
function merged(pages: Page[], fresh: Page): Page[] {
  const [first, ...rest] = pages;
  if (!first) return [fresh];
  const last = first.messages.at(-1)?.position ?? 0;
  // more came in than a page holds: what is between was never read, so the cached pages give way to the fresh one
  if (fresh.before !== null && fresh.before > last) return [fresh];
  const now = new Map(fresh.messages.map((message) => [message.id, message]));
  const messages = [
    ...first.messages.map((message) => now.get(message.id) ?? message),
    ...fresh.messages.filter((message) => message.position > last),
  ];
  return [{ ...fresh, before: first.before, messages }, ...rest];
}

/** What the journal holds, then what it has not logged yet: the message sent, the answer as it is written. */
function Thread({
  messages,
  live,
  seen,
  assistant,
}: {
  messages: ChatMessage[];
  live: LiveAnswer | null;
  seen: number | null;
  assistant: string;
}) {
  const t = useT();
  const { data: mentions = NO_MENTIONS } = useQuery(mentionsQuery); // what the message sent names, before it is logged
  const rows = layout(entriesOf(messages, live, new Date().toISOString()), seen);
  return (
    <ol className="flex flex-col" aria-label={t("chat-messages", { assistant })}>
      {rows.map((row) => (
        <RowView key={row.key} row={row} assistant={assistant} mentions={mentions} />
      ))}
    </ol>
  );
}

const NO_MENTIONS: Mention[] = [];

/**
 * The thread's entries: its messages, then what the answer being written has that the journal has not logged yet
 * (the message sent, the answer's messages), known by the ids the stream gave them. A message sent or written from
 * this page keeps the row it had before it was logged (`keptRow`): nothing is drawn again.
 */
function entriesOf(messages: ChatMessage[], live: LiveAnswer | null, now: string): Entry[] {
  const logged = new Set<string>();
  const entries: Entry[] = messages.map((message) => {
    const key = keptRow(message.id);
    if (key) logged.add(key);
    return { kind: "message", key: key ?? message.id, at: message.at, message };
  });
  if (!live) return entries;
  const sent = rowOf(live, "sent");
  if (live.sent && !logged.has(sent)) entries.push({ kind: "sent", key: sent, at: now, sent: live.sent });
  live.messages.forEach((text, i) => {
    const key = rowOf(live, i);
    const streaming = live.writing && i === live.messages.length - 1;
    if (!logged.has(key)) entries.push({ kind: "writing", key, at: now, text, streaming });
  });
  if (live.state === "waiting" || (live.state === "writing" && !live.writing))
    entries.push({ kind: "typing", key: "typing", at: now, doing: live.working });
  if (live.state === "failed") entries.push({ kind: "failed", key: "failed", at: now, text: live.error ?? "" });
  return entries;
}

/** Whether two rows draw the same: each field the same, and those of their entries (a message is kept as read). */
function sameRow(a: Row, b: Row): boolean {
  if (a.kind === "entry" && b.kind === "entry")
    return shallow({ ...a, entry: null }, { ...b, entry: null }) && shallow(a.entry, b.entry);
  return shallow(a, b);
}

function shallow(a: object, b: object): boolean {
  const one = Object.entries(a);
  const other = b as Record<string, unknown>;
  return one.length === Object.keys(b).length && one.every(([key, value]) => Object.is(value, other[key]));
}

/** A row, drawn again only when it changes: the answer being written does not draw the thread again. */
const RowView = memo(
  function RowView({ row, assistant, mentions }: { row: Row; assistant: string; mentions: Mention[] }) {
    const t = useT();
    if (row.kind === "stamp")
      return (
        <li>
          <Stamp at={row.at} />
        </li>
      );
    if (row.kind === "unread")
      return (
        <li>
          <UnreadDivider />
        </li>
      );
    const { entry, side } = row;
    const arrives = entry.kind === "sent" || entry.kind === "typing";
    return (
      <li
        className={cn(
          "flex min-w-0 flex-col",
          side === "me" ? "items-end pl-8 sm:pl-16" : "items-start pr-8 sm:pr-16",
          row.opens ? "mt-2.5" : row.joinsAbove ? "mt-0.5" : "mt-1",
          arrives && ARRIVES,
        )}
      >
        <EntryView row={row} assistant={assistant} mentions={mentions} />
        {entry.kind === "message" && entry.message.interrupted ? <Aside side={side}>{t("chat-stopped")}</Aside> : null}
      </li>
    );
  },
  (before, after) =>
    before.assistant === after.assistant && before.mentions === after.mentions && sameRow(before.row, after.row),
);

function EntryView({
  row,
  assistant,
  mentions,
}: {
  row: Extract<Row, { kind: "entry" }>;
  assistant: string;
  mentions: Mention[];
}) {
  const t = useT();
  const { entry, side, joinsAbove, joinsBelow } = row;
  const shape = { side, joinsAbove, joinsBelow };
  switch (entry.kind) {
    case "sent":
      return (
        <>
          {entry.sent.files?.length ? (
            <Aside side="me">{t("chat-sending-files", { count: entry.sent.files.length })}</Aside>
          ) : null}
          {entry.sent.text ? (
            <Bubble {...shape} className="whitespace-pre-wrap opacity-80">
              <MentionText text={entry.sent.text} mentions={mentions} onAccent />
            </Bubble>
          ) : null}
        </>
      );
    case "writing":
      return (
        <Bubble {...shape}>
          <Answer text={entry.text} streaming={entry.streaming} />
        </Bubble>
      );
    case "typing": {
      const { doing } = entry;
      const label = doing?.site
        ? t("chat-agent-reading", { assistant, site: doing.site })
        : t(doing ? "chat-agent-at-work" : "chat-agent-thinking-label", { assistant });
      return <Typing label={label} doing={doing} />;
    }
    case "failed":
      return (
        <Bubble {...shape} tone="failed">
          <FailedText text={entry.text || t("chat-failed")} />
        </Bubble>
      );
    case "message":
      return <MessageView message={entry.message} shape={shape} />;
  }
}

function MessageView({
  message,
  shape,
}: {
  message: ChatMessage;
  shape: { side: "me" | "agent"; joinsAbove: boolean; joinsBelow: boolean };
}) {
  switch (message.role) {
    case "person":
      return (
        <div className="flex max-w-full flex-col items-end gap-1.5">
          <Files files={message.files} side="me" />
          {message.text ? (
            <Bubble {...shape} className="whitespace-pre-wrap">
              <MentionText text={message.text} mentions={message.mentions} onAccent />
            </Bubble>
          ) : null}
        </div>
      );
    case "assistant":
      return (
        <div className="group/bubble flex max-w-full flex-col items-start gap-1.5">
          {message.text ? (
            <div className="flex max-w-full items-end gap-1">
              <Bubble {...shape}>
                <Answer text={message.text} />
              </Bubble>
              <CopyAnswer text={message.text} />
            </div>
          ) : null}
          <Files files={message.files} side="agent" />
        </div>
      );
    case "failed":
      return (
        <Bubble {...shape} tone="failed">
          <FailedText text={message.text} />
        </Bubble>
      );
  }
}

interface Suggestion {
  label: string;
  text: string;
  send: boolean; // sent at once, or written in the composer to finish
}

/** The first time: the agent says who it is and what it does, and offers a few first things to ask. */
function FirstMeeting({
  assistant,
  offered,
  onSuggest,
}: {
  assistant: string;
  offered: boolean;
  onSuggest: (suggestion: Suggestion) => void;
}) {
  const t = useT();
  const suggestions: Suggestion[] = [
    { label: t("chat-suggest-morning"), text: t("chat-suggest-morning-text"), send: true },
    { label: t("chat-suggest-abilities"), text: t("chat-suggest-abilities-text"), send: true },
    { label: t("chat-suggest-remember"), text: t("chat-suggest-remember-text"), send: false },
  ];
  const bubbles = [t("chat-intro-hello", { assistant }), t("chat-intro-what", { assistant })];
  return (
    <div className="flex flex-col items-start gap-0.5 pt-4 pr-8 sm:pr-16">
      {bubbles.map((text, i) => (
        <div key={text} className={cn(ARRIVES, "fill-mode-both")} style={{ animationDelay: `${i * 450}ms` }}>
          <Bubble side="agent" joinsAbove={i > 0} joinsBelow={i < bubbles.length - 1}>
            {text}
          </Bubble>
        </div>
      ))}
      {offered ? (
        <ul
          className={cn("mt-4 flex flex-wrap gap-2", ARRIVES, "fill-mode-both")}
          style={{ animationDelay: "900ms" }}
          aria-label={t("chat-suggestions")}
        >
          {suggestions.map((suggestion) => (
            <li key={suggestion.label}>
              <Button variant="outline" className="h-9 rounded-full px-4" onClick={() => onSuggest(suggestion)}>
                {suggestion.label}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
