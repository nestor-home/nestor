/**
 * Where a message is written, as in Messages: the clip beside a round field that grows with the text, the buttons at
 * the field's foot, on the middle of a single line. Files come by the clip, a drop or a paste, a voice message is
 * recorded in place; the microphone becomes the send button as soon as there is something to send, Stop while the
 * answer is written and nothing is. Enter sends, Shift+Enter goes to the line; a message sent while Nestor writes
 * interrupts and steers him. Answering a chosen message, the composer shows it above the text, with a way to stop
 * answering it (or Escape). The draft is kept in the browser until it is sent.
 */

import { useQuery } from "@tanstack/react-query";
import { ArrowUp, AtSign, FileText, Mic, Paperclip, Reply, Square, Trash2, X } from "lucide-react";
import { type ReactElement, type Ref, useEffect, useImperativeHandle, useRef, useState } from "react";
import { toast } from "sonner";
import { type ChatDraft, type ChatQuote, mentionsQuery } from "@/api";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useT } from "@/i18n";
import { fileSize } from "@/lib/time";
import { plain } from "./actions";
import { ChatEditor, type EditorHandle } from "./editor";
import { FILE_LIMIT, FILES_PER_MESSAGE, kindOf, type PendingFile, pending } from "./files";
import { useRecorder } from "./recorder";

const DRAFT = "nestor.chat.draft";

function readDraft(): string {
  try {
    return localStorage.getItem(DRAFT) ?? "";
  } catch {
    return "";
  }
}

function keepDraft(text: string): void {
  try {
    if (text) localStorage.setItem(DRAFT, text);
    else localStorage.removeItem(DRAFT);
  } catch {
    // a private window: the draft lives as long as the page
  }
}

export interface ComposerHandle {
  add: (files: Iterable<File>) => void;
  write: (text: string) => void;
  focus: () => void;
}

export function Composer({
  assistant,
  replying,
  onCancelReply,
  answering,
  onSend,
  onStop,
  onComposing,
  ref,
}: {
  assistant: string;
  /** the message the next one answers, if the person chose one */
  replying: ChatQuote | null;
  onCancelReply: () => void;
  answering: boolean;
  onSend: (message: ChatDraft) => Promise<boolean>; // false: refused, keep what was written
  onStop: () => void;
  /** whether the person is writing: the composer has the focus and holds words */
  onComposing?: (composing: boolean) => void;
  ref?: Ref<ComposerHandle>;
}) {
  const t = useT();
  const [text, setText] = useState(readDraft);
  const [focused, setFocused] = useState(false);
  const [files, setFiles] = useState<PendingFile[]>([]);
  const [sending, setSending] = useState(false);
  const input = useRef<EditorHandle>(null);
  const { data: mentions = [] } = useQuery(mentionsQuery);
  const picker = useRef<HTMLInputElement>(null);
  const recorder = useRecorder();
  const recording = recorder.status.state === "recording" ? recorder.status : null;

  useEffect(() => keepDraft(text), [text]);
  const composing = focused && Boolean(text.trim());
  useEffect(() => onComposing?.(composing), [composing, onComposing]);
  useEffect(() => {
    if (recorder.status.state === "refused") toast.error(t("chat-mic-refused"));
  }, [recorder.status.state, t]);

  const add = async (picked: Iterable<File>) => {
    const chosen = [...picked];
    const tooLarge = chosen.filter((file) => file.size > FILE_LIMIT);
    if (tooLarge.length)
      toast.error(t("chat-file-too-large", { name: tooLarge[0]?.name ?? "", limit: fileSize(FILE_LIMIT) }));
    const kept = chosen.filter((file) => file.size > 0 && file.size <= FILE_LIMIT);
    const read = await Promise.all(kept.map((file) => pending(file, kindOf(file.type), file.name)));
    setFiles((current) => {
      const all = [...current, ...read];
      if (all.length > FILES_PER_MESSAGE) toast.error(t("chat-too-many-files", { count: FILES_PER_MESSAGE }));
      return all.slice(0, FILES_PER_MESSAGE);
    });
    input.current?.focus();
  };

  useImperativeHandle(ref, () => ({
    add: (picked) => void add(picked),
    write: (words) => input.current?.write(words),
    focus: () => input.current?.focus(),
  }));

  const submit = async (voice?: PendingFile) => {
    const words = input.current?.text().trim() ?? "";
    const all = voice ? [...files, voice] : files;
    if (sending || !(words || all.length)) return;
    setSending(true);
    const sent = await onSend({ text: words, files: all.map((f) => f.file) });
    setSending(false);
    if (sent) {
      input.current?.clear();
      setText("");
      setFiles([]);
    }
    input.current?.focus();
  };

  const finishRecording = async () => {
    const blob = await recorder.finish();
    if (blob) await submit(await pending(blob, "voice", null));
  };

  const empty = !(text.trim() || files.length);

  return (
    <div className="flex items-end gap-2">
      <input
        ref={picker}
        type="file"
        multiple
        className="hidden"
        aria-label={t("chat-attach")}
        onChange={(event) => {
          if (event.target.files) void add(event.target.files);
          event.target.value = "";
        }}
      />
      {recording ? null : (
        <Hint label={t("chat-attach")}>
          <Button
            variant="secondary"
            size="icon"
            onClick={() => picker.current?.click()}
            aria-label={t("chat-attach")}
            className="size-10 rounded-full pointer-coarse:mb-1"
          >
            <Paperclip />
          </Button>
        </Hint>
      )}
      {/* Escape stops answering a message, once the editor's own lists had it */}
      {/* biome-ignore lint/a11y/noStaticElementInteractions: it only hears what its field does not take */}
      <div
        className="surface relative min-w-0 flex-1 rounded-[1.25rem] transition-shadow duration-200 focus-within:shadow-(--lift-hover)"
        onKeyDown={(event) => {
          if (event.key === "Escape" && replying && !event.defaultPrevented) {
            event.preventDefault();
            onCancelReply();
          }
        }}
      >
        {replying ? (
          <div className="flex items-center gap-2 py-1.5 pr-1.5 pl-3.5">
            <Reply className="size-4 shrink-0 text-ink-muted" aria-hidden="true" />
            <p className="min-w-0 flex-1 text-meta leading-snug">
              <span className="block font-medium text-ink">
                {t(replying.role === "assistant" ? "chat-replying-to" : "chat-replying-to-yourself", { assistant })}
              </span>
              <span className="block truncate text-ink-muted">{plain(replying.text)}</span>
            </p>
            <button
              type="button"
              onClick={() => {
                onCancelReply();
                input.current?.focus();
              }}
              aria-label={t("chat-reply-cancel")}
              className="grid size-8 shrink-0 place-items-center rounded-full text-ink-muted hover:bg-ink/5 hover:text-ink focus-visible:outline-2 focus-visible:outline-ember"
            >
              <X className="size-4" aria-hidden="true" />
            </button>
          </div>
        ) : null}
        {files.length ? (
          <ul className="flex flex-wrap gap-2 px-2 pt-2" aria-label={t("chat-attached")}>
            {files.map((file) => (
              <li key={file.id} className="group/file relative">
                {file.preview ? (
                  <img src={file.preview} alt={file.file.name ?? ""} className="size-16 rounded-xl object-cover" />
                ) : (
                  <span className="flex h-16 max-w-52 items-center gap-2 rounded-xl bg-paper-sunken px-3">
                    <FileText className="size-5 shrink-0 text-ink-muted" aria-hidden="true" />
                    <span className="min-w-0 text-meta">
                      <span className="block truncate font-medium text-ink">{file.file.name}</span>
                      <span className="block text-ink-muted tabular">{fileSize(file.size)}</span>
                    </span>
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => setFiles((current) => current.filter((f) => f.id !== file.id))}
                  aria-label={t("chat-remove-file", { name: file.file.name ?? "" })}
                  className="absolute -top-2 -right-2 grid size-6 place-items-center rounded-full bg-ink text-paper focus-visible:outline-2 focus-visible:outline-ember"
                >
                  <X className="size-3" aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
        ) : null}

        {recording ? (
          <Recording
            seconds={recording.seconds}
            level={recording.level}
            onCancel={recorder.cancel}
            onSend={() => void finishRecording()}
          />
        ) : (
          // the buttons stay at the foot: one line of text is exactly their height, so they sit on its middle
          <div className="flex items-end gap-0.5 p-1">
            <div className="min-w-0 flex-1 pl-2">
              <ChatEditor
                ref={input}
                initial={text}
                placeholder={t("chat-placeholder", { assistant })}
                onChange={setText}
                onSubmit={() => void submit()}
                onFiles={(picked) => void add(picked)}
                onFocusChange={setFocused}
              />
            </div>
            {mentions.length ? (
              <Hint label={t("chat-mention")}>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={t("chat-mention")}
                  onClick={() => input.current?.mention()}
                  className="rounded-full max-sm:hidden"
                >
                  <AtSign />
                </Button>
              </Hint>
            ) : null}
            {!empty ? (
              <Hint label={t("chat-send")}>
                <Button
                  variant="accent"
                  size="icon"
                  onClick={() => void submit()}
                  disabled={sending}
                  aria-label={t("chat-send")}
                  className="rounded-full"
                >
                  <ArrowUp className="size-4.5" />
                </Button>
              </Hint>
            ) : answering ? (
              <Hint label={t("chat-stop")}>
                <Button size="icon" onClick={onStop} aria-label={t("chat-stop")} className="rounded-full">
                  <Square className="size-3 fill-current" />
                </Button>
              </Hint>
            ) : (
              <Hint label={t("chat-record")}>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => void recorder.start()}
                  aria-label={t("chat-record")}
                  className="rounded-full"
                >
                  <Mic />
                </Button>
              </Hint>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function Recording({
  seconds,
  level,
  onCancel,
  onSend,
}: {
  seconds: number;
  level: number;
  onCancel: () => void;
  onSend: () => void;
}) {
  const t = useT();
  const time = `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
  return (
    <div className="flex items-center gap-3 p-1" role="status" aria-label={t("chat-recording")}>
      <Hint label={t("chat-record-cancel")}>
        <Button
          variant="ghost"
          size="icon"
          onClick={onCancel}
          aria-label={t("chat-record-cancel")}
          className="rounded-full"
        >
          <Trash2 />
        </Button>
      </Hint>
      <span className="live-dot size-2 rounded-full bg-ember" aria-hidden="true" />
      <span className="text-body text-ink tabular">{time}</span>
      <Level level={level} />
      <Hint label={t("chat-record-send")}>
        <Button
          variant="accent"
          size="icon"
          onClick={onSend}
          aria-label={t("chat-record-send")}
          className="rounded-full"
        >
          <ArrowUp />
        </Button>
      </Hint>
    </div>
  );
}

/** How loud it is now, as a row of bars that rise with the voice. */
function Level({ level }: { level: number }) {
  const bars = [0.35, 0.6, 0.85, 1, 0.85, 0.6, 0.35, 0.5, 0.75, 0.5];
  return (
    <span className="flex h-6 flex-1 items-center justify-center gap-1" aria-hidden="true">
      {bars.map((weight, i) => (
        <span
          // biome-ignore lint/suspicious/noArrayIndexKey: a fixed row of bars
          key={i}
          className="w-1 rounded-full bg-ember transition-[height] duration-100"
          style={{ height: `${Math.max(12, Math.min(100, level * weight * 140))}%` }}
        />
      ))}
    </span>
  );
}

function Hint({ label, children }: { label: string; children: ReactElement }) {
  return (
    <Tooltip>
      <TooltipTrigger render={children} />
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}
