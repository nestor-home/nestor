/**
 * What the agent wrote in the thread that the person has not seen: counted on the rail and in the tab's title, read
 * again when the journal says something happened in the thread.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { chatSessionQuery, chatUnreadQuery, keys } from "@/api";
import { useLiveItems } from "@/features/shell/live";
import { useCan } from "@/lib/session";

export function useChatUnread(): number {
  const allowed = useCan("chat:write");
  return useQuery({ ...chatUnreadQuery, enabled: allowed }).data?.unread ?? 0;
}

const TITLE = typeof document === "undefined" ? "" : document.title;

/** Once, in the frame: keep the count fresh from the live journal and say it in the tab's title. */
export function useWatchChatUnread(): void {
  const allowed = useCan("chat:write");
  const queryClient = useQueryClient();
  const session = useQuery({ ...chatSessionQuery, enabled: allowed }).data;
  const unread = useChatUnread();
  useLiveItems((item) => {
    if (session && item.links.session === session) void queryClient.invalidateQueries({ queryKey: keys.chatUnread });
  });
  useEffect(() => {
    document.title = unread ? `(${unread}) ${TITLE}` : TITLE;
    return () => {
      document.title = TITLE;
    };
  }, [unread]);
}
