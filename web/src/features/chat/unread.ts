/**
 * What the agent wrote in the thread that the person has not seen: counted on the rail and in the tab's title, kept
 * current by the live stream's `read` events (the agent wrote, or the thread was read on one of their devices).
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { chatUnreadQuery } from "@/api";

export function useChatUnread(): number {
  return useQuery(chatUnreadQuery).data?.unread ?? 0;
}

const TITLE = typeof document === "undefined" ? "" : document.title;

/** Once, in the frame: say the count in the tab's title. */
export function useWatchChatUnread(): void {
  const unread = useChatUnread();
  useEffect(() => {
    document.title = unread ? `(${unread}) ${TITLE}` : TITLE;
    return () => {
      document.title = TITLE;
    };
  }, [unread]);
}
