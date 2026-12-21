/**
 * The pieces of the thread, as a messaging app draws them: bubbles (the person's on the right in ember, the agent's on
 * the left on paper, shaped by their neighbours), the agent's words as Markdown rendered while they stream, its dots
 * while it works (with what it is at), the time between two moments, and the files of a message.
 */
import { AlertCircle, Check, Copy, FileText } from "lucide-react";
import { memo, type ReactNode, useMemo } from "react";
import { Streamdown, type StreamdownTranslations } from "streamdown";
import type { ChatFile } from "@/api";
import { useCopy } from "@/components/copy-field";
import { IconTile } from "@/components/marks";
import { attachmentUrl } from "@/features/journal/attachments";
import { useT } from "@/i18n";
import { stamp } from "@/lib/dates";
import { fileSize } from "@/lib/time";
import { cn } from "@/lib/utils";
import type { Doing } from "./live";

/** How what has just been written comes in: rising a little, fading in; still under reduced motion. */
export const ARRIVES = "animate-in fade-in-0 slide-in-from-bottom-2 duration-300 ease-out motion-reduce:animate-none";

export type Side = "me" | "agent";

/**
 * A bubble: round, but flat on its own side where it touches a bubble of the same side above (`joinsAbove`) or below
 * (`joinsBelow`), so that several short messages read as one turn.
 */
export function Bubble({
  side,
  joinsAbove,
  joinsBelow,
  tone = "plain",
  className,
  children,
}: {
  side: Side;
  joinsAbove: boolean;
  joinsBelow: boolean;
  tone?: "plain" | "failed";
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "min-w-0 max-w-full rounded-[1.25rem] px-3.5 py-2 text-body leading-normal",
        side === "me"
          ? "bg-ember text-on-ember"
          : tone === "failed"
            ? "bg-brick-soft text-brick"
            : "bg-paper-raised text-ink shadow-[0_0_0_1px_var(--rule)]",
        side === "me" && joinsAbove && "rounded-tr-md",
        side === "me" && joinsBelow && "rounded-br-md",
        side === "agent" && joinsAbove && "rounded-tl-md",
        side === "agent" && joinsBelow && "rounded-bl-md",
        className,
      )}
    >
      {children}
    </div>
  );
}

/** The agent's words: Markdown, rendered as it streams (an unclosed list or code block shows as it will be). */
export const Answer = memo(function Answer({ text, streaming }: { text: string; streaming?: boolean }) {
  const translations = useTranslations();
  return (
    <Streamdown
      className="chat-markdown min-w-0"
      isAnimating={streaming}
      animated={streaming ? { animation: "fadeIn", duration: 220 } : false}
      caret={streaming ? "block" : undefined}
      controls={{ code: true, table: true, mermaid: false }}
      translations={translations}
    >
      {text}
    </Streamdown>
  );
});

function useTranslations(): Partial<StreamdownTranslations> {
  const t = useT();
  return useMemo(
    () => ({
      close: t("chat-md-close"),
      copied: t("action-copied"),
      copyCode: t("chat-md-copy-code"),
      copyLink: t("chat-md-copy-link"),
      copyTable: t("chat-md-copy-table"),
      copyTableAsCsv: t("chat-md-copy-as", { format: "CSV" }),
      copyTableAsMarkdown: t("chat-md-copy-as", { format: "Markdown" }),
      copyTableAsTsv: t("chat-md-copy-as", { format: "TSV" }),
      downloadFile: t("chat-md-download"),
      downloadImage: t("chat-md-download"),
      downloadTable: t("chat-md-download"),
      downloadTableAsCsv: t("chat-md-download-as", { format: "CSV" }),
      downloadTableAsMarkdown: t("chat-md-download-as", { format: "Markdown" }),
      externalLinkWarning: t("chat-md-external-link"),
      imageNotAvailable: t("chat-md-image-missing"),
      openExternalLink: t("chat-md-open-link"),
      openLink: t("chat-md-open-link"),
    }),
    [t],
  );
}

/**
 * Copy an answer: beside its bubble, shown on hover or focus where there is a pointer. As tall as a bubble of one line
 * (its line and its padding), so the icon sits on the middle of the bubble's last line.
 */
export function CopyAnswer({ text }: { text: string }) {
  const t = useT();
  const { copied, copy } = useCopy(text);
  const label = t(copied ? "action-copied" : "action-copy");
  return (
    <button
      type="button"
      onClick={() => void copy()}
      aria-label={label}
      title={label}
      className="grid h-[calc(1lh+1rem)] w-8 shrink-0 place-items-center self-end rounded-full text-body leading-normal text-ink-faint opacity-0 transition-opacity group-hover/bubble:opacity-100 hover:text-ink focus-visible:opacity-100 focus-visible:outline-2 focus-visible:outline-ember max-md:hidden"
    >
      {copied ? <Check className="size-4" aria-hidden="true" /> : <Copy className="size-4" aria-hidden="true" />}
    </button>
  );
}

/** A thing said under a bubble, on its side: "Stopped". */
export function Aside({ side, children }: { side: Side; children: ReactNode }) {
  return (
    <p
      className={cn(
        "flex items-center gap-1.5 px-2 pt-1 text-micro text-ink-muted",
        side === "me" ? "justify-end" : "justify-start",
      )}
    >
      {children}
    </p>
  );
}

/** The time a thread picks up again, between two moments. */
export function Stamp({ at }: { at: string }) {
  return (
    <p className="pt-4 pb-1 text-center text-micro font-medium text-ink-faint first-letter:uppercase">
      <time dateTime={at}>{stamp(at)}</time>
    </p>
  );
}

/** Above the first message not read yet, once, as the thread opens. */
export function UnreadDivider() {
  const t = useT();
  return (
    <p className="flex items-center gap-3 pt-4 pb-1 text-micro font-medium text-ember">
      <span className="h-px flex-1 bg-ember/40" aria-hidden="true" />
      {t("chat-unread")}
      <span className="h-px flex-1 bg-ember/40" aria-hidden="true" />
    </p>
  );
}

/** A sign for each kind of tool, by its name: the first that matches; anything else is work in general. */
const SIGNS: [RegExp, string][] = [
  [/search/, "🔎"],
  [/read_page|page|fetch|browse|url/, "🌐"],
  [/weather|forecast/, "🌤️"],
  [/place|route|map|travel|direction/, "🗺️"],
  [/^intent__|hass|home|light|climate|device|scene|script/, "🏠"],
  [/calendar|event|agenda/, "📅"],
  [/mail|inbox|gmail|outlook/, "✉️"],
  [/todo|list|note/, "📝"],
  [/alert|remind|schedule/, "⏰"],
  [/remember|recall|memory/, "🧠"],
  [/task|delegate|executor/, "🧑‍💻"],
  [/image|draw|paint/, "🎨"],
  [/look|camera|photo/, "📷"],
  [/message|send|tell/, "💬"],
  [/contact|people|person/, "👤"],
];

export function signOf(tool: string): string {
  const name = tool.toLowerCase();
  return SIGNS.find(([pattern]) => pattern.test(name))?.[1] ?? "⚙️";
}

/** The agent writing: three dots in its bubble, still under reduced motion, and what it is at, when it uses a tool. */
export function Typing({ label, doing }: { label: string; doing: Doing | null }) {
  return (
    <Bubble side="agent" joinsAbove={false} joinsBelow={false} className="w-fit max-w-full px-4 py-2">
      <span className="flex min-h-6 min-w-0 items-center gap-2" role="status" aria-label={label}>
        <span className="flex shrink-0 items-center gap-1" aria-hidden="true">
          {[0, 1, 2].map((dot) => (
            <span
              key={dot}
              className="chat-typing size-2 rounded-full bg-ink-faint"
              style={{ animationDelay: `${dot * 160}ms` }}
            />
          ))}
        </span>
        {doing ? (
          <span
            key={`${doing.tool} ${doing.site}`}
            className={cn("flex min-w-0 items-center gap-1.5 text-meta text-ink-muted", ARRIVES)}
            aria-hidden="true"
          >
            <span className="text-body leading-none">{signOf(doing.tool)}</span>
            {doing.site ? <span className="min-w-0 truncate">{doing.site}</span> : null}
          </span>
        ) : null}
      </span>
    </Bubble>
  );
}

export function FailedText({ text }: { text: string }) {
  return (
    <span className="flex items-start gap-2">
      <AlertCircle className="mt-1 size-4 shrink-0" aria-hidden="true" />
      <span className="min-w-0">{text}</span>
    </span>
  );
}

/** The files of a message, on its side: pictures shown, recordings playable with what was said, files to download. */
export function Files({ files, side }: { files: ChatFile[]; side: Side }) {
  const t = useT();
  if (!files.length) return null;
  return (
    <ul className={cn("flex max-w-full flex-wrap gap-2", side === "me" && "justify-end")}>
      {files.map((file) => {
        const url = attachmentUrl(file.position, file.index);
        const name = file.name ?? t(`chat-file-${file.kind}`);
        return (
          <li key={`${file.position}-${file.index}`} className="min-w-0 max-w-full">
            {file.kind === "image" ? (
              <a href={url} target="_blank" rel="noreferrer" className="block">
                <img
                  src={url}
                  alt={name}
                  loading="lazy"
                  className="max-h-72 max-w-full rounded-[1.375rem] object-contain shadow-[0_0_0_1px_var(--rule)]"
                />
              </a>
            ) : file.kind === "voice" || file.kind === "audio" ? (
              <Recording url={url} name={file.kind === "voice" ? null : name} transcript={file.transcript} />
            ) : (
              <a
                href={url}
                download={file.name ?? true}
                className="flex max-w-xs items-center gap-3 rounded-[1.375rem] bg-paper-raised p-2.5 pr-4 text-ink shadow-[0_0_0_1px_var(--rule)] transition-shadow hover:shadow-[0_0_0_1px_var(--rule-strong)]"
              >
                <IconTile icon={FileText} size="sm" />
                <span className="min-w-0">
                  <span className="block truncate text-body font-medium">{name}</span>
                  <span className="block text-meta text-ink-muted tabular">{fileSize(file.size)}</span>
                </span>
              </a>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function Recording({ url, name, transcript }: { url: string; name: string | null; transcript: string | null }) {
  const t = useT();
  return (
    <div className="grid w-80 max-w-full gap-1.5 rounded-[1.375rem] bg-paper-raised p-2.5 shadow-[0_0_0_1px_var(--rule)]">
      {name ? <p className="truncate px-1 text-meta font-medium text-ink">{name}</p> : null}
      <audio controls preload="metadata" src={url} className="h-9 w-full">
        <track kind="captions" />
      </audio>
      {transcript ? (
        <details className="px-1 text-body text-ink-muted">
          <summary className="cursor-pointer select-none">{t("chat-transcript")}</summary>
          <p className="mt-1 min-w-0">{transcript}</p>
        </details>
      ) : null}
    </div>
  );
}
