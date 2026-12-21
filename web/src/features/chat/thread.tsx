/**
 * The thread with the agent, one for good, as on a messaging app: the agent at the top (its face follows what it
 * does: it listens while the person writes, thinks or works while it answers), the messages read from the journal
 * page by page as one scrolls back and joined by the live stream as they are logged, what was not read marked once as
 * it opens, and the composer. Its answers come whole, as on a messaging app: while one is written, the agent is seen
 * typing. A first meeting opens with the agent introducing itself.
 */

import type { NestorController } from "@nestor-home/character";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronDown, ChevronLeft, Reply, Upload } from "lucide-react";
import {
  createContext,
  type DragEvent,
  memo,
  type ReactNode,
  type RefCallback,
  type RefObject,
  useCallback,
  useContext,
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
  type ChatDraft,
  type ChatMessage,
  type ChatQuote,
  chatQuery,
  chatUnreadQuery,
  keys,
  type Mention,
  mentionsQuery,
  messageOf,
} from "@/api";
import { ApiError } from "@/api/client";
import { AgentFigure, type FigureState } from "@/components/agent-figure";
import { Failure, Loading, Notice } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useViewing } from "@/features/shell/live";
import { visibleSpaces } from "@/features/shell/nav";
import { useInFront } from "@/hooks/use-in-front";
import { useLoadMore } from "@/hooks/use-load-more";
import { useIsMobile, useReducedMotion } from "@/hooks/use-mobile";
import { useT } from "@/i18n";
import { hourMinute } from "@/lib/dates";
import { useMe } from "@/lib/session";
import { cn, randomId } from "@/lib/utils";
import { HoverActions, MessageMenu, QuoteView, Reactions, type Target } from "./actions";
import { AgentSheet } from "./agent-sheet";
import { useAlive } from "./alive";
import { Composer, type ComposerHandle } from "./composer";
import { useMessageKeys, useThreadGestures } from "./gestures";
import { MentionText } from "./mentions";
import { Answer, ARRIVES, Aside, Bubble, FailedText, Files, type Side, Stamp, Typing, UnreadDivider } from "./message";
import { type ChatLive, sending, settled, useChatLive } from "./state";
import { type Entry, layout, type Row } from "./timeline";

const WEB_CHANNEL = "channels:\n  - kind: web"; // what turns the thread on, in the configuration

export function ChatThread() {
  const t = useT();
  const me = useMe();
  const queryClient = useQueryClient();
  const thread = useInfiniteQuery(chatQuery);
  const live = useChatLive();
  const seen = useQuery(chatUnreadQuery).data?.seen;
  const composer = useRef<ComposerHandle>(null);
  const composerBox = useRef<HTMLDivElement>(null);
  const [sent, setSent] = useState(0); // messages sent from this page
  const [composing, setComposing] = useState(false);
  const [sheet, setSheet] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [replying, setReplying] = useState<ChatMessage | null>(null); // the message the next one answers
  const [target, setTarget] = useState<Target | null>(null); // the message whose actions are open
  const reduced = useReducedMotion();
  const pages = thread.data?.pages;
  const newest = pages?.[0];
  const messages = useMemo(() => (pages ? pages.toReversed().flatMap((page) => page.messages) : []), [pages]);
  const scroller = useStickToBottom({ initial: "instant", resize: "smooth" });

  // what the thread was when it opened: how far it had been read if something was not (what comes in while it is open
  // is being read), and whether it was a first meeting
  const opened = useRef<{ seen: number | null; first: boolean } | null>(null);
  if (newest && !opened.current) {
    const { seen } = newest;
    const unread = messages.some((m) => m.role !== "person" && m.position > seen);
    opened.current = { seen: unread ? seen : null, first: !messages.length && !newest.before };
  }

  // read before the stream started, or before a message it brought meanwhile: read again, with what it missed
  const reach = live.reach;
  const readAt = newest?.position;
  useEffect(() => {
    if (readAt !== undefined && readAt < reach) void queryClient.invalidateQueries({ queryKey: keys.chat });
  }, [readAt, reach, queryClient]);

  const inFront = useInFront();
  useSeen(messages.at(-1)?.position ?? 0, seen ?? newest?.seen ?? 0, inFront && scroller.isAtBottom);
  useViewing(inFront && scroller.isAtBottom);
  const older = useOlder(scroller.scrollRef, thread, scroller.isAtBottom);
  const arrived = useMemo(() => messages.filter((m) => m.role === "assistant").length, [messages]);

  const index = useMemo(() => new Map(messages.map((m) => [m.id, m])), [messages]);
  const byId = useRef(index);
  byId.current = index;

  const onSend = async (body: ChatDraft): Promise<boolean> => {
    const id = randomId(); // its id in the thread, once taken
    const answering = replying;
    sending(queryClient, id, body, answering ? quoteOf(answering) : null);
    setReplying(null);
    setSent((count) => count + 1);
    void scroller.scrollToBottom();
    try {
      await api.sendChat({ ...body, id, reply_to: answering?.position ?? null });
      return true;
    } catch (error) {
      settled(queryClient, id);
      setReplying(answering);
      toast.error(messageOf(error));
      return false;
    }
  };

  const reply = useCallback((message: ChatMessage) => {
    setReplying(message);
    composer.current?.focus();
  }, []);

  const open = useCallback((id: string, element: HTMLElement) => {
    const message = byId.current.get(id);
    if (message) setTarget({ message, element });
  }, []);

  useThreadGestures(
    scroller.scrollRef,
    scroller.contentRef,
    {
      onHold: open,
      onReply: (id) => {
        const message = byId.current.get(id);
        if (message) reply(message);
      },
    },
    { reduced, ready: thread.isSuccess },
  );
  const list = useMessageKeys(open);

  // a quoted message: shown in the middle of the thread, a little pulse to find it, the pages before read if need be;
  // the same function all along (what it reads is kept current aside), so that no row is drawn again for it
  const paging = useRef({ thread, reduced });
  paging.current = { thread, reduced };
  const { scrollRef } = scroller;
  const goTo = useCallback(
    async (id: string) => {
      const scroll = scrollRef.current;
      for (let tries = 0; tries < 10; tries++) {
        const { thread, reduced } = paging.current;
        const element = scroll?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(id)}"]`);
        if (element) {
          element.scrollIntoView({ block: "center", behavior: reduced ? "auto" : "smooth" });
          element.focus({ preventScroll: true });
          if (!reduced)
            element.animate([{ scale: 1 }, { scale: 1.04 }, { scale: 1 }], { duration: 480, easing: "ease-out" });
          return;
        }
        if (!thread.hasNextPage) break;
        await thread.fetchNextPage();
        await new Promise(requestAnimationFrame);
      }
      toast(t("chat-quote-gone"));
    },
    [scrollRef, t],
  );

  const actions = useMemo(() => ({ assistant: me.assistant, onReply: reply, onGo: goTo }), [me.assistant, reply, goTo]);

  const onStop = () => void api.stopChat().catch((error) => toast.error(messageOf(error)));

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    if (event.dataTransfer.files.length) composer.current?.add(event.dataTransfer.files);
  };

  const figure = figureOf(live, messages.at(-1), composing);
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
          className="relative min-h-0 flex-1 touch-pan-y overflow-x-hidden overflow-y-auto overscroll-contain [mask-image:linear-gradient(to_bottom,transparent_calc(5.25rem+env(safe-area-inset-top)),black_calc(8.25rem+env(safe-area-inset-top)))] md:[mask-image:linear-gradient(to_bottom,transparent_6.5rem,black_9.5rem)]"
        >
          <div
            ref={scroller.contentRef}
            className="group/thread mx-auto flex w-full max-w-3xl flex-col px-2.5 pt-[calc(8.5rem+env(safe-area-inset-top))] pb-3 sm:px-4 md:pt-40"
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
                offered={!messages.length && !live.pending.length}
              />
            ) : null}
            <ThreadActions.Provider value={actions}>
              <Thread
                list={list}
                messages={messages}
                live={live}
                seen={opened.current?.seen ?? null}
                assistant={me.assistant}
              />
            </ThreadActions.Provider>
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
            replying={replying ? quoteOf(replying) : null}
            onCancelReply={() => setReplying(null)}
            answering={live.typing !== null}
            onSend={onSend}
            onStop={onStop}
            onComposing={setComposing}
          />
        </div>
      ) : null}
      <MessageMenu target={target} onClose={() => setTarget(null)} onReply={reply} />
      <p className="sr-only" aria-live="polite">
        {live.reacted ? t("chat-reaction-of", { emoji: live.reacted, assistant: me.assistant }) : null}
      </p>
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

/** A message as the one that answers it quotes it. */
const quoteOf = (message: ChatMessage): ChatQuote => ({ id: message.id, role: message.role, text: message.text });

/** What a message's actions do, the same for every row: answer it, go to the one a message answers. */
const ThreadActions = createContext<{
  assistant: string;
  onReply: (message: ChatMessage) => void;
  onGo: (id: string) => void;
}>({ assistant: "", onReply: () => undefined, onGo: () => undefined });

/** The agent's face from what happens: thinking while it writes, at work while it uses a tool, concerned when its
 * last answer broke off, listening while the person writes. */
function figureOf(live: ChatLive, last: ChatMessage | undefined, composing: boolean): FigureState {
  if (live.typing) return live.doing ? "working" : "thinking";
  if (composing) return "listening";
  return last?.role === "failed" ? "concerned" : "idle";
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
 * The person told the server what they have seen, as they see it: the newest message, once the page is in front of
 * them and scrolled to the end (`looking`). The sidebar's count follows, from the live stream.
 */
function useSeen(newest: number, seen: number, looking: boolean) {
  const told = useRef(seen);
  useEffect(() => {
    if (!looking || newest <= Math.max(told.current, seen)) return;
    told.current = newest;
    void api.markChatSeen(newest).catch(() => {
      told.current = seen; // told again at the next chance
    });
  }, [newest, seen, looking]);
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
 * What the journal holds, then what it has not logged yet: the messages taken, the agent typing. Laid out again only
 * when one of them changes, not as the composer is written in.
 */
const Thread = memo(function Thread({
  list,
  messages,
  live,
  seen,
  assistant,
}: {
  list: RefCallback<HTMLElement>;
  messages: ChatMessage[];
  live: ChatLive;
  seen: number | null;
  assistant: string;
}) {
  const t = useT();
  const { data: mentions = NO_MENTIONS } = useQuery(mentionsQuery); // what the message sent names, before it is logged
  const rows = useMemo(() => layout(entriesOf(messages, live), seen), [messages, live, seen]);
  return (
    <>
      <p id="chat-keys" className="sr-only">
        {t("chat-keys")}
      </p>
      <ol
        ref={list}
        className="flex flex-col"
        aria-label={t("chat-messages", { assistant })}
        aria-describedby="chat-keys"
      >
        {rows.map((row) => (
          <RowView key={row.key} row={row} assistant={assistant} mentions={mentions} />
        ))}
      </ol>
    </>
  );
});

const NO_MENTIONS: Mention[] = [];

/**
 * The thread's entries: its messages, then the person's messages taken but not logged yet, then the agent typing. A
 * message keeps its row once logged: it is keyed by its id, the one its page gave it.
 */
function entriesOf(messages: ChatMessage[], live: ChatLive): Entry[] {
  const entries: Entry[] = messages.map((message) => ({ kind: "message", key: message.id, at: message.at, message }));
  const logged = new Set(messages.map((m) => m.id));
  for (const pending of live.pending)
    if (!logged.has(pending.id)) entries.push({ kind: "sent", key: pending.id, at: pending.at, sent: pending });
  if (live.typing) entries.push({ kind: "typing", key: "typing", at: live.typing, doing: live.doing });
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

/** A row, drawn again only when it changes: what comes in does not draw the thread again. */
const RowView = memo(
  function RowView({ row, assistant, mentions }: { row: Row; assistant: string; mentions: Mention[] }) {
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
    // what one reacts to or answers: a message of the person's or the agent's, logged
    const message = entry.kind === "message" && entry.message.role !== "failed" ? entry.message : null;
    return (
      <li
        data-message-id={message?.id}
        tabIndex={message ? -1 : undefined}
        className={cn(
          "group/message relative flex min-w-0 flex-col rounded-2xl outline-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ember",
          side === "me" ? "items-end pl-8 sm:pl-16" : "items-start pr-8 sm:pr-16",
          row.opens ? "mt-2.5" : row.joinsAbove ? "mt-0.5" : "mt-1",
          arrives && ARRIVES,
        )}
      >
        <EntryView row={row} assistant={assistant} mentions={mentions} />
        {message ? (
          // shown as the thread is pulled to the left, as on iMessage
          <time
            dateTime={message.at}
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 right-0 translate-x-[calc(100%+0.75rem)] -translate-y-1/2 text-micro text-ink-faint tabular opacity-0 transition-opacity duration-200 group-data-revealed/thread:opacity-100 motion-reduce:transition-none"
          >
            {hourMinute(message.at)}
          </time>
        ) : null}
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
          {entry.sent.quote ? <SentQuote quote={entry.sent.quote} /> : null}
          {entry.sent.files.length ? (
            <Aside side="me">{t("chat-sending-files", { count: entry.sent.files.length })}</Aside>
          ) : null}
          {entry.sent.text ? (
            <Bubble {...shape} className="whitespace-pre-wrap opacity-80">
              <MentionText text={entry.sent.text} mentions={mentions} onAccent />
            </Bubble>
          ) : null}
        </>
      );
    case "typing": {
      const { doing } = entry;
      const label = doing?.site
        ? t("chat-agent-reading", { assistant, site: doing.site })
        : t(doing ? "chat-agent-at-work" : "chat-agent-thinking-label", { assistant });
      return <Typing label={label} doing={doing} />;
    }
    case "message":
      return <MessageView message={entry.message} shape={shape} />;
  }
}

function SentQuote({ quote }: { quote: ChatQuote }) {
  const { assistant, onGo } = useContext(ThreadActions);
  return <QuoteView quote={quote} side="me" assistant={assistant} onGo={onGo} />;
}

function MessageView({
  message,
  shape,
}: {
  message: ChatMessage;
  shape: { side: Side; joinsAbove: boolean; joinsBelow: boolean };
}) {
  const { assistant, onReply, onGo } = useContext(ThreadActions);
  const { side } = shape;
  let body: ReactNode;
  switch (message.role) {
    case "person":
      body = message.text ? (
        <Bubble {...shape} className="whitespace-pre-wrap">
          <MentionText text={message.text} mentions={message.mentions} onAccent />
        </Bubble>
      ) : null;
      break;
    case "assistant":
      body = message.text ? (
        <Bubble {...shape}>
          <Answer text={message.text} />
        </Bubble>
      ) : null;
      break;
    case "failed":
      return (
        <Bubble {...shape} tone="failed">
          <FailedText text={message.text} />
        </Bubble>
      );
  }
  const files = <Files files={message.files} side={side} />;
  return (
    <div className={cn("flex max-w-full flex-col gap-1.5", side === "me" ? "items-end" : "items-start")}>
      {message.reply_to ? <QuoteView quote={message.reply_to} side={side} assistant={assistant} onGo={onGo} /> : null}
      {side === "me" && body ? files : null}
      <div className="flex max-w-full flex-col">
        <div className={cn("flex max-w-full items-center gap-1", side === "me" && "flex-row-reverse")}>
          {/* what the person sees appear as they pull the message to answer it */}
          <span className="relative min-w-0 max-w-full pointer-coarse:select-none pointer-coarse:[-webkit-touch-callout:none]">
            <PullHint />
            {body ?? files}
          </span>
          <HoverActions message={message} side={side} onReply={onReply} />
        </div>
        <Reactions message={message} side={side} assistant={assistant} />
      </div>
      {side === "agent" && body ? files : null}
    </div>
  );
}

/** Beside a message pulled to the right: the reply arrow, coming as it nears the point where it answers. */
function PullHint() {
  return (
    <span
      aria-hidden="true"
      className="pointer-events-none absolute top-1/2 right-full mr-3 grid size-7 -translate-y-1/2 scale-(--pulled) place-items-center rounded-full bg-ink/8 text-ink-muted opacity-(--pulled)"
    >
      <Reply className="size-4" />
    </span>
  );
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
