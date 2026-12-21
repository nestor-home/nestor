/**
 * Reactions, as on a messaging app: one each per message (the person's, the agent's), a new one in place of the old.
 * The person's shows at once and goes to the server; every page hears it back on the live stream (`reaction`), the
 * same way it hears the agent's.
 */
import { type InfiniteData, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { toast } from "sonner";
import { api, type ChatMessage, type ChatThread, keys, messageOf } from "@/api";

/** The quick ones, as iMessage offers them; any other comes from the picker. */
export const QUICK = ["❤️", "👍", "👎", "😂", "‼️", "❓"] as const;

type By = ChatMessage["reactions"][number]["by"];

/** The thread's pages with `by`'s reaction to the message `id` now `emoji` (none when `null`): the newest comes last. */
export function withReaction(
  data: InfiniteData<ChatThread> | undefined,
  id: string,
  by: By,
  emoji: string | null,
): InfiniteData<ChatThread> | undefined {
  if (!data) return data;
  const react = (m: ChatMessage): ChatMessage => {
    const others = m.reactions.filter((r) => r.by !== by);
    return { ...m, reactions: emoji === null ? others : [...others, { by, emoji }] };
  };
  return {
    ...data,
    pages: data.pages.map((page) =>
      page.messages.some((m) => m.id === id)
        ? { ...page, messages: page.messages.map((m) => (m.id === id ? react(m) : m)) }
        : page,
    ),
  };
}

/** The person's own reaction to `message`, if any. */
export const mine = (message: ChatMessage): string | null =>
  message.reactions.find((r) => r.by === "person")?.emoji ?? null;

/**
 * React to a message: `emoji`, or none (`null`); the one they already gave takes it away, as a tap on the same
 * reaction does on a messaging app. Shown at once, put back if the server refuses.
 */
export function useReact(): (message: ChatMessage, emoji: string | null) => void {
  const queryClient = useQueryClient();
  return useCallback(
    (message, emoji) => {
      const before = mine(message);
      const next = emoji === before ? null : emoji;
      queryClient.setQueryData<InfiniteData<ChatThread>>(keys.chat, (data) =>
        withReaction(data, message.id, "person", next),
      );
      api.reactInChat(message.position, next).catch((error) => {
        queryClient.setQueryData<InfiniteData<ChatThread>>(keys.chat, (data) =>
          withReaction(data, message.id, "person", before),
        );
        toast.error(messageOf(error));
      });
    },
    [queryClient],
  );
}
