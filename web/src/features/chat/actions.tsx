/**
 * What one does with a message, as on a messaging app. Under a bubble, the reactions it has; above a person's, the
 * message it answers, which leads back to it. Beside a bubble, where there is a pointer that hovers, a button to react
 * and one to answer it (and to copy the agent's). Held down on a phone, right-clicked, or opened from the keyboard,
 * the same actions in one place over the message: the quick reactions with the whole picker behind `+`, Reply, Copy.
 */
import { Check, Copy, Plus, Reply, SmilePlus } from "lucide-react";
import { type ReactNode, useRef, useState } from "react";
import type { ChatMessage, ChatQuote } from "@/api";
import { useCopy } from "@/components/copy-field";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useT } from "@/i18n";
import { cn } from "@/lib/utils";
import { EmojiPicker } from "./emoji-picker";
import type { Side } from "./message";
import { mine, QUICK, useReact } from "./reactions";

/** The six quick reactions, the person's own pressed, then `+` for every emoji; `onDone` once one is chosen. */
export function ReactionBar({ message, onDone }: { message: ChatMessage; onDone: () => void }) {
  const t = useT();
  const react = useReact();
  const [picking, setPicking] = useState(false);
  const own = mine(message);
  const pick = (emoji: string) => {
    react(message, emoji);
    onDone();
  };
  if (picking) return <EmojiPicker onPick={pick} />;
  return (
    <fieldset aria-label={t("chat-react")} className="m-0 flex min-w-0 items-center gap-0.5 border-0 p-1">
      {QUICK.map((emoji) => (
        <button
          key={emoji}
          type="button"
          onClick={() => pick(emoji)}
          aria-pressed={own === emoji}
          aria-label={t(own === emoji ? "chat-react-undo" : "chat-react-with", { emoji })}
          className={cn(
            "grid size-10 place-items-center rounded-full text-[1.375rem] leading-none transition-transform duration-150 hover:scale-115 focus-visible:outline-2 focus-visible:outline-ember active:scale-95 motion-reduce:transition-none motion-reduce:hover:scale-100",
            own === emoji && "bg-ember/15",
          )}
        >
          {emoji}
        </button>
      ))}
      <button
        type="button"
        onClick={() => setPicking(true)}
        aria-label={t("chat-react-more")}
        className="grid size-10 place-items-center rounded-full text-ink-muted hover:bg-ink/5 hover:text-ink focus-visible:outline-2 focus-visible:outline-ember"
      >
        <Plus className="size-5" aria-hidden="true" />
      </button>
    </fieldset>
  );
}

// over the shared popover: as round as a bubble, lifted, nothing between its parts
const CARD =
  "w-auto gap-0 rounded-[1.375rem] border-0 p-0 shadow-[0_0_0_1px_var(--rule),var(--lift-hover)] duration-150 motion-reduce:animate-none";

/** The message whose actions are open, and the bubble they open over. */
export interface Target {
  message: ChatMessage;
  element: HTMLElement;
}

/**
 * The actions of a message, over it: held down on a phone (the rest of the thread dimmed), right-clicked, or opened
 * from the keyboard. Escape, a tap aside or an action closes it, and the focus goes back to the message.
 */
export function MessageMenu({
  target,
  onClose,
  onReply,
}: {
  target: Target | null;
  onClose: () => void;
  onReply: (message: ChatMessage) => void;
}) {
  const t = useT();
  const [kept, setKept] = useState<Target | null>(target); // still drawn while it closes
  if (target && target !== kept) setKept(target);
  const shown = target ?? kept;
  // Reply waits for the actions to have closed, so that the focus goes to the composer, not back to the message
  const answering = useRef<ChatMessage | null>(null);
  return (
    <Popover
      open={target !== null}
      onOpenChange={(open) => !open && onClose()}
      onOpenChangeComplete={(open) => {
        const message = answering.current;
        answering.current = null;
        if (!open && message) onReply(message);
      }}
    >
      <PopoverContent
        anchor={shown?.element}
        side="top"
        align={shown?.message.role === "person" ? "end" : "start"}
        sideOffset={8}
        collisionPadding={12}
        backdrop="fixed inset-0 z-40 transition-colors duration-200 pointer-coarse:data-open:bg-ink/10 motion-reduce:transition-none"
        aria-label={t("chat-message-actions")}
        finalFocus={() => (answering.current ? false : (shown?.element ?? true))}
        className={cn(CARD, "w-max max-w-[calc(100vw-1.5rem)]")}
      >
        {shown ? (
          <>
            <ReactionBar message={shown.message} onDone={onClose} />
            <div className="mx-3 h-px bg-rule" aria-hidden="true" />
            <div className="flex flex-col p-1">
              <MenuAction
                icon={<Reply />}
                label={t("chat-reply")}
                onClick={() => {
                  answering.current = shown.message;
                  onClose();
                }}
              />
              {shown.message.text ? <CopyAction text={shown.message.text} onDone={onClose} /> : null}
            </div>
          </>
        ) : null}
      </PopoverContent>
    </Popover>
  );
}

function MenuAction({ icon, label, onClick }: { icon: ReactNode; label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex h-10 items-center gap-3 rounded-xl px-3 text-body text-ink hover:bg-ink/5 focus-visible:outline-2 focus-visible:outline-ember [&_svg]:size-4.5 [&_svg]:text-ink-muted"
    >
      {icon}
      {label}
    </button>
  );
}

function CopyAction({ text, onDone }: { text: string; onDone: () => void }) {
  const t = useT();
  const { copy } = useCopy(text);
  return (
    <MenuAction
      icon={<Copy />}
      label={t("chat-copy")}
      onClick={() => {
        void copy();
        onDone();
      }}
    />
  );
}

/**
 * Beside a bubble, where a pointer hovers (as Dots does): react, answer, and copy the agent's words. On the middle of
 * the bubble, shown on hover or when the message has the focus.
 */
export function HoverActions({
  message,
  side,
  onReply,
}: {
  message: ChatMessage;
  side: Side;
  onReply: (message: ChatMessage) => void;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  return (
    <div
      className={cn(
        "flex shrink-0 items-center gap-0.5 self-center opacity-0 transition-opacity duration-150 group-hover/message:opacity-100 group-focus-within/message:opacity-100 pointer-coarse:hidden",
        open && "opacity-100",
        side === "me" && "flex-row-reverse",
      )}
    >
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger tabIndex={-1} aria-label={t("chat-react")} title={t("chat-react")} className={ICON_BUTTON}>
          <SmilePlus aria-hidden="true" />
        </PopoverTrigger>
        <PopoverContent side="top" sideOffset={6} collisionPadding={12} aria-label={t("chat-react")} className={CARD}>
          <ReactionBar message={message} onDone={() => setOpen(false)} />
        </PopoverContent>
      </Popover>
      <button
        type="button"
        tabIndex={-1}
        onClick={() => onReply(message)}
        aria-label={t("chat-reply")}
        title={t("chat-reply")}
        className={ICON_BUTTON}
      >
        <Reply aria-hidden="true" />
      </button>
      {message.role === "assistant" && message.text ? <CopyButton text={message.text} /> : null}
    </div>
  );
}

const ICON_BUTTON =
  "grid size-8 place-items-center rounded-full text-ink-faint transition-colors hover:bg-ink/5 hover:text-ink focus-visible:outline-2 focus-visible:outline-ember [&_svg]:size-4";

function CopyButton({ text }: { text: string }) {
  const t = useT();
  const { copied, copy } = useCopy(text);
  const label = t(copied ? "chat-copied" : "chat-copy");
  return (
    <button
      type="button"
      tabIndex={-1}
      onClick={() => void copy()}
      aria-label={label}
      title={label}
      className={ICON_BUTTON}
    >
      {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
    </button>
  );
}

/**
 * Under a bubble, on its side, as on a messaging app: the reactions it has. The person's own takes itself away when
 * tapped; the agent's is only shown.
 */
export function Reactions({ message, side, assistant }: { message: ChatMessage; side: Side; assistant: string }) {
  const t = useT();
  const react = useReact();
  if (!message.reactions.length) return null;
  return (
    <ul
      aria-label={t("chat-reactions")}
      className={cn(
        "relative z-[1] -mt-1.5 flex gap-0.5 rounded-full bg-paper-raised p-0.5 shadow-[0_0_0_1px_var(--rule),var(--lift)]",
        side === "me" ? "mr-2 self-end" : "ml-2 self-start",
      )}
    >
      {message.reactions.map((reaction) => (
        <li key={reaction.by} className={cn("animate-in zoom-in-50 duration-200 motion-reduce:animate-none")}>
          {reaction.by === "person" ? (
            <button
              type="button"
              onClick={() => react(message, reaction.emoji)}
              aria-label={t("chat-reaction-yours", { emoji: reaction.emoji })}
              className="grid h-6 min-w-6 place-items-center rounded-full bg-ember/15 px-1 text-sm leading-none focus-visible:outline-2 focus-visible:outline-ember"
            >
              {reaction.emoji}
            </button>
          ) : (
            <span
              role="img"
              aria-label={t("chat-reaction-of", { emoji: reaction.emoji, assistant })}
              className="grid h-6 min-w-6 place-items-center px-1 text-sm leading-none"
            >
              {reaction.emoji}
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** A message's words on a line or two, as a quote shows them: without Markdown's marks, its lines run together. */
export const plain = (text: string): string =>
  text
    .replace(/[*_`#>|]+/g, "")
    .replace(/-{3,}/g, "")
    .replace(/\s+/g, " ")
    .trim();

/** Above a person's message, the one it answers, faint: a tap goes to it in the thread. */
export function QuoteView({
  quote,
  side,
  assistant,
  onGo,
}: {
  quote: ChatQuote;
  side: Side;
  assistant: string;
  onGo: (id: string) => void;
}) {
  const t = useT();
  const whose = quote.role === "assistant" ? assistant : t("chat-quote-you");
  return (
    <button
      type="button"
      onClick={() => onGo(quote.id)}
      aria-label={t("chat-quote-go", { whose, text: quote.text })}
      className={cn(
        "mb-0.5 flex max-w-[min(20rem,100%)] items-start gap-1.5 rounded-2xl border border-rule px-3 py-1.5 text-left text-meta text-ink-muted transition-colors hover:border-rule-strong hover:text-ink focus-visible:outline-2 focus-visible:outline-ember",
        side === "me" ? "self-end" : "self-start",
      )}
    >
      <Reply className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
      <span className="line-clamp-2 min-w-0">{plain(quote.text)}</span>
    </button>
  );
}
