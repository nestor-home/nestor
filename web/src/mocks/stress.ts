/**
 * The stress fixture: the shapes real data takes (long URLs, unbroken ids, multi-line JSON, long
 * sentences, provider errors) at extreme lengths, spread over every screen. Synthetic, never
 * real data. On when `localStorage["nestor.mock.stress"]` is set (the overflow guard sets it).
 */
import type { JournalEvent } from "@/api";
import type { Db } from "./db";
import { components } from "./fixtures";
import { type Draft, toItem } from "./messages";

export const STRESS_KEY = "nestor.mock.stress";

export function stressed(): boolean {
  try {
    return typeof localStorage !== "undefined" && localStorage.getItem(STRESS_KEY) === "1";
  } catch {
    return false;
  }
}

/** A URL with no space anywhere, about 300 characters long. */
export const LONG_URL = `https://cloud.example.org/remote.php/dav/files/household/Documents/${"paperwork-taxes-2026-".repeat(8)}income-tax-return.pdf?token=${"a1b2c3d4e5f6".repeat(4)}`;
/** One 60-character word. */
export const LONG_WORD = "Antidisestablishmentarianismincomprehensibilitiesoverthink-60";
const JSON_ARGS = JSON.stringify(
  {
    query: `from:${"automatic-notifications-do-not-reply".repeat(2)}@taxes.gov.example subject:"notice"`,
    folder: "INBOX/Paperwork/Taxes/2026/Statement-of-declared-situation",
    limit: 50,
    include: ["attachments", "headers", "body"],
  },
  null,
  2,
);
const LONG_SENTENCE =
  "I could not reach the mail server because the provider answered with an unexpected error just as the access token was being renewed, so I chose to send nothing rather than risk an incomplete or duplicated message to the whole family, and I will try again later tonight.";
const PROVIDER_ERROR = `invalid_grant: Token has been expired or revoked. (request_id=${"9f8e7d6c5b4a".repeat(5)}) at ${LONG_URL}`;
const LONG_NAME = "Marie-Amélie Bérengère de La Tour d'Auvergne-Lauraguais";
const LONG_ROOM = "second-floor-guest-bedroom-on-the-garden-side-under-the-eaves";
const MARIE = { id: "marie-amelie", name: LONG_NAME };

/** Adds the stress shapes to a fresh mock state. */
export function stress(db: Db, now = Date.now()): void {
  const at = (minutes: number) => new Date(now - minutes * 60_000).toISOString();
  // a person of the file like the others: the configuration names her, the household lists her
  const account = `telegram:@${"marie_amelie_de_la_tour".repeat(2)}`;
  (db.config.document.household as Record<string, unknown>[]).push({
    id: MARIE.id,
    name: LONG_NAME,
    accounts: [account],
    reach: account,
  });
  db.people.push({
    id: MARIE.id,
    name: LONG_NAME,
    channel_accounts: [account],
    reach: account,
    presence: { home: true, room: LONG_ROOM, since: at(3) },
    location: "home",
    account: null,
  });
  const mathis = db.accounts[0];
  if (mathis) mathis.login = `mathis.martin.${"main-administrator".repeat(2)}@example.org`;

  let position = db.journal.reduce((last, e) => Math.max(last, e.item.position), 0);
  const events: JournalEvent[] = [];
  const ev = (d: Omit<Draft, "title"> & { text: string }, ago: number) => {
    const { text, ...draft } = d;
    const item = toItem({ ...draft, title: text }, { position: ++position, id: `stress-${position}`, at: at(ago) });
    events.push({ item, record: { type: d.type, payload: { text: d.detail, url: LONG_URL, args: JSON_ARGS } } });
  };
  const session = { session: "s-stress", turn: "t-stress" };
  ev(
    {
      type: "conversation.turn.user",
      text: "Marie-Amélie said",
      detail: `Look at this document ${LONG_URL} and tell me whether ${LONG_WORD} appears in it, it is urgent.`,
      people: [MARIE],
      channels: ["web"],
      room: LONG_ROOM,
      links: session,
    },
    1.6,
  );
  ev(
    {
      type: "agent.tool.called",
      text: `Tool ${LONG_WORD} called`,
      detail: JSON_ARGS,
      tool: LONG_WORD,
      brand: "mcp",
      links: { ...session, call: "c-stress" },
    },
    1.5,
  );
  ev(
    {
      type: "agent.tool.completed",
      text: `Tool ${LONG_WORD} failed`,
      detail: PROVIDER_ERROR,
      tool: LONG_WORD,
      brand: "mcp",
      tone: "warning",
      outcome: { ok: false, duration_s: 12.4 },
      links: { ...session, call: "c-stress" },
    },
    1.4,
  );
  ev(
    {
      type: "conversation.turn.assistant",
      text: "Richie answered",
      detail: `${LONG_SENTENCE}\n\nThe link you gave me: ${LONG_URL}`,
      channels: ["web"],
      links: session,
    },
    1.3,
  );
  ev(
    {
      type: "initiative.undeliverable",
      text: `Message not passed on: ${LONG_WORD}`,
      detail: PROVIDER_ERROR,
      people: [MARIE],
      channels: ["telegram"],
      tone: "warning",
      links: { delivery: "d-stress" },
    },
    1.2,
  );
  db.journal = [...events.reverse(), ...db.journal];

  db.tasks.unshift({
    id: `t-${"0123456789abcdef".repeat(2)}`,
    title: `${LONG_WORD} for ${LONG_NAME}`,
    executor: "hermes",
    steers: true,
    state: "waiting",
    owner: MARIE,
    origin: { session: "s-stress", channel: "web" },
    created_at: at(20),
    last_activity: at(2),
    turns: 1,
    last_status: "asked",
    question: `${LONG_SENTENCE} ${LONG_URL}`,
    now: null,
    notes: [`${LONG_WORD}: ${LONG_URL}`],
    thread: [
      {
        id: "u-stress",
        instruction: `${LONG_SENTENCE} The file is here: ${LONG_URL}`,
        by: MARIE,
        status: "asked",
        started_at: at(20),
        ended_at: at(2),
        steps: [`Downloading ${LONG_URL}`, `Analysing ${LONG_WORD}`],
        result: null,
        question: `${LONG_SENTENCE} ${LONG_URL}`,
        error: null,
        files: [
          {
            index: 0,
            name: `${LONG_WORD}.pdf`,
            kind: "file",
            media_type: "application/pdf",
            size: 12_000,
            given: false,
          },
        ],
        delivered: null,
        steered: [],
      },
    ],
  });
  db.alerts.unshift({
    id: `a-${"fedcba9876543210".repeat(2)}`,
    title: `${LONG_WORD} replies to ${LONG_NAME}`,
    instruction: `Tell ${LONG_NAME} at once`,
    condition: `${LONG_WORD} replies about ${LONG_URL}`,
    trigger: "events",
    at: null,
    times: [],
    days: [],
    kinds: ["mail"],
    frequency: "until_rung",
    until: null,
    urgent: true,
    owner: MARIE,
    origin: { session: "s-stress", channel: "web" },
    created_at: at(300),
    next_due: null,
    rang: 1,
    rings: [
      {
        id: "ring-stress",
        at: at(30),
        cause: "match",
        item_title: `${LONG_WORD} ${LONG_URL}`,
        item_kind: "mail",
        summary: `${LONG_WORD} replied to ${LONG_NAME}`,
      },
    ],
  });
  db.memories.unshift({
    id: "m-stress",
    text: `${LONG_NAME} keeps her papers at ${LONG_URL} and calls it ${LONG_WORD}.`,
    place: { path: `people/${MARIE.id}`, shelf: "people", name: MARIE.id, person: MARIE },
    told_by: MARIE,
    tied_to: null,
    learnt_in: "web",
    created_at: at(10),
    updated_at: at(10),
    learnt_event: null,
    session: "s-stress",
    editable: true,
  });
  // a project the agent named at length, and what the upkeep set aside from it
  const project = `projects/${LONG_ROOM}-renovation-and-insulation`;
  const renovation = {
    path: project,
    shelf: "projects",
    name: project.slice("projects/".length),
    person: null,
  } as const;
  db.memories.push({
    id: "m-stress-project",
    text: LONG_SENTENCE,
    place: renovation,
    told_by: MARIE,
    tied_to: `task:${"0123456789abcdef".repeat(2)}`,
    learnt_in: "web",
    created_at: at(20),
    updated_at: at(20),
    learnt_event: null,
    session: "s-stress",
    editable: true,
  });
  db.retired.unshift({
    memory_id: "m-stress-old",
    text: `${LONG_NAME} keeps her papers at ${LONG_URL}.`,
    place: renovation,
    reason: "stale",
    why: LONG_SENTENCE,
    tied_to: null,
    into: null,
    merged_text: null,
    at: at(15),
    event: 1,
  });
  const connection = db.connections[0];
  if (connection) {
    connection.account = `${"a.very.long.mailbox.identifier".repeat(2)}@example-household-provider.org`;
    connection.status = "error";
    connection.status_reason = { message: { id: "connection-status-reason", args: {} }, text: PROVIDER_ERROR };
  }
  const satellite = db.satellites[0];
  if (satellite) satellite.room = LONG_ROOM;
  const persona = db.config.document.persona as Record<string, unknown>;
  persona.character = `${LONG_SENTENCE} ${LONG_URL}`;
  const tools = db.config.document.tools as Record<string, unknown>[];
  tools.push({ kind: "mcp", name: LONG_WORD, url: LONG_URL, headers: { [`X-${LONG_WORD}`]: "secret-value" } });
  db.config.vault[`tools.${LONG_WORD}.token.${"x".repeat(40)}`] = { value: LONG_WORD, at: at(5) };
  // what runs is what the file says: the long server is plugged in, the first satellite is in the long room
  db.system.components = components(db.config.document, db);
}
