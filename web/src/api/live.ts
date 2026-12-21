import { url } from "./client";
import type { LiveEvent } from "./types";

export type LiveStatus = "connecting" | "open" | "closed";

export interface LiveStream {
  /** Calls `onEvent` for every event of the page's live stream until the returned function is called. */
  subscribe(onEvent: (event: LiveEvent) => void, onStatus: (status: LiveStatus) => void): () => void;
}

/**
 * `GET /live` as Server-Sent Events: one stream for the page, each `data` a `LiveEvent`. The browser reconnects by
 * itself and resumes after the last journal entry it had (`Last-Event-ID`); `connecting` is reported while it retries.
 */
export const eventSourceStream: LiveStream = {
  subscribe(onEvent, onStatus) {
    onStatus("connecting");
    const source = new EventSource(url("/live"), { withCredentials: true });
    source.onopen = () => onStatus("open");
    source.onerror = () => onStatus(source.readyState === EventSource.CLOSED ? "closed" : "connecting");
    source.onmessage = (message: MessageEvent<string>) => {
      let event: LiveEvent;
      try {
        event = JSON.parse(message.data) as LiveEvent;
      } catch {
        return; // a malformed line is dropped: what the API lists remains the reference
      }
      onEvent(event);
    };
    return () => {
      source.close();
      onStatus("closed");
    };
  },
};
