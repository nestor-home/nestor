/**
 * The API v1 as Nestor answers it, on the mock state: the same paths, codes and error bodies,
 * its state and every answer typed as the API's generated schemas, so the mocks cannot drift from it.
 */
import { HttpResponse, http, type JsonBodyType, delay as latency, sse } from "msw";
import { type components, dayValues, shelfValues } from "@/api/schema.gen";
import { oneOf } from "@/lib/enums";
import { addMessage, answerTo, MENTIONS, mentionedIn, opensTurn } from "./chats";
import * as config from "./config";
import { LIVE } from "./day";
import { db, type MockAddition, save } from "./db";
import { picture, recording } from "./files";
import {
  arriving,
  components as componentsOf,
  connectors as connectorsOf,
  executors as executorsOf,
  METHODS,
  type MockPending,
  type MockPerson,
  NO_RULE,
  PROTOCOL,
  reread,
  SCOPES,
  services as servicesOf,
  tools as toolsOf,
} from "./fixtures";
import { inFrench } from "./french";
import { brought } from "./instance";
import { facets, filtersOf, matching } from "./journal";
import { catalogueOf, type Draft, errorText, type Lang, localize, render, toItem } from "./messages";
import * as usage from "./usage";

type In<N extends keyof components["schemas"]> = components["schemas"][N];

const API = "/api/v1";

/**
 * A real server's latency, in the browser only: under test it would only slow every render of
 * the whole app and make the waits of parallel test files race against it.
 */
const delay = (ms: number) => (import.meta.env.MODE === "test" ? Promise.resolve() : latency(ms));
const PAGE = 30;
export const CSRF = "mock-csrf-token";

/** The language of this request's answers: the account's, else the browser's, else English. */
let lang: Lang = "en";

function listen(request: Request): void {
  const account = db.accounts.find((a) => a.id === db.signedIn);
  const asked = request.headers.get("Accept-Language")?.slice(0, 2);
  lang = (account?.locale as Lang | null) ?? (asked === "fr" || asked === "en" ? asked : "en");
}

/** A JSON answer in the reader's language: the household's texts follow it (french.ts). */
const json = <T extends JsonBodyType>(body: T, init?: ResponseInit) =>
  HttpResponse.json(lang === "fr" ? inFrench(body) : body, init);

/** The journal as the reader reads it, so that a search or a room filter finds what they see. */
const journal = () => (lang === "fr" ? db.journal.map(inFrench) : db.journal);

const noContent = () => new HttpResponse(null, { status: 204 });

/** An API error as Nestor's `ApiError` writes it: its message is `error-<code with dashes>`. */
const fail = (status: number, code: In<"ErrorDetail">["code"], args: Record<string, string | number> = {}) => {
  const id = `error-${code.replace(/_/g, "-")}`;
  return HttpResponse.json(
    { error: { code, message_id: id, args, message: errorText(lang, id, args) } } satisfies In<"ErrorOut">,
    { status },
  );
};

/** The key notifications are signed with: what a browser subscribes with (RFC 8291's example key). */
const PUSH_KEY = "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8";

/** An account's devices that take notifications, as the API lists them. */
const pushDevicesOf = (account: string | null): In<"PushDeviceOut">[] =>
  db.push.filter((d) => d.account_id === account).map(({ account_id: _, ...device }) => device);

/** What Nestor answers when a thing is missing, by thing (`not_found` when it says no more). */
const MISSING = {
  account: "not_found",
  event: "journal_entry_unknown",
  attachment: "attachment_unknown",
  connection: "connection_unknown",
  task: "task_unknown",
  memory: "memory_unknown",
  invitation: "invitation_unknown",
  satellite: "satellite_unknown",
  alert: "alert_unknown",
  confirmation: "confirmation_unknown",
} as const;

const notFound = (what: keyof typeof MISSING) => fail(404, MISSING[what]);

/** A file served as the server serves one of its kind: a picture, a recording, or a document to download. */
function file(kind: In<"AttachmentKind">): Response {
  const [body, type] =
    kind === "image"
      ? [picture(), "image/png"]
      : kind === "voice" || kind === "audio"
        ? [recording(), "audio/wav"]
        : [new TextEncoder().encode("%PDF-1.4\n"), "application/octet-stream"];
  return new HttpResponse(body, { headers: { "Content-Type": type } });
}

const signedIn = () => db.accounts.find((a) => a.id === db.signedIn) ?? null;

/** Every call of the ledger, made once: four months of them. */
let ledger: usage.MockCall[] | null = null;
const calls = () => {
  ledger ??= usage.mockCalls();
  return ledger;
};

/** What a usage request reads: its query, its period resolved, and the calls it keeps. */
function reading(request: Request) {
  const query = new URL(request.url).searchParams;
  const span = usage.spanOf((query.get("period") ?? "30d") as In<"Period">);
  return { query, span, kept: usage.within(calls(), span, query, ownUsage()) };
}

/** Whose calls the signed-in account reads: every one's (`undefined`), or only their person's. */
const ownUsage = (): string | null | undefined =>
  scopes().includes("usage.read.all") ? undefined : (signedIn()?.person?.id ?? null);
const scopes = () => {
  const account = signedIn();
  return account ? SCOPES[account.role] : [];
};

// -- watching and calling ---------------------------------------------------------------------------

/** The sessions open on the mock server, by id: which device, and since when. */
const sessions = new Map<string, { device: string; room: string; opened: number }>();

/** What answers the browser's offer: no device films here, the browser's mock peer shows a test pattern instead. */
const MOCK_ANSWER = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=nestor-mock\r\nt=0 0\r\n";

/** The scopes of watching (`view`) or calling (`call`): through the devices that list one, or through every one. */
const mediaScopes = (purpose: In<"Purpose">) => [`media.${purpose}`, `media.${purpose}.all`];

/** Whether the reader may watch or call through the device: any with the `.all` scope, else when it lists them. */
function mayMedia(satellite: In<"SatelliteOut">, purpose: In<"Purpose">): boolean {
  const account = signedIn();
  const held: readonly string[] = scopes();
  if (!account) return false;
  if (held.includes(`media.${purpose}.all`)) return true;
  if (!held.includes(`media.${purpose}`)) return false;
  const listed = purpose === "view" ? satellite.access.viewers : satellite.access.callers;
  return listed.some((p) => p.id === account.person?.id);
}

/** Without a scope of what is asked (or of either, for the list), the server refuses. */
function mediaRefused(purpose?: In<"Purpose">): Response | null {
  const held: readonly string[] = scopes();
  const needs = purpose ? mediaScopes(purpose) : [...mediaScopes("view"), ...mediaScopes("call")];
  return needs.some((s) => held.includes(s)) ? null : fail(403, "forbidden");
}

/** The device a session or a picture is asked of, when the reader may and it can; else the server's refusal. */
function mediaDevice(id: string, purpose: In<"Purpose">): In<"SatelliteOut"> | Response {
  const satellite = db.satellites.find((x) => x.id === id);
  if (!satellite) return notFound("satellite");
  if (!mayMedia(satellite, purpose)) return fail(403, "media_forbidden");
  if (purpose === "view" ? !satellite.films : !satellite.calls) return fail(409, "media_unable");
  const off = purpose === "view" ? cameraOff(satellite) : null;
  if (off) return fail(409, "media_camera_off", { off });
  if (!satellite.connected) return fail(409, "media_offline");
  return satellite;
}

const minutesOf = (clock: string) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3, 5));

/** The day and the minute of `now` in the household's time zone (the mock file's `persona.timezone`). */
function householdTime(now: Date): { day: In<"Day">; minute: number } {
  const zone = (db.config.document.persona as { timezone?: string } | undefined)?.timezone ?? "UTC";
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(now);
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return {
    day: part("weekday").toLowerCase() as In<"Day">,
    minute: Number(part("hour")) * 60 + Number(part("minute")),
  };
}

/** Whether `now` falls in the slot, in the household's time: past midnight when it ends before it starts, a whole
 *  day when both are equal. */
function covers(slot: In<"QuietHoursIO">, now: Date): boolean {
  const { day, minute } = householdTime(now);
  const before = dayValues[(dayValues.indexOf(day) + 6) % 7] as In<"Day">;
  const [start, end] = [minutesOf(slot.start), minutesOf(slot.end)];
  if (start < end) return slot.days.includes(day) && start <= minute && minute < end;
  return (slot.days.includes(day) && minute >= start) || (slot.days.includes(before) && minute < end);
}

/** Why the device's camera does not film now, as the server tells it: its switch, then its privacy rules. Presence
 *  that cannot tell counts as someone home. */
function cameraOff(satellite: In<"SatelliteOut">): In<"Off"> | null {
  const { camera, privacy } = satellite.access;
  if (!camera) return "switched_off";
  if (privacy.quiet.some((slot) => covers(slot, new Date()))) return "quiet_hours";
  if (privacy.off_when_home) {
    if (!db.home) return "someone_home";
    const ids = privacy.home_people.length ? privacy.home_people.map((p) => p.id) : db.people.map((p) => p.id);
    const home = (id: string) => db.people.find((p) => p.id === id)?.presence?.home;
    if (!ids.length || ids.some((id) => home(id) !== false)) return "someone_home";
  }
  return null;
}

/** A file to download, named as the server names it: quoted when plain, else encoded (RFC 6266). */
function disposition(name: string): string {
  const quoted = encodeURIComponent(name);
  return quoted === name ? `attachment; filename="${name}"` : `attachment; filename*=utf-8''${quoted}`;
}

/** Every call but sign-in and invitations needs the session; unsafe ones also the CSRF header. */
function guard(request: Request): Response | null {
  listen(request);
  if (restarting()) return HttpResponse.error();
  if (!signedIn()) return fail(401, "unauthenticated");
  if (request.method !== "GET" && request.headers.get("X-CSRF-Token") !== CSRF) return fail(403, "csrf_failed");
  return null;
}

/** How long a mock satellite takes to install a version and come back on it. */
const UPDATE_MS = 4_000;

/** While the instance restarts nothing answers; it comes back a little later. */
let downUntil = 0;

/** Back to a running instance, between tests. */
export function resetServer(): void {
  downUntil = 0;
  answer = null;
  recordings.clear();
  sessions.clear();
  for (const timer of pending) clearTimeout(timer);
  pending.clear();
}

/** What the mock server does later (an install, a satellite coming back): never into the next test. */
const pending = new Set<ReturnType<typeof setTimeout>>();
function later(run: () => void, ms: number): void {
  const timer = setTimeout(() => {
    pending.delete(timer);
    run();
  }, ms);
  pending.add(timer);
}
const restarting = () => Date.now() < downUntil;
export const RESTART_MS = 2_500;
export const INSTALL_MS = 3_000; // a release installing, before the restart

const owners = () => db.accounts.filter((a) => a.role === "owner" && !a.disabled);

let sequence = 0;
const newId = (prefix: string) => `${prefix}-${Date.now().toString(36)}${(sequence++).toString(36)}`;

/** A person of the mock household as the API names them: `{id, name}`. */
const refOf = (id: string): In<"PersonRef"> => ({ id, name: db.people.find((p) => p.id === id)?.name ?? id });

/** A place path as the reader sees it: a French reader gets the French names of the mock's projects and topics. */
const shown = (path: string) => (lang === "fr" ? inFrench(path) : path);

/** A name as places keep it (Nestor's `slug`): lowercase words joined by hyphens. */
const slug = (text: string) =>
  text
    .normalize("NFC")
    .trim()
    .toLowerCase()
    .replace(/[\s_/]+/g, "-")
    .replace(/[^\p{L}\p{N}_-]+/gu, "")
    .split("-")
    .filter(Boolean)
    .join("-");

/**
 * Where a memory may be filed, as Nestor parses a place: `people/<a person of the household>`, `home`, `household`,
 * `projects/<name>` or `topics/<name>`; a place a memory already has, as the reader saw it, is that place.
 */
function placeOf(text: string): In<"PlaceOut"> | null {
  const known = db.memories.map((m) => m.place).find((p) => shown(p.path) === text.trim());
  if (known) return known;
  const [head = "", ...rest] = text
    .trim()
    .replace(/^\/+|\/+$/g, "")
    .split("/");
  const shelf = head.trim().toLowerCase();
  const name = rest.join("/").trim();
  if (!oneOf(shelfValues, shelf)) return null;
  if (shelf === "home" || shelf === "household") return name ? null : { path: shelf, shelf, name: null, person: null };
  if (shelf === "people") {
    if (!db.people.some((p) => p.id === name)) return null;
    return { path: `people/${name}`, shelf, name, person: refOf(name) };
  }
  const named = slug(name);
  return named ? { path: `${shelf}/${named}`, shelf, name: named, person: null } : null;
}

const itemOut = (item: In<"JournalItem">) => localize(item, lang);

/** The tasks the signed-in account reaches: all of them with `tasks.manage`, else its person's. */
function reachableTasks(): In<"TaskThreadOut">[] {
  if (scopes().includes("tasks.manage")) return db.tasks;
  const person = signedIn()?.person?.id;
  return db.tasks.filter((t) => person && t.owner?.id === person);
}

const reachableTask = (id: unknown) => reachableTasks().find((t) => t.id === id);

/** Stop the turn that works, as the executor confirms it: whether there was one. */
function stopWorking(task: In<"TaskThreadOut">): boolean {
  const working = task.thread.at(-1);
  if (working?.status !== "running") return false;
  working.status = "stopped";
  working.ended_at = new Date().toISOString();
  reread(task, false);
  journalize({
    type: "task.turn.ended",
    title: `Task ${task.id.slice(2)} stopped (${Math.round((Date.now() - Date.parse(working.started_at)) / 60_000)} min)`,
    brand: task.executor,
    links: { task: task.id },
  });
  return true;
}

/** What changing a memory writes in the journal, as the server does: by whom, linked to the memory. */
function journalizeMemory(type: "memory.corrected" | "memory.moved" | "memory.forgotten", id: string, title: string) {
  const person = signedIn()?.person;
  journalize({ type, title, people: person ? [person] : [], links: { memory: id } });
}

/** A memory's place as the journal names it (messages.ts reads it back). */
const whereOf = (place: In<"PlaceOut">) =>
  place.person?.name ??
  (place.shelf === "home"
    ? "the house"
    : place.shelf === "household"
      ? "the household"
      : (place.name ?? "").replaceAll("-", " "));

/** From the admin, whoever asked for a do not disturb lifts it, and whoever manages every alert, as the server says. */
function lifts(quiet: { by: In<"PersonRef"> | null }): boolean {
  if (scopes().includes("alerts.manage.all")) return true;
  const person = signedIn()?.person;
  return scopes().includes("alerts.manage.own") && !!person && person.id === quiet.by?.id;
}

/** The wake word as the server tidies it (`WakeWord.checked`): spaces collapsed, and a variant repeating the word or
 * another variant, whatever its case, dropped. */
const tidy = (word: string) => word.trim().split(/\s+/).join(" ");
const sameWord = (a: string, b: string) => tidy(a).toLowerCase() === tidy(b).toLowerCase();
function checkedWord(word: string, variants: string[]): { word: string; variants: string[] } {
  const kept: string[] = [];
  for (const variant of variants.map(tidy)) if (![word, ...kept].some((k) => sameWord(variant, k))) kept.push(variant);
  return { word: tidy(word), variants: kept };
}

/** Calls that manage satellites and the wake word: the session, then the scope. */
function manages(request: Request): Response | null {
  return guard(request) ?? (scopes().includes("satellites.manage") ? null : fail(403, "forbidden"));
}

/** A new journal entry at the next position, as the stream and the list will send it. */
function journalize(draft: Draft): In<"JournalItem"> {
  const position = db.journal.reduce((last, e) => Math.max(last, e.item.position), 0) + 1;
  const item = toItem(draft, { position, id: newId("e"), at: new Date().toISOString() });
  db.journal.unshift({ item, record: { type: item.type, version: 1, at: item.at, ...item.links } });
  save();
  return item;
}

// -- what the server composes from its state --------------------------------------------------------

const meOut = (account: In<"AccountOut">): In<"MeOut"> => ({
  account,
  locale: account.locale ?? lang,
  scopes: SCOPES[account.role],
  csrf_token: CSRF,
  assistant: db.system.agent.name,
  agent: { name: db.system.agent.name, status: "started" },
  restart_required: db.config.restart_required,
  pending_changes: db.config.pending_changes,
});

const personOut = ({ account, ...person }: MockPerson): In<"PersonOut"> => ({
  ...person,
  account: db.accounts.find((a) => a.id === account) ?? null,
  connections: db.connections.filter((c) => c.owner?.id === person.id),
});

const connectionDetail = (connection: In<"ConnectionOut">): In<"ConnectionDetail"> => ({
  ...connection,
  tools: db.tools[connection.id] ?? [],
  services: db.services[connection.id] ?? [],
});

const pendingOut = ({ expires_at, ...pending }: MockPending): In<"PendingOut"> => ({
  ...pending,
  expires_in_s: Math.max(0, Math.round((Date.parse(expires_at) - Date.now()) / 1000)),
});

// -- voices -----------------------------------------------------------------------------------------

/** A guided recording in progress, as the mock server keeps it: phrases kept, attempts by phrase. */
interface MockRecording {
  id: string;
  person: string;
  learning: boolean;
  taken: Set<number>;
  attempts: Map<number, number>;
}
const recordings = new Map<string, MockRecording>();
/** How many recordings are open (started, neither finished nor abandoned). */
export const recordingsInProgress = () => recordings.size;
const PHRASES = [1, 2, 3, 4, 5].map((n) => `voice-phrase-${n}`);

/** Their own voice; an owner, the voice of someone without an account (as the server decides). */
function mayManageVoice(person: string): boolean {
  const account = signedIn();
  if (!account) return false;
  if (account.person?.id === person) return true;
  return account.role === "owner" && !db.people.find((p) => p.id === person)?.account;
}

const silentVoice = { enrolled: false, learning: false, learned: 0, enrolled_at: null, last_learned_at: null };

const voiceOut = (person: string): In<"VoiceOut"> => ({
  ...(db.voices[person] ?? silentVoice),
  manageable: mayManageVoice(person),
});

/** The samples of a 16-bit mono WAV at 16 kHz, or null when it is anything else. */
async function wavSeconds(request: Request): Promise<number | null> {
  const body = await request.arrayBuffer();
  if (request.headers.get("Content-Type") !== "audio/wav" || body.byteLength < 44) return null;
  const view = new DataView(body);
  const text = (at: number) => String.fromCharCode(...new Uint8Array(body, at, 4));
  if (text(0) !== "RIFF" || text(8) !== "WAVE" || view.getUint16(20, true) !== 1) return null;
  if (view.getUint16(22, true) !== 1 || view.getUint32(24, true) !== 16_000 || view.getUint16(34, true) !== 16) {
    return null;
  }
  return view.getUint32(40, true) / 2 / 16_000;
}

/** The person a recording is for, when the reader may manage that voice; else the refusal. */
function managedRecording(id: string): MockRecording | Response {
  const recording = recordings.get(id);
  if (!recording) return fail(404, "not_found");
  if (!mayManageVoice(recording.person)) return fail(403, "voice_not_yours");
  return recording;
}

const voiceHandlers = [
  http.get(`${API}/household/people/:id/voice`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    if (!db.people.some((p) => p.id === params.id)) return fail(404, "person_unknown");
    return json(voiceOut(String(params.id)));
  }),

  http.post(`${API}/household/people/:id/voice/recording`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const person = String(params.id);
    if (!db.people.some((p) => p.id === person)) return fail(404, "person_unknown");
    if (!mayManageVoice(person)) return fail(403, "voice_not_yours");
    const { learning } = (await request.json()) as In<"RecordingIn">;
    const id = newId("rec");
    recordings.set(id, { id, person, learning, taken: new Set(), attempts: new Map() });
    return HttpResponse.json(
      {
        id,
        person,
        phrases: PHRASES.map((p) => render(lang, { id: p, args: {} })),
        next: 0,
      } satisfies In<"RecordingOut">,
      { status: 201 },
    );
  }),

  /** Every phrase passes but the second, refused once as too short: the flow shows a retry. */
  http.put(`${API}/voice/recordings/:id/phrases/:n`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const recording = managedRecording(String(params.id));
    if (recording instanceof Response) return recording;
    const phrase = Number(params.n);
    if (!(phrase >= 0 && phrase < PHRASES.length)) return fail(400, "audio_format");
    const seconds = await wavSeconds(request);
    if (seconds === null) return fail(400, "audio_format");
    await delay(400);
    const attempts = (recording.attempts.get(phrase) ?? 0) + 1;
    recording.attempts.set(phrase, attempts);
    const problem = seconds < 0.5 || (phrase === 1 && attempts === 1) ? "too_short" : null;
    if (!problem) recording.taken.add(phrase);
    return json({
      kept: !problem,
      problem,
      taken: recording.taken.size,
      total: PHRASES.length,
    } satisfies In<"PhraseOut">);
  }),

  http.post(`${API}/voice/recordings/:id/finish`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const recording = managedRecording(String(params.id));
    if (recording instanceof Response) return recording;
    if (recording.taken.size < PHRASES.length)
      return fail(400, "invalid", { detail: "some phrases are still missing" });
    await delay(500);
    recordings.delete(recording.id);
    const learned = db.voices[recording.person];
    db.voices[recording.person] = {
      enrolled: true,
      learning: recording.learning,
      learned: learned?.learned ?? 0,
      enrolled_at: new Date().toISOString(),
      last_learned_at: learned?.last_learned_at ?? null,
    };
    save();
    return json(voiceOut(recording.person));
  }),

  http.delete(`${API}/voice/recordings/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const recording = managedRecording(String(params.id));
    if (recording instanceof Response) return recording;
    recordings.delete(recording.id);
    return noContent();
  }),

  /** The voice recorded last is the one recognised, comfortably above the threshold. */
  http.post(`${API}/voice/hear`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    if ((await wavSeconds(request)) === null) return fail(400, "audio_format");
    await delay(300);
    const [person] = Object.entries(db.voices)
      .filter(([, v]) => v.enrolled && v.enrolled_at)
      .sort(([, a], [, b]) => (b.enrolled_at ?? "").localeCompare(a.enrolled_at ?? ""))
      .map(([id]) => id);
    const name = db.people.find((p) => p.id === person)?.name ?? null;
    return json({
      person: person ?? null,
      name,
      score: person ? 0.82 : 0.31,
      threshold: 0.55,
    } satisfies In<"HeardOut">);
  }),

  http.put(`${API}/household/people/:id/voice/learning`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const person = String(params.id);
    if (!mayManageVoice(person)) return fail(403, "voice_not_yours");
    const { learning } = (await request.json()) as In<"LearningIn">;
    db.voices[person] = { ...(db.voices[person] ?? silentVoice), learning };
    save();
    return json(voiceOut(person));
  }),

  http.delete(`${API}/household/people/:id/voice`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const person = String(params.id);
    if (!mayManageVoice(person)) return fail(403, "voice_not_yours");
    await delay(200);
    const voice = db.voices[person];
    if (new URL(request.url).searchParams.get("learned_only") === "true" && voice) {
      db.voices[person] = { ...voice, learned: 0, last_learned_at: null };
    } else delete db.voices[person];
    save();
    return json(voiceOut(person));
  }),
];

// -- the thread with the agent ------------------------------------------------------------------

const SESSION = "web:mathis";

/** How far the thread was read, and Nestor's messages in it since, up to 100. */
const unreadOf = (): In<"ChatUnreadOut"> => {
  const { seen, messages } = db.thread;
  const unread = messages.filter((m) => m.role === "assistant" && m.position > seen).length;
  return { session: SESSION, seen, unread: Math.min(unread, 100) };
};

type LiveEvent = In<"LiveEventOut">;
const pages = new Set<(event: LiveEvent) => void>();

/** What every open page hears of the thread and the agent, as the server's live stream tells it. */
export function onLive(page: (event: LiveEvent) => void): () => void {
  pages.add(page);
  return () => pages.delete(page);
}

const tell = (event: LiveEvent) => {
  for (const page of pages) page(event);
};

/** The answer being written, as the server keeps it: whether Nestor writes, and whether it was stopped. */
interface MockAnswer {
  doing: { tool: string; site: string | null } | null;
  stopped: boolean;
}

let answer: MockAnswer | null = null;

const typingOf = (): LiveEvent => ({
  type: "typing",
  typing: answer !== null,
  tool: answer?.doing?.tool ?? null,
  site: answer?.doing?.site ?? null,
});

/** `by`'s reaction to the message `id` is now `emoji` (none when `null`), as the server keeps it, told to every page. */
function react(id: string, by: "person" | "assistant", emoji: string | null): void {
  const message = db.thread.messages.find((m) => m.id === id);
  if (!message) return;
  const others = message.reactions.filter((r) => r.by !== by);
  message.reactions = emoji === null ? others : [...others, { by, emoji }];
  save();
  tell({ type: "reaction", message: id, by, emoji });
}

/**
 * Write the answer to the message `asked` (`text`) in the background, as the server does: it goes on if the page is
 * left, and comes whole. A thanks or an acknowledgement is only reacted to, as Nestor does with its `react` tool.
 */
async function write(current: MockAnswer, asked: string, text: string, files: number): Promise<void> {
  const reply = answerTo(text, files);
  const said = lang === "fr" ? inFrench(reply.answer) : reply.answer;
  tell(typingOf());
  await delay(700);
  if (reply.reaction) {
    if (!current.stopped) react(asked, "assistant", reply.reaction);
    answer = null;
    tell(typingOf());
    return;
  }
  for (const working of reply.working) {
    if (current.stopped) break;
    current.doing = working;
    tell(typingOf());
    await delay(900);
  }
  if (!current.stopped) await delay(Math.min(2_000, said.length * 8)); // the time it takes to write it
  answer = null;
  if (!current.stopped) {
    const added = addMessage(db.thread, "assistant", said.trim());
    save();
    tell({ type: "message", message: added });
  }
  tell(typingOf());
  if (!current.stopped) tell({ type: "read", unread: unreadOf() });
}

const chatHandlers = [
  http.get(`${API}/chat`, ({ request }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    const query = new URL(request.url).searchParams;
    const before = query.get("before") ? Number(query.get("before")) : null;
    const limit = Number(query.get("limit") ?? 50);
    const all = db.thread.messages;
    const end = before === null ? all.length : all.findIndex((m) => m.position >= before);
    const stop = end < 0 ? all.length : end;
    let start = Math.max(0, stop - limit);
    // a page starts where a turn opens: a turn is never split between two
    while (start > 0 && start < stop && !opensTurn(all, start)) start += 1;
    const messages = all.slice(start, stop);
    return json({
      messages,
      before: start > 0 ? (messages[0]?.position ?? null) : null,
      unread: unreadOf(),
    } satisfies In<"ChatThreadOut">);
  }),

  http.get(`${API}/chat/unread`, ({ request }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    return json(unreadOf());
  }),

  http.post(`${API}/chat/seen`, async ({ request }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    const { position } = (await request.json()) as In<"ChatSeenIn">;
    db.thread.seen = Math.max(db.thread.seen, position); // never moves back
    save();
    tell({ type: "read", unread: unreadOf() });
    return json(unreadOf());
  }),

  http.get(`${API}/chat/mentions`, ({ request }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    return json(MENTIONS satisfies In<"MentionOut">[]);
  }),

  http.post(`${API}/chat/messages`, async ({ request }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    const body = (await request.json()) as In<"ChatMessageIn">;
    if (db.thread.messages.some((m) => m.id === body.id)) return json({ id: body.id }, { status: 202 }); // sent again
    const files = (body.files ?? []).map((f, index) => ({
      position: 0,
      index,
      kind: f.kind,
      media_type: f.media_type,
      size: Math.round((f.data.length * 3) / 4),
      name: f.name ?? null,
      transcript: f.kind === "voice" ? (lang === "fr" ? "Allume le salon." : "Turn on the living room.") : null,
    }));
    const said = [body.text ?? "", ...files.map((f) => f.transcript ?? "")].join(" ");
    const mentions = mentionedIn(body.text ?? "");
    const quoted = body.reply_to ? db.thread.messages.find((m) => m.position === body.reply_to) : undefined;
    if (body.reply_to && !quoted) return fail(404, "chat_message_unknown");
    const reply_to = quoted ? { id: quoted.id, role: quoted.role, text: quoted.text } : null;
    const sent = addMessage(db.thread, "person", body.text ?? "", { files, mentions, id: body.id, reply_to });
    save();
    tell({
      type: "received",
      id: sent.id,
      text: sent.text,
      at: sent.at,
      files: files.map((f) => ({ kind: f.kind, media_type: f.media_type, name: f.name })),
    });
    tell({ type: "message", message: sent });
    if (answer) answer.stopped = true; // a new message: what was being written is abandoned
    const current: MockAnswer = { doing: null, stopped: false };
    answer = current;
    void write(current, sent.id, said, files.length);
    return json({ id: sent.id } satisfies In<"ChatSentOut">, { status: 202 });
  }),

  http.put(`${API}/chat/messages/:position/reaction`, async ({ request, params }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    const message = db.thread.messages.find((m) => m.position === Number(params.position));
    if (!message || message.role === "failed") return fail(404, "chat_message_unknown");
    const { emoji } = (await request.json()) as In<"ChatReactionIn">;
    react(message.id, "person", emoji);
    return noContent();
  }),

  http.delete(`${API}/chat/messages/:position/reaction`, ({ request, params }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    const message = db.thread.messages.find((m) => m.position === Number(params.position));
    if (!message || message.role === "failed") return fail(404, "chat_message_unknown");
    react(message.id, "person", null);
    return noContent();
  }),

  http.post(`${API}/chat/stop`, ({ request }) => {
    const refused = guard(request) ?? needsPerson();
    if (refused) return refused;
    if (answer) answer.stopped = true; // abandoned: nothing of it shows
    answer = null;
    tell(typingOf());
    return noContent();
  }),
];

/** The thread is a person's: an account linked to no one of the household has none. */
const needsPerson = () => (signedIn()?.person ? null : fail(403, "chat_needs_person"));

export const handlers = [
  ...voiceHandlers,
  ...chatHandlers,
  // -- session ----------------------------------------------------------------------------------
  http.get(`${API}/me`, async ({ request }) => {
    listen(request);
    if (restarting()) return HttpResponse.error();
    await delay(120);
    const account = signedIn();
    return account ? json(meOut(account)) : fail(401, "unauthenticated");
  }),

  http.post(`${API}/session`, async ({ request }) => {
    listen(request);
    await delay(300);
    const { login, password } = (await request.json()) as In<"LoginIn">;
    const account = db.accounts.find((a) => a.login.toLowerCase() === login.trim().toLowerCase());
    if (!account || password !== "nestor") return fail(401, "invalid_credentials");
    if (account.disabled) return fail(401, "invalid_credentials");
    db.signedIn = account.id;
    save();
    listen(request);
    return json(meOut(account));
  }),

  http.delete(`${API}/session`, () => {
    db.signedIn = null;
    save();
    return noContent();
  }),

  http.put(`${API}/me/locale`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { locale } = (await request.json()) as In<"LocaleIn">;
    const account = signedIn();
    if (!account) return fail(401, "unauthenticated");
    account.locale = locale;
    save();
    listen(request);
    return json(meOut(account));
  }),

  http.get(`${API}/i18n`, () =>
    HttpResponse.json({ locales: ["en", "fr"], default: "en", household: "en" } satisfies In<"LanguagesOut">),
  ),

  // Nestor's own catalogue, as the server sends it (no plugin adds to it here)
  http.get(`${API}/i18n/:locale`, ({ params }) =>
    params.locale === "en" || params.locale === "fr"
      ? new HttpResponse(catalogueOf(params.locale), { headers: { "Content-Type": "text/plain" } })
      : new HttpResponse(null, { status: 404 }),
  ),

  // -- invitations (no session, no CSRF: same origin only) ---------------------------------------
  http.post(`${API}/invitations/inspect`, async ({ request }) => {
    listen(request);
    await delay(150);
    const { token } = (await request.json()) as In<"InvitationTokenIn">;
    const invitation = db.invitations.find((i) => i.id === token && i.status === "pending");
    if (!invitation) return fail(404, "invitation_unknown");
    return json({
      role: invitation.role,
      person: invitation.person,
      expires_at: invitation.expires_at,
    } satisfies In<"InvitationPreview">);
  }),

  http.post(`${API}/invitations/accept`, async ({ request }) => {
    listen(request);
    await delay(300);
    const body = (await request.json()) as In<"InvitationAcceptIn">;
    const invitation = db.invitations.find((i) => i.id === body.token && i.status === "pending");
    if (!invitation) return fail(404, "invitation_unknown");
    if (body.password.length < 12) return fail(400, "weak_password", { length: 12 });
    if (db.accounts.some((a) => a.login === body.login)) return fail(409, "conflict");
    const account: In<"AccountOut"> = {
      id: newId("acc"),
      login: body.login,
      role: invitation.role,
      person: invitation.person,
      locale: lang,
      disabled: false,
      created_at: new Date().toISOString(),
      last_seen_at: new Date().toISOString(),
    };
    db.accounts.push(account);
    invitation.status = "accepted";
    db.signedIn = account.id;
    save();
    return json(meOut(account), { status: 201 });
  }),

  // -- accounts ---------------------------------------------------------------------------------
  http.get(`${API}/accounts`, ({ request }) => guard(request) ?? json(db.accounts)),
  http.get(`${API}/accounts/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const account = db.accounts.find((a) => a.id === params.id);
    return account ? json(account) : notFound("account");
  }),
  http.get(
    `${API}/invitations`,
    ({ request }) => guard(request) ?? json(db.invitations.filter((i) => i.status === "pending")),
  ),

  http.post(`${API}/invitations`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(250);
    const body = (await request.json()) as In<"InvitationIn">;
    const person = db.people.find((p) => p.id === body.person);
    // as the server: a member's or a guest's account belongs to a person of the household
    if ((body.role === "member" || body.role === "guest") && !person) {
      return fail(400, "person_required");
    }
    const invitation: In<"InvitationOut"> = {
      id: newId("inv"),
      role: body.role,
      person: person ? refOf(person.id) : null,
      status: "pending",
      created_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + 7 * 86_400_000).toISOString(),
    };
    db.invitations.push(invitation);
    save();
    return json(
      {
        invitation,
        token: invitation.id,
        url: `/invitation/${invitation.id}`,
      } satisfies In<"InvitationCreated">,
      { status: 201 },
    );
  }),

  http.delete(`${API}/invitations/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const invitation = db.invitations.find((i) => i.id === params.id);
    if (!invitation) return notFound("invitation");
    invitation.status = "revoked";
    save();
    return noContent();
  }),

  http.put(`${API}/accounts/:id/role`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(200);
    const account = db.accounts.find((a) => a.id === params.id);
    if (!account) return notFound("account");
    const { role } = (await request.json()) as In<"RoleIn">;
    if (account.role === "owner" && role !== "owner" && owners().length <= 1) {
      return fail(409, "last_owner");
    }
    account.role = role;
    save();
    return json(account);
  }),

  ...(["disable", "enable"] as const).map((action) =>
    http.post(`${API}/accounts/:id/${action}`, async ({ request, params }) => {
      const refused = guard(request);
      if (refused) return refused;
      await delay(200);
      const account = db.accounts.find((a) => a.id === params.id);
      if (!account) return notFound("account");
      if (action === "disable" && account.role === "owner" && owners().length <= 1) {
        return fail(409, "last_owner");
      }
      account.disabled = action === "disable";
      save();
      return json(account);
    }),
  ),

  // -- household --------------------------------------------------------------------------------
  http.get(`${API}/household/people`, ({ request }) => guard(request) ?? json(db.people.map(personOut))),
  http.get(`${API}/household/people/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const person = db.people.find((p) => p.id === params.id);
    return person ? json(personOut(person)) : fail(404, "person_unknown");
  }),

  // -- journal ----------------------------------------------------------------------------------
  http.get(`${API}/journal/facets`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(120);
    const filters = filtersOf(new URL(request.url));
    if (Array.isArray(filters)) return fail(422, "invalid_request", { fields: filters.join(", ") });
    return json(facets(journal(), filters));
  }),

  http.get(`${API}/live`, () => new HttpResponse(null, { status: 204 })), // in Node: tests drive a fake stream
  http.put(`${API}/live/:stream/viewing`, ({ request }) => guard(request) ?? noContent()),

  http.get(`${API}/journal/:position/attachments/:index`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const event = db.journal.find((e) => e.item.position === Number(params.position));
    const sent = db.thread.messages.flatMap((m) => m.files);
    const attachment =
      event?.item.attachments.find((a) => a.index === Number(params.index)) ??
      sent.find((f) => f.position === Number(params.position) && f.index === Number(params.index));
    return attachment ? file(attachment.kind) : notFound("attachment");
  }),

  http.get(`${API}/journal/:position`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const event = db.journal.find((e) => e.item.position === Number(params.position));
    if (!event) return notFound("event");
    return json({ item: itemOut(event.item), record: event.record } satisfies In<"JournalEntryOut">);
  }),

  http.get(`${API}/journal`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(200);
    const url = new URL(request.url);
    const before = url.searchParams.get("before");
    const limit = Number(url.searchParams.get("limit") ?? PAGE);
    if (limit < 1 || limit > 200) return fail(422, "invalid_request", { fields: "limit" });
    const filters = filtersOf(url);
    if (Array.isArray(filters)) return fail(422, "invalid_request", { fields: filters.join(", ") });
    let items = matching(journal(), filters);
    if (before) items = items.filter((e) => e.position < Number(before));
    const page = items.slice(0, limit).map(itemOut);
    return json({
      items: page,
      next_before: items.length > limit ? (page.at(-1)?.position ?? null) : null,
    } satisfies In<"JournalPage">);
  }),

  // -- system -----------------------------------------------------------------------------------
  http.get(
    `${API}/system`,
    ({ request }) =>
      guard(request) ??
      json({
        nestor: db.system.nestor,
        agent: { name: db.system.agent.name, status: "started" },
        restart_required: db.config.restart_required,
        pending_changes: db.config.pending_changes,
        relay: db.system.relay,
        components: db.system.components,
      } satisfies In<"SystemOut">),
  ),

  // -- notifications on the signed-in person's devices ------------------------------------------------
  http.get(
    `${API}/push`,
    ({ request }) => guard(request) ?? json({ public_key: PUSH_KEY, unavailable: null } satisfies In<"PushOut">),
  ),

  http.get(`${API}/push/devices`, ({ request }) => guard(request) ?? json(pushDevicesOf(db.signedIn))),

  http.post(`${API}/push/devices`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const body = (await request.json()) as In<"PushDeviceIn">;
    if (!body.endpoint.startsWith("https://")) return fail(400, "push_subscription_invalid");
    const device = {
      account_id: db.signedIn ?? "",
      id: newId("dev"),
      label: body.label ?? "",
      endpoint: body.endpoint,
      created_at: new Date().toISOString(),
      last_success_at: null,
    };
    db.push = [...db.push.filter((d) => d.endpoint !== body.endpoint), device];
    save();
    const { account_id: _, ...out } = device;
    return json(out satisfies In<"PushDeviceOut">, { status: 201 });
  }),

  http.delete(`${API}/push/devices/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const device = db.push.find((d) => d.id === params.id && d.account_id === db.signedIn);
    if (!device) return fail(404, "push_device_unknown");
    db.push = db.push.filter((d) => d !== device);
    save();
    return noContent();
  }),

  http.get(`${API}/executors`, ({ request }) => guard(request) ?? json(db.executors satisfies In<"ExecutorsOut">)),

  http.post(`${API}/executors/:name/key`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const executor = db.executors.executors.find((e) => e.name === params.name);
    if (!executor) return fail(404, "executor_unknown");
    if (!db.executors.url) return fail(409, "executors_unreachable");
    executor.key = { issued_at: new Date().toISOString(), last_used_at: null };
    save();
    const key = `nstx_${crypto.randomUUID().replaceAll("-", "")}`;
    const setup =
      executor.nestor_tools === "configured"
        ? `mcp_servers:\n  nestor:\n    url: "${db.executors.url}"\n    headers:\n      Authorization: "Bearer ${key}"\n`
        : null;
    return json({ key, url: db.executors.url, setup } satisfies In<"IssuedKeyOut">);
  }),

  http.delete(`${API}/executors/:name/key`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const executor = db.executors.executors.find((e) => e.name === params.name);
    if (!executor) return fail(404, "executor_unknown");
    executor.key = null;
    save();
    return new HttpResponse(null, { status: 204 });
  }),

  http.get(`${API}/system/updates`, ({ request }) => guard(request) ?? json(db.updates satisfies In<"UpdatesOut">)),

  http.post(`${API}/system/updates/install`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const body = (await request.json()) as In<"InstallIn">;
    if (!body.confirm) return fail(400, "update_unconfirmed");
    const updates = db.updates;
    if (!updates.installable || body.version !== updates.releases[0]?.version || updates.installing) {
      return fail(409, "update_not_installable");
    }
    updates.installing = body.version;
    updates.failed = null;
    save();
    // installed a few seconds later, then the restart: everyone signs in again on the new version
    later(() => {
      Object.assign(db.updates, { running: body.version, releases: [], installing: null });
      db.system.nestor.version = body.version;
      db.signedIn = null;
      downUntil = Date.now() + RESTART_MS;
      save();
    }, INSTALL_MS);
    return json(updates satisfies In<"UpdatesOut">, { status: 202 });
  }),

  // -- connectors -------------------------------------------------------------------------------
  http.get(`${API}/connectors`, ({ request }) => guard(request) ?? json(db.connectors)),

  http.get(`${API}/connectors/:kind`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const connector = db.connectors.find((c) => c.kind === params.kind);
    return connector ? json(connector) : fail(404, "connector_unknown", { kind: String(params.kind) });
  }),

  http.put(`${API}/connectors/:kind/client`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(250);
    const connector = db.connectors.find((c) => c.kind === params.kind);
    if (!connector) return fail(404, "connector_unknown", { kind: String(params.kind) });
    const body = (await request.json()) as In<"ClientIn">;
    if (!body.client_id.trim() || !body.client_secret.trim()) {
      return fail(400, "client_incomplete");
    }
    if (!connector.oauth) return fail(400, "not_oauth");
    connector.oauth = { ...connector.oauth, registered: true, client_id: body.client_id.trim() };
    save();
    return json(connector);
  }),

  http.post(`${API}/connectors/:kind/authorizations`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(400);
    const connector = db.connectors.find((c) => c.kind === params.kind);
    if (!connector) return fail(404, "connector_unknown", { kind: String(params.kind) });
    const body = (await request.json()) as In<"AuthorizationIn">;
    if (connector.auth === "discovered") return discovered(connector, body);
    if (!connector.oauth?.registered) return fail(400, "client_missing");
    // the provider's consent page would come first; the mock connects and sends the browser back
    const connection = plug(connector.kind, body.person ?? null, body.replaces ?? null, {});
    return json({
      authorize_url: `/connections/${connection.id}?connected=1`,
      connection: null,
    } satisfies In<"AuthorizationOut">);
  }),

  http.post(`${API}/connectors/:kind/connections`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(500);
    const connector = db.connectors.find((c) => c.kind === params.kind);
    if (!connector) return fail(404, "connector_unknown", { kind: String(params.kind) });
    const body = (await request.json()) as In<"SecretsIn">;
    const values = (body.values ?? {}) as Record<string, string>;
    const missing = connector.fields.filter((f) => f.default === null && !values[f.name]?.trim());
    if (missing.length) {
      return fail(400, "fields_missing", { fields: missing.map((f) => f.label).join(", ") });
    }
    if (values.host?.includes("invalid")) return fail(502, "provider_refused", { detail: "authentication failed" });
    const connection = plug(connector.kind, body.person ?? null, body.replaces ?? null, values);
    return json(connectionDetail(connection), { status: 201 });
  }),

  // -- connections ------------------------------------------------------------------------------
  http.get(`${API}/connections`, ({ request }) => guard(request) ?? json(db.connections)),

  http.get(`${API}/connections/:id`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(150);
    const connection = db.connections.find((c) => c.id === params.id);
    return connection ? json(connectionDetail(connection)) : notFound("connection");
  }),

  http.patch(`${API}/connections/:id`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(250);
    const connection = db.connections.find((c) => c.id === params.id);
    if (!connection) return notFound("connection");
    const body = (await request.json()) as In<"ConnectionSettingsIn">;
    if (body.confirm_writes !== undefined && body.confirm_writes !== null)
      connection.confirm_writes = body.confirm_writes;
    if (body.disabled_tools) {
      const off = new Set(body.disabled_tools);
      db.tools[connection.id] = (db.tools[connection.id] ?? []).map((t) => ({ ...t, enabled: !off.has(t.name) }));
      connection.disabled_tools = [...off];
    }
    save();
    return json(connectionDetail(connection));
  }),

  http.delete(`${API}/connections/:id`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(300);
    db.connections = db.connections.filter((c) => c.id !== params.id);
    save();
    return noContent();
  }),

  // -- satellites -------------------------------------------------------------------------------
  http.get(`${API}/satellites`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    advance();
    const now = new Date().toISOString();
    return json({
      pending: db.pairing.filter((p) => p.expires_at > now).map(pendingOut),
      paired: db.satellites,
      additions: db.additions.filter((a) => a.status === "active").map(additionOut),
    } satisfies In<"SatellitesOut">);
  }),

  http.get(`${API}/satellites/pairing-methods`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json({ methods: METHODS, recommended: "device_code.display" } satisfies In<"MethodsOut">);
  }),

  http.post(`${API}/satellites/additions`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const body = (await request.json()) as In<"AdditionIn">;
    if (body.room !== null && body.room !== undefined && !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(body.room))
      return fail(422, "invalid_request", { fields: "room" });
    if (db.additions.filter((a) => a.status === "active").length >= 8) return fail(409, "too_many_additions");
    await delay(250);
    const enrollment = body.method.startsWith("enrollment.");
    const now = Date.now();
    const addition: MockAddition = {
      id: newId("add"),
      method: body.method,
      name: body.name ?? null,
      room: body.room ?? null,
      capabilities: body.capabilities ?? null,
      created_at: new Date(now).toISOString(),
      expires_at: new Date(now + (body.ttl_s ?? 15 * 60) * 1000).toISOString(),
      status: "active",
      device_id: null,
      code: enrollment ? enrollmentCode() : null,
    };
    db.additions.push(addition);
    save();
    const code = addition.code;
    return json(
      {
        addition: additionOut(addition),
        code: code ? `${code.slice(0, 4)}-${code.slice(4)}` : null,
        uri: code ? `nestor+http://nestor.local:8471/?code=${code}` : null,
      } satisfies In<"StartedOut">,
      { status: 201 },
    );
  }),

  http.get(`${API}/satellites/additions`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    advance();
    return json({
      additions: db.additions.filter((a) => a.status === "active").map(additionOut),
    } satisfies In<"AdditionsOut">);
  }),

  http.get(`${API}/satellites/additions/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    advance();
    const addition = db.additions.find((a) => a.id === params.id);
    return addition ? json(additionOut(addition)) : fail(404, "addition_unknown");
  }),

  http.delete(`${API}/satellites/additions/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const addition = db.additions.find((a) => a.id === params.id && a.status === "active");
    if (!addition) return fail(404, "addition_unknown");
    addition.status = "cancelled";
    save();
    return noContent();
  }),

  http.post(`${API}/satellites/pending/:id/identify`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const pending = db.pairing.find((p) => p.pairing_id === params.id);
    if (!pending) return fail(404, "pending_unknown");
    if (!pending.can_identify) return fail(409, "identify_unsupported");
    return noContent();
  }),

  http.post(`${API}/satellites/approvals`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(400);
    const body = (await request.json()) as In<"ApprovalIn">;
    if (!/^\d{6}$/.test(body.code.replace(/\s/g, ""))) return fail(400, "invalid_code");
    const addition = body.addition_id ? db.additions.find((a) => a.id === body.addition_id) : undefined;
    if (body.addition_id && addition?.status !== "active") return fail(409, "addition_over");
    const pending = db.pairing.find((p) => p.pairing_id === body.pairing_id);
    // the mock accepts 424242 as the code every device shows
    if (!pending || body.code.replace(/\s/g, "") !== "424242") return fail(400, "pairing_refused");
    const allowed = body.capabilities ?? addition?.capabilities ?? null;
    const satellite = pair(pending, {
      name: addition?.name ?? null,
      room: addition?.room ?? null,
      capabilities: allowed,
    });
    if (addition) {
      addition.status = "completed";
      addition.device_id = satellite.id;
    }
    save();
    return json(satellite, { status: 201 });
  }),

  http.get(`${API}/satellites/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const satellite = db.satellites.find((x) => x.id === params.id);
    return satellite ? json(satellite) : notFound("satellite");
  }),

  http.post(`${API}/satellites/:id/identify`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const satellite = db.satellites.find((x) => x.id === params.id);
    if (!satellite) return fail(404, "satellite_unknown");
    if (!satellite.can_identify) return fail(409, "identify_unsupported");
    if (!satellite.connected) return fail(409, "satellite_offline");
    return noContent();
  }),

  http.post(`${API}/satellites/:id/update`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const satellite = db.satellites.find((x) => x.id === params.id);
    if (!satellite) return fail(404, "satellite_unknown");
    if (!satellite.can_update) return fail(409, "update_unsupported");
    if (!satellite.connected) return fail(409, "satellite_offline");
    const version = satellite.update?.state === "available" ? satellite.update.version : null;
    if (!version) return fail(409, "update_unavailable");
    satellite.update = { state: "installing", version, notes: satellite.update?.notes ?? null };
    save();
    // it installs, restarts and says hello again on the new version
    later(() => {
      satellite.software = { ...satellite.software, version };
      satellite.update = { state: "current", version: null, notes: null };
      save();
    }, UPDATE_MS);
    return json({ version } satisfies In<"UpdateRequestedOut">, { status: 202 });
  }),

  http.delete(`${API}/satellites/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    db.satellites = db.satellites.filter((s) => s.id !== params.id);
    save();
    return noContent();
  }),

  // -- watching and calling through satellites ------------------------------------------------
  http.get(`${API}/media/devices`, ({ request }) => {
    const refused = guard(request) ?? mediaRefused();
    if (refused) return refused;
    const devices = db.satellites.flatMap((satellite) => {
      const view = mayMedia(satellite, "view");
      const call = mayMedia(satellite, "call");
      if (!view && !call) return [];
      const off = cameraOff(satellite);
      return [
        {
          id: satellite.id,
          name: satellite.name,
          room: satellite.room,
          connected: satellite.connected === true,
          can_view: view && satellite.films && off === null,
          can_call: call && satellite.calls,
          off,
        } satisfies In<"MediaDeviceOut">,
      ];
    });
    return json({ available: true, devices } satisfies In<"MediaDevicesOut">);
  }),

  http.get(`${API}/media/ice`, ({ request }) => {
    const refused = guard(request) ?? mediaRefused();
    if (refused) return refused;
    // the mock's peer reaches nothing: no server to gather with
    return json({ servers: [], establish_s: 15 } satisfies In<"MediaIceOut">);
  }),

  http.post(`${API}/satellites/:id/media/sessions`, async ({ request, params }) => {
    const body = (await request.json()) as In<"MediaOfferIn">;
    const refused = guard(request) ?? mediaRefused(body.purpose);
    if (refused) return refused;
    const satellite = mediaDevice(String(params.id), body.purpose);
    if (satellite instanceof Response) return satellite;
    await delay(400);
    const id = newId("media");
    const video =
      body.purpose === "view" || (satellite.films && cameraOff(satellite) === null && mayMedia(satellite, "view"));
    sessions.set(id, { device: satellite.id, room: satellite.room, opened: Date.now() });
    const opening = body.purpose === "call" ? "Call through" : "Watching";
    journalize({
      type: "media.session.opened",
      title: `${opening} ${satellite.id} (room “${satellite.room}”)`,
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      room: satellite.room,
      links: { satellite: satellite.id },
    });
    return json({
      session_id: id,
      sdp: MOCK_ANSWER,
      type: "answer",
      video,
      audio: body.purpose === "call",
      max_s: body.purpose === "call" ? 30 * 60 : 10 * 60,
    } satisfies In<"MediaSessionOut">);
  }),

  http.delete(`${API}/media/sessions/:id`, ({ request, params }) => {
    const refused = guard(request) ?? mediaRefused();
    if (refused) return refused;
    const session = sessions.get(String(params.id));
    if (session) {
      sessions.delete(String(params.id));
      const seconds = Math.round((Date.now() - session.opened) / 1000);
      journalize({
        type: "media.session.closed",
        title: `${session.device}: session ended after ${seconds} s (closed)`,
        room: session.room,
        links: { satellite: session.device },
      });
    }
    return noContent();
  }),

  http.post(`${API}/satellites/:id/media/snapshot`, async ({ request, params }) => {
    const refused = guard(request) ?? mediaRefused("view");
    if (refused) return refused;
    const satellite = mediaDevice(String(params.id), "view");
    if (satellite instanceof Response) return satellite;
    await delay(600);
    // named as the server names it: the room and the moment, in UTC
    const name = `${satellite.room}-${new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-")}.jpg`;
    journalize({
      type: "media.snapshot.taken",
      title: `Picture taken by ${satellite.id} (room “${satellite.room}”)`,
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      room: satellite.room,
      links: { satellite: satellite.id },
      attachments: [
        { index: 0, kind: "image", media_type: "image/png", size: picture().length, name, transcript: null },
      ],
    });
    return new HttpResponse(picture(), {
      headers: { "Content-Type": "image/png", "Content-Disposition": disposition(name) },
    });
  }),

  // -- the household's wake word --------------------------------------------------------------
  http.get(`${API}/wake-word`, ({ request }) => manages(request) ?? json(db.wakeWord)),
  http.put(`${API}/wake-word`, async ({ request }) => {
    const refused = manages(request);
    if (refused) return refused;
    const body = (await request.json()) as In<"WakeWordIn">;
    const { model } = db.wakeWord;
    const { word, variants } = checkedWord(body.word, body.variants ?? []);
    db.wakeWord = {
      ...db.wakeWord,
      word,
      variants,
      sensitivity: body.sensitivity,
      model: model && sameWord(model.word, word) ? model : null,
    };
    for (const s of db.satellites) if (s.wake) s.wake.same_word = sameWord(s.wake.word, word);
    journalize({ type: "wake_word.set", title: `Wake word set to “${word}”` });
    save();
    return json(db.wakeWord);
  }),
  http.put(`${API}/wake-word/model`, async ({ request }) => {
    const refused = manages(request);
    if (refused) return refused;
    const format = new URL(request.url).searchParams.get("format") ?? "";
    const bytes = new Uint8Array(await request.arrayBuffer());
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    db.wakeWord.model = {
      format,
      sha256: Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join(""),
      size: bytes.length,
      word: db.wakeWord.word,
      added_at: new Date().toISOString(),
    };
    journalize({ type: "wake_word.model.added", title: `Wake word model added for “${db.wakeWord.word}” (${format})` });
    save();
    return json(db.wakeWord);
  }),
  http.delete(`${API}/wake-word/model`, ({ request }) => {
    const refused = manages(request);
    if (refused) return refused;
    if (!db.wakeWord.model) return fail(404, "wake_model_unknown");
    db.wakeWord.model = null;
    journalize({ type: "wake_word.model.removed", title: "Wake word model removed" });
    save();
    return json(db.wakeWord);
  }),

  http.put(`${API}/satellites/:id/answers`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    if (!scopes().includes("satellites.manage")) return fail(403, "forbidden");
    const satellite = db.satellites.find((x) => x.id === params.id);
    if (!satellite) return notFound("satellite");
    satellite.awaits_answers = ((await request.json()) as In<"AnswersIn">).awaits;
    journalize({
      type: "satellite.answers.set",
      title: `${satellite.id}: ${db.system.agent.name} waits for answers: ${satellite.awaits_answers ? "yes" : "no"}`,
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      links: { satellite: satellite.id },
    });
    save();
    return noContent();
  }),
  http.put(`${API}/satellites/:id/media/access`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    if (!scopes().includes("satellites.manage")) return fail(403, "forbidden");
    const satellite = db.satellites.find((x) => x.id === params.id);
    if (!satellite) return notFound("satellite");
    const body = (await request.json()) as In<"MediaAccessIn">;
    const privacy = { ...NO_RULE(), ...body.privacy };
    const named = [...(body.viewers ?? []), ...(body.callers ?? []), ...(privacy.home_people ?? [])];
    const unknown = named.find((p) => !db.people.some((x) => x.id === p));
    if (unknown) return fail(422, "person_unknown", { person: unknown });
    if (privacy.off_when_home && !db.home) return fail(409, "privacy_needs_presence");
    satellite.access = {
      viewers: [...(body.viewers ?? [])].sort().map(refOf),
      callers: [...(body.callers ?? [])].sort().map(refOf),
      camera: body.camera ?? true,
      privacy: {
        // days without repeats, Monday first, as the server keeps them
        quiet: privacy.quiet.map((q) => ({ ...q, days: dayValues.filter((d) => q.days.includes(d)) })),
        off_when_home: privacy.off_when_home,
        home_people: [...new Set(privacy.home_people)].sort().map(refOf),
      },
    };
    const { viewers, callers, camera } = satellite.access;
    journalize({
      type: "satellite.media.access.set",
      title: `${satellite.id}: ${viewers.length} may watch, ${callers.length} may call, camera ${camera ? "on" : "off"}`,
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      links: { satellite: satellite.id },
    });
    return json(satellite.access satisfies In<"MediaAccessOut">);
  }),

  // -- tasks, alerts, memories -----------------------------------------------------------------
  http.get(`${API}/tasks`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const archived = new URL(request.url).searchParams.get("archived") === "true";
    const order = { waiting: 0, working: 1, ready: 2, archived: 2 } as const;
    const tasks = reachableTasks()
      .filter((t) => (t.state === "archived") === archived)
      .sort((a, b) => order[a.state] - order[b.state] || b.last_activity.localeCompare(a.last_activity))
      .map(({ thread: _thread, notes: _notes, ...task }) => task);
    return json({ tasks } satisfies In<"TasksOut">);
  }),

  http.get(`${API}/tasks/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const task = reachableTask(params.id);
    return task ? json(task) : notFound("task");
  }),

  http.patch(`${API}/tasks/:id`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const task = reachableTask(params.id);
    if (!task) return notFound("task");
    const body = (await request.json()) as In<"TaskEditIn">;
    task.title = body.title.trim() || task.title;
    journalize({
      type: "task.renamed",
      title: `Task ${task.id.slice(2)} renamed: ${task.title}`,
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      links: { task: task.id },
    });
    return json({ task } satisfies In<"TaskChangedOut">);
  }),

  http.post(`${API}/tasks/:id/instructions`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const task = reachableTask(params.id);
    if (!task) return notFound("task");
    const person = signedIn()?.person;
    if (!person) return fail(403, "person_required");
    const { text } = (await request.json()) as In<"InstructionIn">;
    await delay(300);
    const working = task.thread.at(-1);
    if (working?.status === "running" && task.steers) {
      // the executor takes it into the turn that works
      working.steered.push({ instruction: text, by: person, at: new Date().toISOString() });
      journalize({
        type: "task.steered",
        title: `Task ${task.id.slice(2)} reoriented while it worked`,
        detail: text,
        people: [person],
        links: { task: task.id },
      });
      return json({ task, steered: true } satisfies In<"DirectedOut">);
    }
    // an executor that cannot take it in stops the turn that works, and starts the next with it
    stopWorking(task);
    task.thread.push({
      id: newId("u"),
      instruction: text,
      by: person,
      status: "running",
      started_at: new Date().toISOString(),
      ended_at: null,
      steps: [],
      result: null,
      question: null,
      error: null,
      files: [],
      delivered: null,
      steered: [],
    });
    reread(task, false);
    journalize({
      type: "task.turn.started",
      title: `Task ${task.id.slice(2)}: new instruction`,
      detail: text,
      people: [person],
      brand: task.executor,
      links: { task: task.id },
    });
    return json({ task, steered: false } satisfies In<"DirectedOut">);
  }),

  http.post(`${API}/tasks/:id/stop`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(300);
    const task = reachableTask(params.id);
    if (!task) return notFound("task");
    const stopped = stopWorking(task);
    return json({ task, confirmed: stopped } satisfies In<"StopOut">);
  }),

  http.post(`${API}/tasks/:id/archive`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const task = reachableTask(params.id);
    if (!task) return notFound("task");
    stopWorking(task);
    reread(task, true);
    journalize({
      type: "task.archived",
      title: `Task ${task.id.slice(2)} archived`,
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      links: { task: task.id },
    });
    return json({ task } satisfies In<"TaskChangedOut">);
  }),

  http.get(`${API}/tasks/:id/turns/:turn/files/:index`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const task = reachableTask(params.id);
    if (!task) return notFound("task");
    const found = task.thread.find((t) => t.id === params.turn)?.files.find((f) => f.index === Number(params.index));
    return found ? file(found.kind) : notFound("attachment");
  }),

  http.get(`${API}/alerts`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const kinds = [...new Set([...db.connectors.flatMap((c) => c.inbound), ...db.inbound])].sort();
    // as the server lists them: soonest due first, then those that wait for items, newest first
    const listed = [...db.alerts].sort(
      (a, b) =>
        Number(!a.next_due) - Number(!b.next_due) ||
        (a.next_due && b.next_due ? a.next_due.localeCompare(b.next_due) : b.created_at.localeCompare(a.created_at)),
    );
    return json({ alerts: listed, kinds } satisfies In<"AlertsOut">);
  }),

  http.get(`${API}/alerts/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const alert = db.alerts.find((a) => a.id === params.id);
    return alert ? json(alert) : notFound("alert");
  }),

  http.post(`${API}/alerts/:id/cancel`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    if (!db.alerts.some((a) => a.id === params.id)) return notFound("alert");
    db.alerts = db.alerts.filter((a) => a.id !== params.id);
    save();
    return noContent();
  }),

  // what Richie costs: the ledger, read as the server reads it
  http.get(`${API}/usage/summary`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json(usage.summary(calls(), new URL(request.url).searchParams, ownUsage()) satisfies In<"SummaryOut">);
  }),

  http.get(`${API}/usage/series`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { query, span, kept } = reading(request);
    const by = (query.get("by") || null) as In<"Dimension"> | null;
    return json({ span, by, points: usage.series(kept, span.every, by) } satisfies In<"SeriesOut">);
  }),

  http.get(`${API}/usage/groups`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { query, kept } = reading(request);
    const by = (query.get("by") ?? "consumer") as In<"Dimension">;
    return json({ by, groups: usage.groups(kept, by) } satisfies In<"GroupsOut">);
  }),

  http.get(`${API}/usage/rhythm`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json({ beats: usage.rhythm(reading(request).kept) } satisfies In<"RhythmOut">);
  }),

  http.get(`${API}/usage/calls`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { query, kept } = reading(request);
    const before = Number(query.get("before")) || Number.POSITIVE_INFINITY;
    const limit = Number(query.get("limit")) || 50;
    const page = kept
      .filter((c) => c.position < before)
      .reverse()
      .slice(0, limit);
    const next = page.length === limit ? (page.at(-1)?.position ?? null) : null;
    return json({ calls: page, next_before: next } satisfies In<"CallsOut">);
  }),

  http.get(`${API}/usage/prices`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json(usage.PRICES satisfies In<"PricesOut">);
  }),

  http.get(`${API}/messages`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json(db.messages satisfies In<"MessagesOut">);
  }),

  http.get(`${API}/confirmations`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json(db.confirmations satisfies In<"ConfirmationOut">[]);
  }),

  http.post(`${API}/confirmations/:id/answer`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const found = db.confirmations.find((c) => c.id === params.id && c.yours);
    if (!found) return notFound("confirmation");
    const { approved } = (await request.json()) as In<"AnswerIn">;
    db.confirmations = db.confirmations.filter((c) => c.id !== found.id);
    save();
    return json({ approved, result: approved ? "done" : null } satisfies In<"AnsweredOut">);
  }),

  http.get(`${API}/home`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json(db.home);
  }),

  http.get(`${API}/memories`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(150);
    const query = new URL(request.url).searchParams;
    const q = query.get("q")?.toLowerCase().trim();
    const about = query.get("about");
    const within = query
      .get("place")
      ?.trim()
      .replace(/^\/+|\/+$/g, "");
    if (within && !oneOf(shelfValues, within.split("/")[0])) return fail(400, "unknown_place");
    const holds = (m: In<"MemoryOut">) => {
      const path = shown(m.place.path);
      return !within || path === within || (!within.includes("/") && m.place.shelf === within);
    };
    return json(
      db.memories.filter(
        (m) =>
          (!q || m.text.toLowerCase().includes(q)) &&
          (!about || !m.place.person || m.place.person.id === about) &&
          holds(m),
      ),
    );
  }),

  http.get(`${API}/memories/retired`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    return json(db.retired);
  }),

  http.post(`${API}/memories/:id/move`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(200);
    const memory = db.memories.find((m) => m.id === params.id);
    if (!memory) return notFound("memory");
    if (!memory.editable) return fail(403, "memory_shared");
    const { place } = (await request.json()) as In<"MoveIn">;
    const filed = placeOf(place);
    if (!filed) return fail(400, "unknown_place");
    memory.place = filed;
    memory.updated_at = new Date().toISOString();
    journalizeMemory("memory.moved", memory.id, `Memory moved to ${whereOf(filed)}`);
    return json(memory);
  }),

  http.patch(`${API}/memories/:id`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    await delay(200);
    const memory = db.memories.find((m) => m.id === params.id);
    if (!memory) return notFound("memory");
    const { text } = (await request.json()) as In<"CorrectionIn">;
    if (!text.trim()) return fail(400, "empty_memory");
    memory.text = text.trim();
    memory.updated_at = new Date().toISOString();
    journalizeMemory("memory.corrected", memory.id, "Memory corrected");
    return json(memory);
  }),

  http.delete(`${API}/memories/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const forgotten = db.memories.find((m) => m.id === params.id);
    if (!forgotten) return notFound("memory");
    if (!forgotten.editable) return fail(403, "memory_shared");
    db.memories = db.memories.filter((m) => m.id !== forgotten.id);
    journalizeMemory("memory.forgotten", forgotten.id, "Memory forgotten");
    return noContent();
  }),
  // -- the agent --------------------------------------------------------------------------------
  http.get(`${API}/agent/activity`, ({ request }) => guard(request) ?? HttpResponse.json(activityOut())),

  http.get(`${API}/agent/initiative`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const hours = quietOf();
    const soon = new Date(Date.now() + 25 * 60_000).toISOString();
    return HttpResponse.json({
      quiet_hours: hours,
      do_not_disturb: db.doNotDisturb.map((d) => ({ ...d, liftable: lifts(d) })),
      upcoming: [
        {
          delivery: "alert:a-2b77",
          person: refOf("mathis"),
          spoken_on: "voice:bureau",
          written_on: "telegram:mathis",
          due_at: soon,
        },
      ],
    } satisfies In<"InitiativeOut">);
  }),

  http.post(`${API}/agent/do-not-disturb/:id/end`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const ended = db.doNotDisturb.find((d) => d.id === params.id);
    if (!ended) return fail(404, "do_not_disturb_unknown");
    if (!lifts(ended)) return fail(403, "forbidden");
    db.doNotDisturb = db.doNotDisturb.filter((d) => d !== ended);
    journalize({
      type: "initiative.do_not_disturb.ended",
      title: "Do not disturb ended",
      people: signedIn()?.person ? [signedIn()?.person as In<"PersonRef">] : [],
      links: {},
    });
    save();
    return noContent();
  }),

  // -- configuration ----------------------------------------------------------------------------
  http.get("/health", () => (restarting() ? HttpResponse.error() : HttpResponse.json({ status: "ok" }))),

  http.post(`${API}/system/restart`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const body = (await request.json()) as In<"RestartIn">;
    if (!body.confirm) return fail(400, "restart_unconfirmed");
    // what a restart applies: the file as written; nothing is pending any more
    const doc = db.config.document;
    const name = (doc.persona as { name?: string } | undefined)?.name;
    if (name) db.system.agent.name = name;
    db.system.components = componentsOf(doc, db);
    db.inbound = brought(doc);
    db.connectors = connectorsOf(doc);
    const keys = new Map(db.executors.executors.map((e) => [e.name, e.key]));
    db.executors = executorsOf(doc);
    for (const executor of db.executors.executors) executor.key = keys.get(executor.name) ?? null;
    db.config.restart_required = false;
    db.config.pending_changes = [];
    save();
    downUntil = Date.now() + RESTART_MS;
    db.signedIn = null; // sessions live in the process's memory: everyone signs in again
    return json({ restarting: true } satisfies In<"RestartOut">, { status: 202 });
  }),

  http.get(`${API}/config/schema`, ({ request }) => guard(request) ?? HttpResponse.json(config.SCHEMAS[lang])),

  http.get(
    `${API}/config`,
    ({ request }) =>
      guard(request) ??
      HttpResponse.json({
        document: config.masked(db.config.document),
        path: db.config.path,
        restart_required: db.config.restart_required,
        pending_changes: db.config.pending_changes,
      } satisfies In<"ConfigOut">),
  ),

  http.post(`${API}/config/preview`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { document } = (await request.json()) as In<"DocumentIn">;
    await delay(150);
    const { doc, pending } = config.prepared(document, db.config.document);
    const problems = config.problems(db.config, doc, pending, lang);
    return HttpResponse.json({
      valid: !problems.length,
      problems,
      diff: config.diff(db.config.document, doc, pending),
    } satisfies In<"PreviewOut">);
  }),

  http.put(`${API}/config`, async ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { document } = (await request.json()) as In<"DocumentIn">;
    await delay(300);
    return writeConfig(document);
  }),

  http.get(
    `${API}/config/history`,
    ({ request }) =>
      guard(request) ??
      HttpResponse.json(
        db.config.history.map((h) => ({
          id: h.id,
          at: h.at,
          size: JSON.stringify(h.document).length,
        })) satisfies In<"HistoryEntryOut">[],
      ),
  ),

  http.get(`${API}/config/history/:id`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const entry = db.config.history.find((h) => h.id === params.id);
    if (!entry) return fail(404, "config_history_unknown");
    return HttpResponse.json({
      id: entry.id,
      at: entry.at,
      document: config.masked(entry.document),
    } satisfies In<"HistoryDocumentOut">);
  }),

  http.post(`${API}/config/history/:id/restore`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const entry = db.config.history.find((h) => h.id === params.id);
    if (!entry) return fail(404, "config_history_unknown");
    await delay(300);
    return writeConfig(config.masked(entry.document));
  }),

  http.get(`${API}/config/secrets`, ({ request }) => {
    const refused = guard(request);
    if (refused) return refused;
    const used = config.usedSecrets(db.config.document);
    const names = [...new Set([...Object.keys(db.config.vault), ...Object.keys(used)])].sort();
    return HttpResponse.json(names.map(secretOut) satisfies In<"SecretOut">[]);
  }),

  http.get(`${API}/config/secrets/:name`, ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    return HttpResponse.json(secretOut(String(params.name)) satisfies In<"SecretOut">);
  }),

  http.put(`${API}/config/secrets/:name`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const { value } = (await request.json()) as In<"SecretIn">;
    await delay(200);
    if (!value) return fail(422, "invalid_request", { fields: "value" });
    db.config.vault[String(params.name)] = { value, at: new Date().toISOString() };
    save();
    return HttpResponse.json(secretOut(String(params.name)) satisfies In<"SecretOut">);
  }),

  http.delete(`${API}/config/secrets/:name`, async ({ request, params }) => {
    const refused = guard(request);
    if (refused) return refused;
    const name = String(params.name);
    const used = config.usedSecrets(db.config.document)[name] ?? [];
    const force = new URL(request.url).searchParams.get("force") === "true";
    if (used.length && !force) return fail(409, "secret_in_use", { paths: used.join(", ") });
    if (!(name in db.config.vault)) return fail(404, "secret_unknown");
    delete db.config.vault[name];
    save();
    return noContent();
  }),
];

/** The service's own refusal, worded by the connector in the reader's language: `service_refused`. */
const refusedBy = (id: string, args: Record<string, string>) =>
  fail(502, "service_refused", { reason: render(lang, { id, args }) });

/**
 * A server found by its address, as the mock imagines it: one on the local network needs nothing and connects at
 * once; GitHub and Asana register no client, so they need one typed; the others send the browser to consent.
 */
function discovered(connector: In<"ConnectorOut">, body: In<"AuthorizationIn">) {
  const values = Object.fromEntries(Object.entries(body.values ?? {}).map(([k, v]) => [k, v.trim()]));
  if (!values.url) return fail(400, "fields_missing", { fields: connector.fields[0]?.label ?? "url" });
  let host: string;
  try {
    host = new URL(values.url).host;
  } catch {
    return refusedBy("connector-mcp-not-an-address", { url: values.url });
  }
  // a server that turns the credentials down, as the connector words it (`ProviderError.reason`)
  if (host.includes("invalid")) return refusedBy("mcp-refused", { server: host });
  const preset = connector.presets.find((p) => new URL(p.values.url ?? "").host === host);
  const local = /^(localhost|127\.|192\.168\.|10\.)/.test(host) || preset?.name === "Hugging Face";
  const ownClient = preset?.name === "GitHub" || preset?.name === "Asana";
  if (!local && !values.token && ownClient && !values.client_id) return fail(400, "client_required");
  const who = body.person ?? "household";
  const connection = plug(connector.kind, body.person ?? null, body.replaces ?? null, { account: `${who}@${host}` });
  connection.brand = preset?.brand ?? connector.brand;
  save();
  if (local || values.token) {
    return json({ authorize_url: null, connection: connectionDetail(connection) } satisfies In<"AuthorizationOut">);
  }
  return json({
    authorize_url: `/connections/${connection.id}?connected=1`,
    connection: null,
  } satisfies In<"AuthorizationOut">);
}

/** A new connection (replacing a broken one when asked), journaled as the server does. */
function plug(
  kind: string,
  person: string | null,
  replaces: string | null,
  values: Record<string, string>,
): In<"ConnectionOut"> {
  const connector = db.connectors.find((c) => c.kind === kind);
  const replaced = db.connections.find((c) => c.id === replaces);
  const connection: In<"ConnectionOut"> = {
    id: newId("c"),
    kind,
    title: connector?.title ?? kind,
    account:
      values.account ||
      values.username ||
      values.name ||
      (connector?.auth === "oauth2"
        ? `${person ?? "household"}@${kind === "microsoft" ? "outlook.com" : "gmail.com"}`
        : (connector?.title ?? kind)),
    owner: person ? refOf(person) : null,
    status: "connected",
    status_reason: null,
    confirm_writes: replaced?.confirm_writes ?? true,
    disabled_tools: [],
    created_at: new Date().toISOString(),
    brand: connector?.brand ?? null,
    last_used_at: null,
    calls_today: 0,
    alerts: 0,
  };
  db.connections.push(connection);
  db.tools[connection.id] = replaced ? (db.tools[replaced.id] ?? []) : toolsOf(kind);
  for (const c of db.connections) db.services[c.id] = servicesOf(c, db.connections);
  if (replaced) db.connections = db.connections.filter((c) => c.id !== replaced.id);
  journalize({
    type: "connection.created",
    title: `Account ${connection.account} connected (${connection.title})`,
    people: connection.owner ? [connection.owner] : [],
    links: { connection: connection.id },
    brand: connection.brand,
  });
  save();
  return connection;
}

/**
 * The live stream: how things stand, what the thread says as it happens, and one line from `LIVE` every nine seconds.
 * Built on demand because msw refuses to create an SSE handler where there is no EventSource (Node); tests drive a
 * fake stream instead, which hears the thread through `onLive`.
 */
export function liveStream() {
  return sse(`${API}/live`, ({ client, request }) => {
    const send = (event: LiveEvent) => client.send({ data: JSON.stringify(event) });
    send({ type: "hello", stream: `page-${Math.random().toString(16).slice(2)}`, resumed: false });
    send({ type: "activity", activity: activityOut() });
    send(typingOf());
    send({ type: "read", unread: unreadOf() });
    const leave = onLive(send);
    let turn = 0;
    const timer = setInterval(() => {
      const next = LIVE[turn++ % LIVE.length];
      if (next) send({ type: "item", item: itemOut(journalize(next)) });
    }, 9_000);
    request.signal.addEventListener("abort", () => {
      clearInterval(timer);
      leave();
    });
  });
}

function secretOut(name: string): In<"SecretOut"> {
  const kept = db.config.vault[name];
  return {
    name,
    set: Boolean(kept),
    preview: kept ? config.preview(kept.value) : null,
    used_by: config.usedSecrets(db.config.document)[name] ?? [],
  };
}

/** Validated as Nestor does; the previous file goes to the history; a person restarts later. */
function writeConfig(document: In<"DocumentIn">["document"]) {
  const { doc, pending } = config.prepared(document, db.config.document);
  const problems = config.problems(db.config, doc, pending, lang);
  if (problems.length) {
    const args = { count: problems.length };
    const message = errorText(lang, "error-config-invalid", args);
    return HttpResponse.json(
      {
        error: { code: "config_invalid", message_id: "error-config-invalid", args, message, problems },
      } satisfies In<"ErrorOut">,
      { status: 422 },
    );
  }
  const diff = config.diff(db.config.document, doc, pending);
  const now = new Date();
  const stamp = `${now
    .toISOString()
    .replace(/[-:]/g, "")
    .replace(/\.(\d{3})Z$/, "$1")}000Z`;
  db.config.history.unshift({ id: stamp, at: now.toISOString(), document: db.config.document });
  for (const [name, value] of Object.entries(pending)) db.config.vault[name] = { value, at: now.toISOString() };
  db.config.document = doc;
  db.config.pending_changes = [...new Set([...db.config.pending_changes, ...config.changedPaths(diff)])].sort();
  db.config.restart_required = true;
  save();
  return HttpResponse.json({
    diff,
    restart_required: true,
    pending_changes: db.config.pending_changes,
  } satisfies In<"WrittenOut">);
}

/** The quiet hours of the mock file, as `GET /agent/initiative` tells them. */
function quietOf(): In<"QuietHoursOut"> | null {
  const text = (db.config.document.initiative as { quiet_hours?: unknown } | undefined)?.quiet_hours;
  const m = typeof text === "string" ? text.match(/^(\d{1,2}:\d{2})-(\d{1,2}:\d{2})$/) : null;
  if (!m?.[1] || !m[2]) return null;
  const [start, end] = [m[1], m[2]];
  const minute = (t: string) => Number(t.split(":")[0]) * 60 + Number(t.split(":")[1]);
  const now = new Date();
  const at = now.getHours() * 60 + now.getMinutes();
  const [from, to] = [minute(start), minute(end)];
  const active = from <= to ? at >= from && at < to : at >= from || at < to;
  return { start, end, timezone: "UTC", active };
}

/** What the agent is doing, from the mock state: working while a task runs, asleep in the quiet hours. */
export function activityOut(): In<"AgentActivityOut"> {
  const tasks = db.tasks.filter((t) => t.state === "working").length;
  const quiet = quietOf()?.active ?? false;
  return {
    state: tasks ? "working" : quiet ? "sleeping" : "idle",
    since: new Date(Date.now() - 12 * 60_000).toISOString(),
    replies: 0,
    tasks,
    listening_rooms: [],
    quiet,
  };
}

/** Seconds after an addition starts when its device turns up, in this mock (none on a real server). */
export const DEVICE_TURNS_UP_S = 4;

/**
 * What happens on the household's network while an addition waits: a device given the enrollment
 * code presents it, or a device turns up asking to be paired with its code.
 */
function advance(now = Date.now()): void {
  for (const a of db.additions) {
    if (a.status !== "active") continue;
    if (Date.parse(a.expires_at) <= now) {
      a.status = "expired";
      continue;
    }
    if (now - Date.parse(a.created_at) < DEVICE_TURNS_UP_S * 1000) continue;
    if (a.code) {
      const satellite = pair(arriving(newId("pair"), a.room), a);
      a.status = "completed";
      a.device_id = satellite.id;
    } else if (!db.pairing.some((p) => p.pairing_id === `pair-for-${a.id}`)) {
      db.pairing.push(arriving(`pair-for-${a.id}`, a.room));
    }
  }
  save();
}

/** Pairs a pending device, with what an addition decided. */
function pair(
  pending: MockPending,
  choice: { name: string | null; room: string | null; capabilities: string[] | null },
): In<"SatelliteOut"> {
  const approver = signedIn();
  const capabilities = choice.capabilities
    ? pending.capabilities.filter((c) => choice.capabilities?.includes(c.name))
    : pending.capabilities;
  const has = (name: string) => capabilities.some((c) => c.name === name);
  const satellite: In<"SatelliteOut"> = {
    id: pending.device.id,
    name: choice.name,
    can_identify: pending.can_identify,
    model: pending.device.model,
    room: choice.room ?? pending.device.room,
    capabilities,
    films: has("video.capture"),
    calls: has("audio.capture") && has("audio.playback"),
    paired_at: new Date().toISOString(),
    approved_by: approver?.person ?? null,
    connected: true,
    last_seen_at: new Date().toISOString(),
    brand: pending.device.brand,
    software: pending.software,
    protocol: PROTOCOL,
    can_update: pending.capabilities.some((c) => c.name === "device.update"),
    update: null,
    tools: [], // until it connects and says which
    access: { viewers: [], callers: [], camera: true, privacy: NO_RULE() },
    awaits_answers: true,
    wake: null, // until it says how it listens
  };
  db.pairing = db.pairing.filter((p) => p.pairing_id !== pending.pairing_id);
  db.satellites = [...db.satellites.filter((s) => s.id !== satellite.id), satellite];
  return satellite;
}

function additionOut(a: MockAddition): In<"AdditionOut"> {
  const method = METHODS.find((m) => m.id === a.method) ?? (METHODS[0] as (typeof METHODS)[number]);
  const candidates =
    a.status === "active" && !a.code
      ? db.pairing.filter((p) => p.pairing_id === `pair-for-${a.id}`).map((p) => p.pairing_id)
      : [];
  const stage =
    a.status === "completed"
      ? "paired"
      : a.status === "cancelled"
        ? "cancelled"
        : a.status === "expired"
          ? "expired"
          : candidates.length
            ? "device_seen"
            : "waiting";
  const creator = db.accounts.find((x) => x.id === db.signedIn);
  return {
    id: a.id,
    method,
    stage,
    name: a.name,
    room: a.room,
    capabilities: a.capabilities ? a.capabilities.map((name) => ({ name, label: name })) : null,
    candidates,
    device_id: a.device_id,
    created_by: creator?.person ?? null,
    created_at: a.created_at,
    expires_at: a.expires_at,
    expires_in_s: a.status === "active" ? Math.max(0, Math.round((Date.parse(a.expires_at) - Date.now()) / 1000)) : 0,
  };
}

/** Eight symbols of Crockford's base32 (no I, L, O, U). */
function enrollmentCode(): string {
  const alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
  return Array.from({ length: 8 }, () => alphabet[Math.floor(Math.random() * alphabet.length)]).join("");
}
