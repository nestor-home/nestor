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
import { type DragEvent, type RefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useStickToBottom } from "use-stick-to-bottom";
import {
  api,
  type ChatMessage,
  type ChatMessageIn,
  chatQuery,
  keys,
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
import { useIsMobile } from "@/hooks/use-mobile";
import { useT } from "@/i18n";
import { useViewingThread } from "@/lib/push";
import { useMe } from "@/lib/session";
import { cn } from "@/lib/utils";
import { AgentSheet } from "./agent-sheet";
import { useAlive } from "./alive";
import { Composer, type ComposerHandle } from "./composer";
import { currentAnswer, dismiss, type LiveAnswer, rejoin, send, useLiveAnswer } from "./live";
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
  const messages = pages ? pages.toReversed().flatMap((page) => page.messages) : [];
  const scroller = useStickToBottom({ initial: "instant", resize: "smooth" });

  // what the thread was when it opened: how far it had been read if something was not (what comes in while it is open
  // is being read), and whether it was a first meeting
  const opened = useRef<{ seen: number | null; first: boolean } | null>(null);
  if (newest && !opened.current) {
    const unread = messages.some((m) => m.role !== "person" && m.position > newest.seen);
    opened.current = { seen: unread ? newest.seen : null, first: !messages.length && !newest.before };
  }

  // what is new in the journal joins the thread where it is: the pages already read stay as they are, and so does the view
  // and the message sent and its answer keep the rows they had before they were logged (`keep`)
  const aliases = useRef(new Map<string, string>());
  const settled = useCallback(async () => {
    const fresh = await api.chat(null);
    const data = queryClient.setQueryData(chatQuery.queryKey, (data) =>
      data ? { ...data, pages: merged(data.pages, fresh) } : data,
    );
    if (data)
      keep(
        aliases.current,
        currentAnswer(),
        data.pages.toReversed().flatMap((page) => page.messages),
      );
  }, [queryClient]);

  // opened while an answer is being written (another tab, a reload): follow it from its start
  const answering = newest?.answering;
  // biome-ignore lint/correctness/useExhaustiveDependencies: once per answer, with the messages it found
  useEffect(() => {
    if (answering) void rejoin(openedAt(messages), settled).catch(() => undefined);
  }, [answering]);

  // what comes in by itself (an alert, a task's result, a tool called on the way) is read again from the journal
  useLiveItems((item) => {
    const session = item.links.session;
    if (newest && session === newest.session) void settled();
  });

  useSeen(messages.at(-1)?.position ?? 0, newest?.seen ?? 0, scroller.isAtBottom);
  useViewingThread();
  const older = useOlder(scroller.scrollRef, thread);

  const onSend = async (body: ChatMessageIn): Promise<boolean> => {
    if (live?.state === "failed") dismiss();
    try {
      setSent((count) => count + 1);
      await send(body, messages.at(-1)?.position ?? 0, settled);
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
    arrived: messages.filter((m) => m.role === "assistant").length,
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
            <Thread
              messages={messages}
              live={live}
              seen={opened.current?.seen ?? null}
              assistant={me.assistant}
              aliases={aliases.current}
            />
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
 * The person told the server what they have seen, as they see it: the newest message, once the page is in front and
 * scrolled to the end. The sidebar's count follows.
 */
function useSeen(newest: number, seen: number, atBottom: boolean) {
  const queryClient = useQueryClient();
  const told = useRef(seen);
  const [visible, setVisible] = useState(() => document.visibilityState === "visible");
  useEffect(() => {
    const onChange = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  useEffect(() => {
    if (!visible || !atBottom || newest <= Math.max(told.current, seen)) return;
    told.current = newest;
    void api
      .markChatSeen(newest)
      .then((unread) => queryClient.setQueryData(keys.chatUnread, unread))
      .catch(() => {
        told.current = seen; // told again at the next chance
      });
  }, [newest, seen, visible, atBottom, queryClient]);
}

/**
 * The way to the messages before: a button at the top that loads them as it comes into view (or on a click), the
 * reading place kept where it was while they come in above.
 */
function useOlder(
  scrollRef: RefObject<HTMLElement | null>,
  thread: { fetchNextPage: () => Promise<unknown>; isFetchingNextPage: boolean; data?: { pages: unknown[] } },
) {
  const t = useT();
  const button = useRef<HTMLButtonElement>(null);
  const before = useRef<{ height: number; top: number } | null>(null);
  const { fetchNextPage, isFetchingNextPage } = thread;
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

  useEffect(() => {
    const target = button.current;
    if (!target || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(([entry]) => entry?.isIntersecting && load(), {
      root: scrollRef.current,
      rootMargin: "200px 0px 0px 0px",
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, [load, scrollRef]);

  return (
    <div className="flex justify-center pt-2 pb-4">
      <Button ref={button} variant="ghost" size="sm" onClick={load} disabled={isFetchingNextPage}>
        {t(isFetchingNextPage ? "chat-earlier-loading" : "chat-earlier")}
      </Button>
    </div>
  );
}

/**
 * What the journal logged of the answer being written: the message sent (what came in meanwhile, the agent coming
 * back with a task's result, comes before it, never in the answer), then the answer's messages.
 */
function logOf(live: LiveAnswer | null, messages: ChatMessage[]): { own: ChatMessage | null; logged: ChatMessage[] } {
  if (!live) return { own: null, logged: [] };
  const since = messages.filter((m) => m.position > live.after);
  const at = live.sent ? since.findIndex((m) => m.role === "person") : -1;
  const answered = live.sent ? (at < 0 ? [] : since.slice(at + 1)) : since;
  return { own: since[at] ?? null, logged: answered.filter((m) => m.role === "assistant") };
}

/**
 * The message sent and the answer's messages, once logged, keep the keys they had before: their rows stay, nothing is
 * drawn again. Kept for as long as the page is open.
 */
function keep(aliases: Map<string, string>, live: LiveAnswer | null, messages: ChatMessage[]): void {
  if (!live) return;
  const { own, logged } = logOf(live, messages);
  if (own && live.sent) aliases.set(own.id, `sent-${live.after}`);
  logged.forEach((message, i) => {
    aliases.set(message.id, `writing-${live.after}-${i}`);
  });
}

/**
 * The newest page read again, joined to the pages in the cache: what it has beyond the first page joins it, what both
 * have is taken from it (a message stopped since), and the first page keeps where the older pages start.
 */
function merged(pages: Page[], fresh: Page): Page[] {
  const [first, ...rest] = pages;
  if (!first) return [fresh];
  const last = first.messages.at(-1)?.position ?? 0;
  const now = new Map(fresh.messages.map((message) => [message.id, message]));
  const messages = [
    ...first.messages.map((message) => now.get(message.id) ?? message),
    ...fresh.messages.filter((message) => message.position > last),
  ];
  return [{ ...fresh, before: first.before, messages }, ...rest];
}

/** Where the turn being answered opened: the person's message, the last one logged. */
function openedAt(messages: ChatMessage[]): number {
  return messages.findLast((m) => m.role === "person")?.position ?? 0;
}

/** What the journal holds, then what it has not logged yet: the message sent, the answer as it is written. */
function Thread({
  messages,
  live,
  seen,
  assistant,
  aliases,
}: {
  messages: ChatMessage[];
  live: LiveAnswer | null;
  seen: number | null;
  assistant: string;
  aliases: Map<string, string>;
}) {
  const t = useT();
  const now = new Date().toISOString();
  // what the journal has not logged yet: the message sent, then the answer's messages beyond those it logged; what
  // came in meanwhile (the agent coming back with a task's result) comes before the message sent, never in the answer
  const { own, logged } = logOf(live, messages);
  const pending = live?.sent && !own ? live.sent : null;
  const written = live ? live.messages.slice(logged.length) : [];
  const waiting = live && (live.state === "waiting" || (live.state === "writing" && !live.writing));

  const turn = live ? `${live.after}` : "";
  keep(aliases, live, messages);
  const entries: Entry[] = messages.map((message) => ({
    kind: "message",
    key: aliases.get(message.id) ?? message.id,
    at: message.at,
    message,
  }));
  if (pending) entries.push({ kind: "sent", key: `sent-${turn}`, at: now, sent: pending });
  written.forEach((text, i) => {
    const streaming = Boolean(live?.writing) && i === written.length - 1;
    entries.push({ kind: "writing", key: `writing-${turn}-${logged.length + i}`, at: now, text, streaming });
  });
  if (waiting) entries.push({ kind: "typing", key: "typing", at: now, doing: live.working });
  if (live?.state === "failed") entries.push({ kind: "failed", key: "failed", at: now, text: live.error ?? "" });

  return (
    <ol className="flex flex-col" aria-label={t("chat-messages", { assistant })}>
      {layout(entries, seen).map((row) => (
        <RowView key={row.key} row={row} assistant={assistant} />
      ))}
    </ol>
  );
}

function RowView({ row, assistant }: { row: Row; assistant: string }) {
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
      <EntryView row={row} assistant={assistant} />
      {entry.kind === "message" && entry.message.interrupted ? <Aside side={side}>{t("chat-stopped")}</Aside> : null}
    </li>
  );
}

function EntryView({ row, assistant }: { row: Extract<Row, { kind: "entry" }>; assistant: string }) {
  const t = useT();
  const { data: mentions = [] } = useQuery(mentionsQuery); // what the message sent names, before it is logged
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
