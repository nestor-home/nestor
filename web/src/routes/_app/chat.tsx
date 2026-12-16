import { createFileRoute } from "@tanstack/react-router";
import { Guard } from "@/components/guard";
import { ChatThread } from "@/features/chat/thread";

export const Route = createFileRoute("/_app/chat")({ component: Chat });

function Chat() {
  return (
    <Guard scope="chat:write">
      <ChatThread />
    </Guard>
  );
}
