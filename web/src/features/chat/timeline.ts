/**
 * How the thread is laid out, from what it holds: the time when it picks up after a while, the line above what was
 * not read when it opened, and for each message its side and whether it touches a bubble of the same side above
 * and below (the bubbles of one turn read as one). What is still being written comes last, as it will be logged.
 */
import type { ChatMessage, ChatMessageIn } from "@/api";
import { daysBefore } from "@/lib/dates";
import type { Doing } from "./live";
import type { Side } from "./message";

/** A pause longer than this, or another day, and the thread shows the time again. */
const PAUSE_MS = 60 * 60 * 1000;

export type Entry =
  | { kind: "message"; key: string; at: string; message: ChatMessage }
  | { kind: "sent"; key: string; at: string; sent: ChatMessageIn } // sent, not logged yet
  | { kind: "writing"; key: string; at: string; text: string; streaming: boolean } // an answer being written
  | { kind: "typing"; key: string; at: string; doing: Doing | null } // the agent at work, nothing written yet
  | { kind: "failed"; key: string; at: string; text: string }; // the answer broke off

export type Row =
  | { kind: "stamp"; key: string; at: string }
  | { kind: "unread"; key: string }
  | {
      kind: "entry";
      key: string;
      entry: Entry;
      side: Side;
      /** the first of its side after the other's, a time or the unread line */
      opens: boolean;
      joinsAbove: boolean;
      joinsBelow: boolean;
    };

const sideOf = (entry: Entry): Side =>
  entry.kind === "sent" || (entry.kind === "message" && entry.message.role === "person") ? "me" : "agent";

/** Whether it is drawn as a bubble, which its neighbours' corners follow. */
function bubbled(entry: Entry): boolean {
  switch (entry.kind) {
    case "message":
      return entry.message.role === "failed" || Boolean(entry.message.text);
    case "sent":
      return Boolean(entry.sent.text);
    default:
      return true;
  }
}

function pause(before: string, after: string): boolean {
  return Date.parse(after) - Date.parse(before) > PAUSE_MS || daysBefore(before, new Date(after)) !== 0;
}

/** The rows of `entries`, oldest first; the unread line above the first of the agent's after position `seen`. */
export function layout(entries: Entry[], seen: number | null): Row[] {
  const rows: Row[] = [];
  const unreadAt = seen === null ? -1 : entries.findIndex((e) => unread(e, seen));
  let asideAbove = false; // the entry above says something under it, which keeps it apart
  entries.forEach((entry, i) => {
    const previous = entries[i - 1];
    const next = entries[i + 1];
    const stamped = !previous || pause(previous.at, entry.at);
    if (stamped) rows.push({ kind: "stamp", key: `stamp-${entry.key}`, at: entry.at });
    if (i === unreadAt) rows.push({ kind: "unread", key: "unread" });
    const apart = stamped || i === unreadAt || asideAbove;
    const side = sideOf(entry);
    const aside = entry.kind === "message" && entry.message.interrupted; // "Stopped" under it
    const nextApart = !next || pause(entry.at, next.at) || i + 1 === unreadAt || aside;
    rows.push({
      kind: "entry",
      key: entry.key,
      entry,
      side,
      opens: apart || !previous || sideOf(previous) !== side,
      joinsAbove: !apart && previous !== undefined && sideOf(previous) === side && bubbled(previous) && bubbled(entry),
      joinsBelow: !nextApart && next !== undefined && sideOf(next) === side && bubbled(next) && bubbled(entry),
    });
    asideAbove = aside;
  });
  return rows;
}

/** Whether the agent wrote it after position `seen`: not read yet. */
const unread = (entry: Entry, seen: number): boolean =>
  entry.kind === "message" && entry.message.role !== "person" && entry.message.position > seen;
