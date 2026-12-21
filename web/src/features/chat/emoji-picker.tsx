/**
 * Every emoji, to react with one the quick reactions do not offer: Frimousse (headless, light, virtualised), searched
 * in the page's language, its data served by the admin itself (`VITE_EMOJI_DATA`), kept by the browser once read.
 */
import {
  type EmojiPickerListCategoryHeaderProps,
  type EmojiPickerListEmojiProps,
  type EmojiPickerListRowProps,
  EmojiPicker as Picker,
} from "frimousse";
import { Search } from "lucide-react";
import { useLocale, useT } from "@/i18n";

export function EmojiPicker({ onPick }: { onPick: (emoji: string) => void }) {
  const t = useT();
  const { locale } = useLocale();
  return (
    <Picker.Root
      locale={locale}
      columns={8}
      emojibaseUrl={import.meta.env.VITE_EMOJI_DATA}
      onEmojiSelect={({ emoji }) => onPick(emoji)}
      className="isolate flex h-80 w-[min(18.75rem,calc(100vw-2rem))] flex-col"
    >
      <div className="flex items-center gap-2 px-2 pt-2 pb-1">
        <span className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-full bg-paper-sunken px-3 text-ink-muted focus-within:outline-2 focus-within:outline-ember">
          <Search className="size-4 shrink-0" aria-hidden="true" />
          <Picker.Search
            placeholder={t("chat-emoji-search")}
            aria-label={t("chat-emoji-search")}
            className="min-w-0 flex-1 bg-transparent text-body text-ink outline-none placeholder:text-ink-faint"
          />
        </span>
      </div>
      <Picker.Viewport className="relative flex-1 outline-hidden">
        <Picker.Loading className="absolute inset-0 grid place-items-center text-meta text-ink-muted">
          {t("chat-emoji-loading")}
        </Picker.Loading>
        <Picker.Empty className="absolute inset-0 grid place-items-center text-meta text-ink-muted">
          {t("chat-emoji-none")}
        </Picker.Empty>
        <Picker.List className="select-none pb-1.5" components={{ CategoryHeader, Row, Emoji }} />
      </Picker.Viewport>
    </Picker.Root>
  );
}

function CategoryHeader({ category, ...props }: EmojiPickerListCategoryHeaderProps) {
  return (
    <div className="bg-popover/95 px-3 pt-2.5 pb-1 text-micro font-medium text-ink-muted backdrop-blur-sm" {...props}>
      {category.label}
    </div>
  );
}

function Row({ children, ...props }: EmojiPickerListRowProps) {
  return (
    <div className="scroll-my-1.5 px-1.5" {...props}>
      {children}
    </div>
  );
}

function Emoji({ emoji, ...props }: EmojiPickerListEmojiProps) {
  return (
    <button type="button" className="grid size-9 place-items-center rounded-lg text-xl data-active:bg-ink/8" {...props}>
      {emoji.emoji}
    </button>
  );
}
