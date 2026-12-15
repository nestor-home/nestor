/**
 * `@name` in a message: someone of the household, a room, a device, a task, an executor, a connected account. The server reads the
 * names in the text, whatever the channel, loosely (case and accents aside); here they are offered as people type and
 * shown as tags: a person's initial, a room's house, a vendor's mark, with its name.
 */
import { Box, House, Workflow } from "lucide-react";
import type { ReactNode } from "react";
import type { Mention } from "@/api";
import { useT } from "@/i18n";
import { BrandMark, brandColour, brandOf } from "@/lib/brands";
import { cn } from "@/lib/utils";

export const NAMED = /(?<![\w@])(@[\p{L}\p{N}_-]*[\p{L}\p{N}_])/gu;
const ORDER: Mention["kind"][] = ["person", "room", "device", "task", "executor", "connection"];

/** A name as the server compares it: no case, no accents, words joined by hyphens (`Salle à manger` → `salle-a-manger`). */
export function nameKey(name: string): string {
  const plain = name.toLowerCase().normalize("NFKD").replace(/\p{M}/gu, "").replace(/_/g, "-");
  return (plain.match(/[a-z0-9]+/g) ?? []).join("-");
}

/** What `@query` may name: its handle, or a word of one of its names, starts with it. */
export function matching(mentions: Mention[], query: string): Mention[] {
  const typed = nameKey(query);
  const names = (m: Mention) => [m.label, ...m.aliases].flatMap((name) => nameKey(name).split("-"));
  return mentions.filter((m) => nameKey(m.handle).startsWith(typed) || names(m).some((w) => w.startsWith(typed)));
}

/** The mention a written `@name` stands for, as the server reads it: a handle first, then any other name. */
export function find(mentions: Mention[], written: string): Mention | undefined {
  const key = nameKey(written);
  return (
    mentions.find((m) => nameKey(m.handle) === key) ??
    mentions.find((m) => [m.label, ...m.aliases].some((name) => nameKey(name) === key))
  );
}

/** The vendor behind an executor or an account, when there is one. */
function vendorOf(mention: Mention) {
  return mention.kind === "executor" || mention.kind === "connection" ? brandOf(mention.brand ?? mention.handle) : null;
}

/** What matches, by kind, above the composer. The editor keeps the focus and its arrows move the choice. */
export function MentionList({
  options,
  active,
  onChoose,
}: {
  options: Mention[];
  active: number;
  onChoose: (mention: Mention) => void;
}) {
  const t = useT();
  const current = options[active];
  const groups = ORDER.map((kind) => [kind, options.filter((m) => m.kind === kind)] as const).filter(
    ([, items]) => items.length,
  );
  return (
    <div className="absolute right-0 bottom-full left-0 z-30 mb-2 animate-in overflow-hidden rounded-xl border border-rule-strong bg-paper-raised shadow-lg duration-150 fade-in-0 slide-in-from-bottom-1 motion-reduce:animate-none">
      <p className="sr-only" aria-live="polite">
        {current ? t("chat-mention-current", { name: current.label, position: active + 1, count: options.length }) : ""}
      </p>
      <div className="max-h-72 overflow-y-auto p-1">
        {groups.map(([kind, items]) => (
          <section key={kind} className="pb-1">
            <p className="caption px-2.5 pt-2 pb-1">{t(`chat-mention-${kind}`)}</p>
            <ul>
              {items.map((mention) => {
                const i = options.indexOf(mention);
                return (
                  <li key={`${mention.kind}-${mention.handle}`}>
                    <button
                      type="button"
                      tabIndex={-1}
                      // the editor keeps the focus: choosing with the pointer must not take it
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => onChoose(mention)}
                      className={cn(
                        "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left transition-colors",
                        i === active ? "bg-paper-sunken" : "hover:bg-paper-sunken/60",
                      )}
                    >
                      <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-paper-sunken">
                        <MentionMark mention={mention} />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="flex items-baseline gap-2">
                          <span className="truncate text-body font-medium text-ink">{mention.label}</span>
                          <span className="shrink-0 font-mono text-meta text-ink-muted">@{mention.handle}</span>
                        </span>
                        {mention.detail ? (
                          <span className="line-clamp-1 block text-meta text-ink-muted">{mention.detail}</span>
                        ) : null}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </div>
    </div>
  );
}

/** The sign of a mention: a vendor's mark, a room's house, a device's box, a person's initial. */
function MentionMark({ mention }: { mention: Mention }) {
  const brand = vendorOf(mention);
  if (brand) return <BrandMark brand={brand} className="size-3.5" label={false} />;
  if (mention.kind === "room") return <House className="size-3.5 text-ink-muted" aria-hidden="true" />;
  if (mention.kind === "device") return <Box className="size-3.5 text-ink-muted" aria-hidden="true" />;
  if (mention.kind === "task") return <Workflow className="size-3.5 text-kind-task" aria-hidden="true" />;
  return (
    <span className="font-serif text-meta leading-none text-ink" aria-hidden="true">
      {mention.label.slice(0, 1).toUpperCase() || "@"}
    </span>
  );
}

/** A message's words, each name it holds that `mentions` knows shown as a tag; `onAccent` inside an ember bubble. */
export function MentionText({
  text,
  mentions,
  onAccent,
}: {
  text: string;
  mentions: Mention[];
  onAccent?: boolean;
}): ReactNode {
  if (!mentions.length || !text.includes("@")) return text;
  return text.split(NAMED).map((part, i) => {
    const mention = part.startsWith("@") ? find(mentions, part.slice(1)) : undefined;
    // biome-ignore lint/suspicious/noArrayIndexKey: the parts of one fixed text
    return mention ? <MentionTag key={i} mention={mention} onAccent={onAccent} /> : part;
  });
}

/** A mention as a tag: its sign and its name, tinted with its vendor's colour (the ember otherwise), on paper over
 * an ember bubble. */
export function MentionTag({ mention, onAccent }: { mention: Mention; onAccent?: boolean }) {
  const brand = vendorOf(mention);
  const colour = (brand && brandColour(brand)) ?? "var(--ember)";
  return (
    <span
      className="mx-0.5 inline-flex max-w-56 translate-y-[-1px] items-center gap-1 rounded-md border px-1.5 py-px align-middle text-[0.85em] font-medium text-ink"
      style={{
        backgroundColor: onAccent ? "var(--paper-raised)" : `color-mix(in oklab, ${colour} 14%, transparent)`,
        borderColor: onAccent ? "transparent" : `color-mix(in oklab, ${colour} 32%, transparent)`,
      }}
    >
      <MentionMark mention={mention} />
      <span className="truncate">{mention.label}</span>
    </span>
  );
}
