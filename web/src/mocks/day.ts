/**
 * A day of Richie at the Martin's, as the journal records it: linked events that the admin turns
 * into threads (a conversation and its tool calls) and chains (an alert rang → announced →
 * followed up; a task started → progressing → delivered). Times are minutes before "now". Written
 * in English, the French of each text beside it (`fr`).
 */
import type { JournalEvent, JournalItem } from "@/api";
import {
  BEDROOM,
  CLAIM,
  CLAIM_FILES,
  CLAIM_NOTE,
  CLAIM_QUESTION,
  CLAIM_STEPS,
  CLAIM_TITLE,
  DEPENDENCIES,
  DEPENDENCIES_FILES,
  DEPENDENCIES_RESULT,
  DEPENDENCIES_TITLE,
  ENERGY,
  ENERGY_BILLS,
  ENERGY_FILES,
  ENERGY_FOLLOW_UP,
  ENERGY_NOTES,
  ENERGY_OFF_PEAK,
  ENERGY_OFF_PEAK_FILES,
  ENERGY_OFF_PEAK_STEP,
  ENERGY_RESULT,
  ENERGY_STEPS,
  ENERGY_TITLE,
  GYM_ERROR,
  HANDBALL,
  KITCHEN,
  LIVING_ROOM,
  OFFICE,
  ref,
  SCHOOL_TRIP,
  SCHOOL_TRIP_ALERT,
  SHOPPING,
  SHOPPING_STEER,
  SHOPPING_STEP,
  SHOPPING_TITLE,
} from "./fixtures";
import { fr } from "./french";
import { type Draft as ItemDraft, toItem } from "./messages";

interface Draft extends ItemDraft {
  ago: number; // minutes before now
  cause?: string | null; // the id of the event that led to this one
  record?: Record<string, unknown>;
}

const VOICE = "voice";

/** A voice message, transcribed: its words are also the turn's. */
const voiceNote = (transcript: string): JournalItem["attachments"][number] => ({
  index: 0,
  kind: "voice",
  media_type: "audio/ogg",
  size: 21_300,
  name: null,
  transcript,
});

/** The files of a turn, as its journal line carries them (indexed within the line). */
const made = (files: typeof ENERGY_FILES): JournalItem["attachments"] =>
  files.map((f, index) => ({
    index,
    kind: f.kind,
    media_type: f.media_type,
    size: f.size,
    name: f.name,
    transcript: null,
  }));

export function day(now = Date.now()): JournalEvent[] {
  let seq = 0;
  const events: JournalEvent[] = [];
  const causes = new Map<string, string>(); // event id → the id of its cause
  const at = (ago: number) => new Date(now - ago * 60_000).toISOString();

  function ev({ ago, cause, record, ...draft }: Draft): string {
    const id = `e-${String(++seq).padStart(4, "0")}`;
    const item = toItem(
      { ...draft, reason: draft.reason && draft.reason !== "model_slow" ? draft.reason : undefined },
      { position: 0, id, at: at(ago) },
    );
    if (cause) causes.set(id, cause);
    events.push({
      item,
      record: {
        type: draft.type,
        version: 1,
        at: item.at,
        ...(record ?? {}),
        ...Object.fromEntries(Object.entries(draft.links ?? {}).map(([k, v]) => [`${k}_id`, v])),
      },
    });
    return id;
  }

  // -- earlier days: a quieter background, single events ------------------------------------------
  const odileSaid = fr(
    "Hello Richie, remind Léa I'm coming on Sunday.",
    "Bonjour Richie, rappelle à Léa que je viens dimanche.",
  );
  const BACKGROUND: Omit<Draft, "ago">[] = [
    {
      type: "presence.changed",
      title: `Mathis is in the ${KITCHEN}`,
      people: [ref("mathis")],
      room: KITCHEN,
      record: { person: "mathis", home: true, room: KITCHEN },
    },
    {
      type: "observation.person.detected",
      title: `1 person seen by reachy-living-room (room “${LIVING_ROOM}”)`,
      detail: fr("Confidence: 91%", "Confiance : 91 %"),
      room: LIVING_ROOM,
      links: { satellite: "reachy-living-room" },
      record: { count: 1, confidence: 0.91 },
    },
    {
      type: "conversation.turn.user",
      title: "Odile said",
      detail: odileSaid,
      people: [ref("odile")],
      channels: ["telegram"],
      links: { session: "s-odile" },
      attachments: [voiceNote(odileSaid)],
      record: { text: odileSaid },
    },
    {
      type: "conversation.turn.assistant",
      title: "Richie answered",
      detail: fr("Got it, I'll tell her tonight.", "Bien reçu, je lui dirai ce soir."),
      channels: ["telegram"],
      links: { session: "s-odile" },
    },
    {
      type: "satellite.woke",
      title: `pi-bedroom heard its wake word (room “${BEDROOM}”)`,
      detail: fr("“hey jarvis”, confidence 71%", "« hey jarvis », confiance 71 %"),
      room: BEDROOM,
      links: { satellite: "pi-bedroom" },
    },
    {
      type: "satellite.slept",
      title: `pi-bedroom stopped listening (room “${BEDROOM}”): nothing was said to the assistant`,
      room: BEDROOM,
      links: { satellite: "pi-bedroom" },
    },
    {
      type: "presence.changed",
      title: `Jules is in the ${BEDROOM}`,
      people: [ref("jules")],
      room: BEDROOM,
    },
    {
      type: "agent.tool.called",
      title: "Tool ha_get_state called",
      detail: '{"entity_id": "sensor.living_room_temperature"}',
      tool: "ha_get_state",
      brand: "home-assistant",
      links: { call: "c-bg", connection: "c-mcp-ha" },
    },
    {
      type: "agent.tool.completed",
      title: "Tool ha_get_state finished in 0.3 s",
      detail: fr("19.5 °C", "19,5 °C"),
      tool: "ha_get_state",
      brand: "home-assistant",
      outcome: { ok: true, duration_s: 0.3 },
      links: { call: "c-bg", connection: "c-mcp-ha" },
    },
  ];
  for (let i = 0; i < 96; i++) {
    const base = BACKGROUND[i % BACKGROUND.length] as Omit<Draft, "ago">;
    const ago = 60 * 26 + i * 37;
    const links = { ...base.links };
    if (links.session) links.session = `${links.session}-${Math.floor(i / BACKGROUND.length)}`;
    if (links.call) links.call = `${links.call}-${Math.floor(i / BACKGROUND.length)}`;
    ev({ ...base, ago, links });
  }

  // -- yesterday: an alert is born, a task fails ---------------------------------------------------
  const born = ev({
    ago: 60 * 28,
    type: "conversation.turn.user",
    title: "Léa said",
    detail: fr(
      "Tell me as soon as the school replies about the trip.",
      "Dis-moi dès que l'école répond pour la sortie.",
    ),
    people: [ref("lea")],
    channels: ["telegram"],
    links: { session: "s-hier", turn: "t-hier" },
  });
  ev({
    ago: 60 * 28 - 0.2,
    type: "alert.created",
    title: `Alert set on mail: ${SCHOOL_TRIP_ALERT}`,
    detail: SCHOOL_TRIP,
    people: [ref("lea")],
    channels: ["telegram"],
    links: { session: "s-hier", turn: "t-hier", alert: "a-9d41" },
    cause: born,
  });
  ev({
    ago: 60 * 28 - 0.3,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "I'm watching your inbox: I'll tell you as soon as they reply.",
      "Je surveille ta boîte : je te préviens dès qu'ils répondent.",
    ),
    channels: ["telegram"],
    links: { session: "s-hier", turn: "t-hier" },
  });
  ev({
    ago: 60 * 26 - 9,
    type: "task.turn.ended",
    title: "Task a04f12 failed (9 min)",
    detail: GYM_ERROR,
    tone: "warning",
    brand: "hermes",
    outcome: { ok: false, duration_s: 540 },
    links: { task: "t-a04f12" },
  });

  // -- this morning -------------------------------------------------------------------------------
  ev({
    ago: 412,
    type: "presence.changed",
    title: `Mathis is in the ${KITCHEN}`,
    people: [ref("mathis")],
    room: KITCHEN,
    record: { person: "mathis", home: true, room: KITCHEN },
  });
  ev({
    ago: 405,
    type: "presence.changed",
    title: `Léa is in the ${LIVING_ROOM}`,
    people: [ref("lea")],
    room: LIVING_ROOM,
  });

  // a voice exchange in the living room, with a tool call
  const s1 = { session: "s-matin" };
  const today = fr("Richie, what do I have today?", "Richie, qu'est-ce que j'ai aujourd'hui ?");
  const u1 = ev({
    ago: 398,
    type: "conversation.turn.user",
    title: "Léa said",
    detail: today,
    people: [ref("lea")],
    channels: [VOICE],
    room: LIVING_ROOM,
    links: { ...s1, turn: "u-1", satellite: "reachy-living-room" },
    record: { text: today, speaker: "lea", speaker_confidence: 0.88 },
  });
  ev({
    ago: 397.9,
    type: "agent.tool.called",
    title: "Tool google_calendar_events called",
    detail: '{"day": "today", "calendar": "lea"}',
    tool: "google_calendar_events",
    brand: "google",
    people: [ref("lea")],
    channels: [VOICE],
    links: { ...s1, turn: "u-1", call: "k-1", connection: "c-google-lea" },
    cause: u1,
  });
  ev({
    ago: 397.8,
    type: "agent.tool.completed",
    title: "Tool google_calendar_events finished in 0.7 s",
    detail: fr("2 events: “Team meeting” 10:00, “Yoga” 19:00", "2 événements : « Point équipe » 10:00, « Yoga » 19:00"),
    tool: "google_calendar_events",
    brand: "google",
    outcome: { ok: true, duration_s: 0.7 },
    links: { ...s1, turn: "u-1", call: "k-1", connection: "c-google-lea" },
  });
  ev({
    ago: 397.7,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "A team meeting at 10, then your yoga at 7 pm. Nothing else.",
      "Un point d'équipe à 10 h, puis ton yoga à 19 h. Rien d'autre.",
    ),
    channels: [VOICE],
    room: LIVING_ROOM,
    links: { ...s1, turn: "u-1" },
    record: { latency_ms: 1180, model: "anthropic/claude-sonnet-4.6" },
  });

  // Mathis asks on Telegram for a long task: a thread and a chain at once
  const s2 = { session: "s-elec" };
  const u2 = ev({
    ago: 352,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr(
      "Can you compare the green electricity offers? Go by my last bills.",
      "Tu peux comparer les offres d'électricité verte ? Base-toi sur mes dernières factures.",
    ),
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { ...s2, turn: "u-2" },
    attachments: [
      { index: 0, kind: "image", media_type: "image/png", size: 668, name: null, transcript: null },
      {
        index: 1,
        kind: "file",
        media_type: "application/pdf",
        size: 182_400,
        name: fr("bill-october.pdf", "facture-octobre.pdf"),
        transcript: null,
      },
    ],
  });
  ev({
    ago: 351.9,
    type: "agent.tool.called",
    title: "Tool google_mail_search called",
    detail: '{"query": "electricity bill", "limit": 2}',
    tool: "google_mail_search",
    brand: "google",
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { ...s2, turn: "u-2", call: "k-2", connection: "c-gmail-mathis" },
    cause: u2,
  });
  ev({
    ago: 351.8,
    type: "agent.tool.completed",
    title: "Tool google_mail_search finished in 0.8 s",
    detail: fr(
      "2 emails: “Your September bill”, “Your August bill”.",
      "2 courriels : « Votre facture de septembre », « Votre facture d'août ».",
    ),
    tool: "google_mail_search",
    brand: "google",
    outcome: { ok: true, duration_s: 0.8 },
    links: { ...s2, turn: "u-2", call: "k-2", connection: "c-gmail-mathis" },
  });
  const created = ev({
    ago: 351.6,
    type: "task.created",
    title: `Task 3f2a1c opened with hermes: ${ENERGY_TITLE}`,
    detail: ENERGY,
    people: [ref("mathis")],
    channels: ["telegram"],
    brand: "hermes",
    attachments: made(ENERGY_BILLS),
    links: { ...s2, turn: "u-2", task: "t-3f2a1c" },
    cause: u2,
  });
  ev({
    ago: 351.5,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "On it: I'll let you know as soon as I have the figures.",
      "C'est parti : je te préviens dès que j'ai les chiffres.",
    ),
    channels: ["telegram"],
    links: { ...s2, turn: "u-2" },
  });
  ev({
    ago: 340,
    type: "task.turn.step",
    title: "Task 3f2a1c: new step",
    detail: ENERGY_STEPS[0],
    brand: "hermes",
    links: { task: "t-3f2a1c" },
    cause: created,
  });
  ev({
    ago: 318,
    type: "task.turn.step",
    title: "Task 3f2a1c: new step",
    detail: ENERGY_STEPS[1],
    brand: "hermes",
    links: { task: "t-3f2a1c" },
  });
  for (const [i, note] of ENERGY_NOTES.entries())
    ev({
      ago: 300 - i,
      type: "task.noted",
      title: "Task 3f2a1c: a note kept",
      detail: note,
      brand: "hermes",
      links: { task: "t-3f2a1c" },
    });
  ev({
    ago: 290,
    type: "task.turn.step",
    title: "Task 3f2a1c: new step",
    detail: ENERGY_STEPS[2],
    brand: "hermes",
    links: { task: "t-3f2a1c" },
  });
  const ended = ev({
    ago: 251,
    type: "task.turn.ended",
    title: "Task 3f2a1c came back (1 h 41)",
    detail: ENERGY_RESULT,
    brand: "hermes",
    outcome: { ok: true, duration_s: 6060 },
    attachments: made(ENERGY_FILES),
    links: { task: "t-3f2a1c" },
  });
  ev({
    ago: 250.6,
    type: "initiative.considered",
    title: "Decided to speak to Mathis: task 3f2a1c completed",
    reason: `Mathis is in the ${OFFICE}`,
    detail: fr("Planned: aloud on voice (office)", "Prévu : à voix haute sur voice (bureau)"),
    people: [ref("mathis")],
    channels: [VOICE],
    room: OFFICE,
    tone: "decision",
    links: { task: "t-3f2a1c", delivery: "d-1" },
    cause: ended,
    record: {
      about: { source: "task", id: "t-3f2a1c", status: "completed", part: "u-3f2a-1" },
      policy: "presence",
      spoken: "voice:office",
      written: null,
    },
  });
  ev({
    ago: 250.4,
    type: "initiative.delivered",
    title: "Message passed on: task 3f2a1c",
    detail: fr(
      "“Mathis, I've finished the comparison: the second offer is the cheapest.”",
      "« Mathis, j'ai fini la comparaison : la deuxième offre est la moins chère. »",
    ),
    people: [ref("mathis")],
    channels: [VOICE],
    room: OFFICE,
    links: { task: "t-3f2a1c", delivery: "d-1", satellite: "reachy-office" },
  });
  ev({
    ago: 250.39,
    type: "task.turn.delivered",
    title: "What task 3f2a1c came back with was passed on",
    people: [ref("mathis")],
    channels: [VOICE],
    room: OFFICE,
    links: { task: "t-3f2a1c" },
  });
  // later in the morning, Mathis asks the same task for more: a second turn in its thread
  const followUp = ev({
    ago: 212,
    type: "task.turn.started",
    title: "Task 3f2a1c: new instruction",
    detail: ENERGY_FOLLOW_UP,
    people: [ref("mathis")],
    brand: "hermes",
    links: { task: "t-3f2a1c" },
  });
  ev({
    ago: 205,
    type: "task.turn.step",
    title: "Task 3f2a1c: new step",
    detail: ENERGY_OFF_PEAK_STEP,
    brand: "hermes",
    links: { task: "t-3f2a1c" },
    cause: followUp,
  });
  const offPeak = ev({
    ago: 196,
    type: "task.turn.ended",
    title: "Task 3f2a1c came back (16 min)",
    detail: ENERGY_OFF_PEAK,
    brand: "hermes",
    outcome: { ok: true, duration_s: 960 },
    attachments: made(ENERGY_OFF_PEAK_FILES),
    links: { task: "t-3f2a1c" },
  });
  ev({
    ago: 195.8,
    type: "task.turn.delivered",
    title: "What task 3f2a1c came back with was passed on",
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { task: "t-3f2a1c" },
    cause: offPeak,
  });

  // the school: an alert rang, announced by voice, then followed up in writing
  const w = { alert: "a-9d41" };
  const confirmed = fr("Friday's trip confirmed", "Sortie de vendredi confirmée");
  const trig = ev({
    ago: 230,
    type: "alert.rang",
    title: `Alert 9d41 rang: “${confirmed}” matched`,
    detail: fr(
      "The school confirms Friday's trip; pack a picnic.",
      "L'école confirme la sortie de vendredi ; prévoir un pique-nique.",
    ),
    people: [ref("lea")],
    brand: "imap",
    links: { ...w, connection: "c-imap-lea" },
    record: { item: { kind: "mail", from: "office@school.example", subject: confirmed } },
  });
  ev({
    ago: 229.6,
    type: "initiative.considered",
    title: "Decided to speak to Léa: alert 9d41",
    reason: `Léa is in the ${LIVING_ROOM}`,
    cause: trig,
    detail: fr("Planned: aloud on voice (living room)", "Prévu : à voix haute sur voice (salon)"),
    people: [ref("lea")],
    channels: [VOICE],
    room: LIVING_ROOM,
    tone: "decision",
    links: { ...w, delivery: "d-2" },
  });
  ev({
    ago: 229.4,
    type: "initiative.delivered",
    title: "Message passed on: alert 9d41",
    detail: fr(
      "“Léa, the school has replied: Friday's trip is on.”",
      "« Léa, l'école a répondu : la sortie de vendredi est maintenue. »",
    ),
    people: [ref("lea")],
    channels: [VOICE],
    room: LIVING_ROOM,
    links: { ...w, delivery: "d-2", satellite: "reachy-living-room" },
  });
  ev({
    ago: 205,
    type: "presence.changed",
    title: "Léa is no longer home",
    people: [ref("lea")],
  });
  ev({
    ago: 199.4,
    type: "initiative.delivered",
    title: "Message passed on: alert 9d41 (follow-up)",
    detail: fr(
      "“The school confirms Friday's trip. Remember the picnic.”",
      "« L'école confirme la sortie de vendredi. Pense au pique-nique. »",
    ),
    people: [ref("lea")],
    channels: ["telegram"],
    links: { ...w, delivery: "d-2" },
  });
  const s3 = { session: "s-ecole" };
  ev({
    ago: 190,
    type: "conversation.turn.user",
    title: "Léa said",
    detail: fr("Thanks! Put it in the family calendar.", "Merci ! Mets-la dans l'agenda de la famille."),
    people: [ref("lea")],
    channels: ["telegram"],
    links: { ...s3, turn: "u-3", alert: "a-9d41" },
  });
  ev({
    ago: 189.9,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("Done: Friday, for the whole house.", "C'est fait : vendredi, pour toute la maison."),
    channels: ["telegram"],
    links: { ...s3, turn: "u-3" },
  });

  // Gmail stops answering: a failed tool call, then the connection needs a reconnect
  ev({
    ago: 171,
    type: "agent.tool.called",
    title: "Tool google_mail_search called",
    detail: '{"query": "glasses invoice", "limit": 5}',
    tool: "google_mail_search",
    brand: "google",
    people: [ref("mathis")],
    links: { call: "k-3", connection: "c-gmail-mathis", task: "t-4410aa" },
  });
  const failed = ev({
    ago: 170.9,
    type: "agent.tool.completed",
    title: "Tool google_mail_search failed",
    detail: fr("Google refused the access token (invalid_grant).", "Google a refusé le jeton d'accès (invalid_grant)."),
    tool: "google_mail_search",
    brand: "google",
    tone: "warning",
    outcome: { ok: false, duration_s: 1.2 },
    links: { call: "k-3", connection: "c-gmail-mathis", task: "t-4410aa" },
  });
  ev({
    ago: 170.8,
    type: "connection.changed",
    title: "Connection mathis@example.com needs to be authorised again",
    detail: fr(
      "Google refused to renew the token: reconnect the account.",
      "Google a refusé le renouvellement du jeton : reconnectez le compte.",
    ),
    people: [ref("mathis")],
    brand: "google",
    tone: "warning",
    links: { connection: "c-gmail-mathis" },
    cause: failed,
  });

  // Jules interrupts, then teaches Richie something
  const s4 = { session: "s-jules" };
  ev({
    ago: 150,
    type: "conversation.turn.user",
    title: "Jules said",
    detail: fr("Richie, when is my handball practice?", "Richie, c'est quand mon entraînement de hand ?"),
    people: [ref("jules")],
    channels: [VOICE],
    room: BEDROOM,
    links: { ...s4, turn: "u-4", satellite: "pi-bedroom" },
  });
  ev({
    ago: 149.9,
    type: "conversation.turn.assistant",
    title: "Richie answered (interrupted)",
    detail: fr(
      "Wednesday at 2 pm, as every week. Don't forget your water bottle and…",
      "Mercredi à 14 h, comme chaque semaine. N'oublie pas ta gourde et…",
    ),
    channels: [VOICE],
    room: BEDROOM,
    links: { ...s4, turn: "u-4" },
    record: { interrupted: true },
  });
  ev({
    ago: 149.85,
    type: "conversation.turn.cut",
    title: "Answer cut off by the person",
    detail: fr("Heard: “stop, that's fine”", "Entendu : « stop, c'est bon »"),
    people: [ref("jules")],
    channels: [VOICE],
    room: BEDROOM,
    links: { ...s4, turn: "u-4" },
  });
  const u5 = ev({
    ago: 149.5,
    type: "conversation.turn.user",
    title: "Jules said",
    detail: fr("And can you remember it's at 3 pm now?", "Et tu peux retenir que maintenant c'est à 15 h ?"),
    people: [ref("jules")],
    channels: [VOICE],
    room: BEDROOM,
    links: { ...s4, turn: "u-5" },
  });
  ev({
    ago: 149.4,
    type: "memory.recorded",
    title: "Memory recorded in Jules",
    detail: HANDBALL,
    people: [ref("jules")],
    channels: [VOICE],
    links: { ...s4, turn: "u-5", memory: "m-07" },
    cause: u5,
  });
  ev({
    ago: 149.3,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("Noted: Wednesday, 3 pm.", "C'est noté : mercredi, 15 h."),
    channels: [VOICE],
    room: BEDROOM,
    links: { ...s4, turn: "u-5" },
  });

  ev({
    ago: 120,
    type: "satellite.pairing.requested",
    title: `Satellite esp32-kitchen (ESP32-S3 Box, room “${KITCHEN}”) asks to pair`,
    detail: fr("Declares: microphone, speaker", "Déclare : micro, haut-parleur"),
    brand: "espressif",
    links: { satellite: "esp32-kitchen" },
  });

  // the school alert: voice fails (satellite offline), writing takes over
  const w2 = { alert: "a-2b77" };
  const trig2 = ev({
    ago: 96,
    type: "alert.rang",
    title: `Alert 2b77 rang: “${fr("Museum trip on Friday", "Sortie au musée vendredi")}” matched`,
    detail: fr(
      "Jean-Moulin school asks for a signed permission slip before Thursday.",
      "L'école Jean-Moulin demande une autorisation signée avant jeudi.",
    ),
    brand: "google",
    links: { ...w2, connection: "c-gmail-mathis" },
  });
  ev({
    ago: 95.6,
    type: "initiative.considered",
    title: "Decided to speak to Mathis: alert 2b77",
    reason: `Mathis is in the ${OFFICE}`,
    cause: trig2,
    detail: fr(
      "Planned: aloud on voice (office), then in writing on telegram",
      "Prévu : à voix haute sur voice (bureau) puis par écrit sur telegram",
    ),
    people: [ref("mathis")],
    channels: [VOICE, "telegram"],
    room: OFFICE,
    tone: "decision",
    links: { ...w2, delivery: "d-3" },
  });
  ev({
    ago: 95.5,
    type: "initiative.undeliverable",
    title: "Message not passed on: alert 2b77",
    detail: fr(
      "Tried: voice (office). Satellite reachy-office no longer answers.",
      "Essayé : voice (bureau). Le satellite reachy-office ne répond plus.",
    ),
    people: [ref("mathis")],
    channels: [VOICE],
    room: OFFICE,
    tone: "warning",
    links: { ...w2, delivery: "d-3", satellite: "reachy-office" },
  });
  ev({
    ago: 95.4,
    type: "initiative.delivered",
    title: "Message passed on: alert 2b77",
    detail: fr(
      "“The school wants the permission slip for Friday's trip by Thursday.”",
      "« L'école demande l'autorisation pour la sortie de vendredi, avant jeudi. »",
    ),
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { ...w2, delivery: "d-3" },
  });

  // the TV's price, checked: still above the threshold, so nothing to tell
  ev({
    ago: 85,
    type: "initiative.considered",
    title: "Decided to speak to Mathis: alert a-tv",
    reason: "Mathis is away",
    detail: fr("Planned: in writing on telegram", "Prévu : par écrit sur telegram"),
    people: [ref("mathis")],
    channels: ["telegram"],
    tone: "decision",
    links: { delivery: "alert:a-tv" },
  });
  ev({
    ago: 84.8,
    type: "initiative.withheld",
    title: "Nothing to tell: alert a-tv",
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { delivery: "alert:a-tv" },
  });

  // a reminder Odile never received
  ev({
    ago: 80,
    type: "initiative.considered",
    title: "Decided to speak to Odile: alert a-lunch",
    reason: "no presence information: back to the conversation it came from",
    detail: fr("Planned: in writing on telegram", "Prévu : par écrit sur telegram"),
    people: [ref("odile")],
    channels: ["telegram"],
    tone: "decision",
    links: { delivery: "d-4", session: "s-odile-0" },
  });
  ev({
    ago: 79.9,
    type: "initiative.undeliverable",
    title: "Message not passed on: alert a-lunch",
    detail: fr("Telegram: the recipient has blocked the bot.", "Telegram : le bot a été bloqué par la destinataire."),
    people: [ref("odile")],
    channels: ["telegram"],
    tone: "warning",
    links: { delivery: "d-4" },
  });

  // the kitchen light
  const s5 = { session: "s-lumiere" };
  const u6 = ev({
    ago: 61,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr("Richie, turn off the kitchen light.", "Richie, éteins la lumière de la cuisine."),
    people: [ref("mathis")],
    channels: [VOICE],
    room: LIVING_ROOM,
    links: { ...s5, turn: "u-6", satellite: "reachy-living-room" },
  });
  ev({
    ago: 60.9,
    type: "agent.tool.called",
    title: "Tool ha_turn_off called",
    detail: '{"entity_id": "light.kitchen"}',
    tool: "ha_turn_off",
    brand: "home-assistant",
    people: [ref("mathis")],
    channels: [VOICE],
    links: { ...s5, turn: "u-6", call: "k-4", connection: "c-mcp-ha" },
    cause: u6,
  });
  ev({
    ago: 60.88,
    type: "agent.tool.completed",
    title: "Tool ha_turn_off finished in 0.4 s",
    detail: fr("light.kitchen: off", "light.kitchen : off"),
    tool: "ha_turn_off",
    brand: "home-assistant",
    outcome: { ok: true, duration_s: 0.4 },
    links: { ...s5, turn: "u-6", call: "k-4", connection: "c-mcp-ha" },
  });
  ev({
    ago: 60.85,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("It's off.", "C'est éteint."),
    channels: [VOICE],
    room: LIVING_ROOM,
    links: { ...s5, turn: "u-6" },
  });

  // a question no model could answer: the device showed it failed, nothing was said
  const failing = { session: "s-panne" };
  ev({
    ago: 58,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr("Richie, what's on tomorrow?", "Richie, qu'est-ce qu'on a demain ?"),
    people: [ref("mathis")],
    channels: [VOICE],
    room: LIVING_ROOM,
    links: { ...failing, turn: "u-panne", satellite: "reachy-living-room" },
  });
  ev({
    ago: 57.9,
    type: "conversation.turn.failed",
    title: "Richie could not answer: no model answered",
    detail: "HTTP 529: Overloaded",
    channels: [VOICE],
    room: LIVING_ROOM,
    tone: "warning",
    links: { ...failing, turn: "u-panne" },
    record: { reason: "HTTP 529: Overloaded" },
  });

  // two tasks running right now
  const s6 = { session: "s-mutuelle" };
  const u7 = ev({
    ago: 31,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr(
      "Prepare the health insurance claim for Jules's glasses.",
      "Prépare le dossier de remboursement de la mutuelle pour les lunettes de Jules.",
    ),
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { ...s6, turn: "u-7" },
  });
  const claim = ev({
    ago: 30.9,
    type: "task.created",
    title: `Task 4410aa opened with hermes: ${CLAIM_TITLE}`,
    detail: CLAIM,
    people: [ref("mathis")],
    channels: ["telegram"],
    brand: "hermes",
    links: { ...s6, turn: "u-7", task: "t-4410aa" },
    cause: u7,
  });
  ev({
    ago: 30.8,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "I'm on it. I'll need the optician's invoice.",
      "Je m'en occupe. Il me faudra la facture de l'opticien.",
    ),
    channels: ["telegram"],
    links: { ...s6, turn: "u-7" },
  });
  ev({
    ago: 18,
    type: "task.turn.step",
    title: "Task 4410aa: new step",
    detail: CLAIM_STEPS[0],
    brand: "hermes",
    links: { task: "t-4410aa" },
    cause: claim,
  });
  ev({
    ago: 12,
    type: "task.turn.step",
    title: "Task 4410aa: new step",
    detail: CLAIM_STEPS[1],
    brand: "hermes",
    links: { task: "t-4410aa" },
  });
  ev({
    ago: 10,
    type: "task.noted",
    title: "Task 4410aa: a note kept",
    detail: CLAIM_NOTE,
    brand: "hermes",
    links: { task: "t-4410aa" },
  });
  const asked = ev({
    ago: 9,
    type: "task.turn.ended",
    title: "Task 4410aa asks a question (21 min)",
    detail: CLAIM_QUESTION,
    tone: "warning",
    brand: "hermes",
    outcome: { ok: true, duration_s: 1314 },
    attachments: made(CLAIM_FILES),
    links: { task: "t-4410aa" },
  });
  ev({
    ago: 8.8,
    type: "task.turn.delivered",
    title: "What task 4410aa came back with was passed on",
    people: [ref("mathis")],
    channels: ["telegram"],
    links: { task: "t-4410aa" },
    cause: asked,
  });

  const s7 = { session: "s-courses" };
  const u8 = ev({
    ago: 12,
    type: "conversation.turn.user",
    title: "Léa said",
    detail: fr(
      "Make me the week's shopping list from my menus.",
      "Fais-moi la liste de courses de la semaine à partir de mes menus.",
    ),
    people: [ref("lea")],
    channels: ["web"],
    links: { ...s7, turn: "u-8" },
  });
  const shopping = ev({
    ago: 11.9,
    type: "task.created",
    title: `Task 88b07e opened with codex: ${SHOPPING_TITLE}`,
    detail: SHOPPING,
    people: [ref("lea")],
    channels: ["web"],
    brand: "codex",
    links: { ...s7, turn: "u-8", task: "t-88b07e" },
    cause: u8,
  });
  ev({
    ago: 11.8,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("I'll put it together and send it to you here.", "Je prépare ça et je te l'envoie ici."),
    channels: ["web"],
    links: { ...s7, turn: "u-8" },
  });
  ev({
    ago: 6,
    type: "task.turn.step",
    title: "Task 88b07e: new step",
    detail: SHOPPING_STEP,
    brand: "codex",
    links: { task: "t-88b07e" },
    cause: shopping,
  });
  ev({
    ago: 5.5,
    type: "task.steered",
    title: "Task 88b07e reoriented while it worked",
    detail: SHOPPING_STEER,
    people: [ref("lea")],
    brand: "codex",
    links: { task: "t-88b07e" },
  });

  ev({
    ago: 4,
    type: "observation.person.detected",
    title: `2 people seen by reachy-living-room (room “${LIVING_ROOM}”)`,
    detail: fr("Confidence: 87%", "Confiance : 87 %"),
    room: LIVING_ROOM,
    links: { satellite: "reachy-living-room" },
  });
  ev({
    ago: 2,
    type: "presence.changed",
    title: `Jules is in the ${LIVING_ROOM}`,
    people: [ref("jules")],
    room: LIVING_ROOM,
  });

  // -- early this morning, the household on its other channels ------------------------------------

  // on Slack, Mathis hands a chore to Claude Code; the report comes back with its files
  const slack = { session: "s-slack" };
  const askedClaude = ev({
    ago: 540,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr(
      "@claude-code update the home dashboard's dependencies and tell me what changed.",
      "@claude-code mets à jour les dépendances du tableau de bord de la maison et dis-moi ce qui a changé.",
    ),
    people: [ref("mathis")],
    channels: ["slack"],
    links: { ...slack, turn: "u-s1" },
  });
  const dependencies = ev({
    ago: 539.6,
    type: "task.created",
    title: `Task c1a9de opened with claude-code: ${DEPENDENCIES_TITLE}`,
    detail: DEPENDENCIES,
    people: [ref("mathis")],
    channels: ["slack"],
    brand: "claude-code",
    links: { ...slack, turn: "u-s1", task: "t-c1a9de" },
    cause: askedClaude,
  });
  ev({
    ago: 539.5,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "It's with Claude Code: I'll post the report here.",
      "C'est parti chez Claude Code : je poste le rapport ici.",
    ),
    channels: ["slack"],
    links: { ...slack, turn: "u-s1" },
  });
  ev({
    ago: 525,
    type: "task.turn.step",
    title: "Task c1a9de: new step",
    detail: fr("Tests pass on the new versions.", "Les tests passent avec les nouvelles versions."),
    brand: "claude-code",
    links: { task: "t-c1a9de" },
    cause: dependencies,
  });
  const updated = ev({
    ago: 521,
    type: "task.turn.ended",
    title: "Task c1a9de came back (18 min)",
    detail: DEPENDENCIES_RESULT,
    brand: "claude-code",
    outcome: { ok: true, duration_s: 1110 },
    attachments: made(DEPENDENCIES_FILES),
    links: { task: "t-c1a9de" },
  });
  ev({
    ago: 520.8,
    type: "initiative.delivered",
    title: "Message passed on: task c1a9de",
    detail: fr(
      "“Done: 12 dependencies updated, tests green. Report attached.”",
      "« C'est fait : 12 dépendances à jour, tests au vert. Rapport joint. »",
    ),
    people: [ref("mathis")],
    channels: ["slack"],
    links: { task: "t-c1a9de", delivery: "d-slack" },
    cause: updated,
  });

  // on Discord, Jules asks about tomorrow: the family calendar on iCloud
  const discord = { session: "s-discord" };
  const homework = fr("Richie, what do I have tomorrow?", "Richie, j'ai quoi demain ?");
  const askedJules = ev({
    ago: 510,
    type: "conversation.turn.user",
    title: "Jules said",
    detail: homework,
    people: [ref("jules")],
    channels: ["discord"],
    links: { ...discord, turn: "u-d1" },
  });
  ev({
    ago: 509.9,
    type: "agent.tool.called",
    title: "Tool dav_calendar_events called",
    detail: '{"start": "tomorrow 00:00", "end": "tomorrow 23:59"}',
    tool: "dav_calendar_events",
    brand: "dav",
    people: [ref("jules")],
    channels: ["discord"],
    links: { ...discord, turn: "u-d1", call: "k-d1", connection: "c-dav-family" },
    cause: askedJules,
  });
  ev({
    ago: 509.85,
    type: "agent.tool.completed",
    title: "Tool dav_calendar_events finished in 0.6 s",
    detail: fr("1 event: “Dentist, Jules” 17:30", "1 événement : « Dentiste, Jules » 17:30"),
    tool: "dav_calendar_events",
    brand: "dav",
    outcome: { ok: true, duration_s: 0.6 },
    links: { ...discord, turn: "u-d1", call: "k-d1", connection: "c-dav-family" },
  });
  ev({
    ago: 509.8,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("The dentist at 5:30 pm. That's all.", "Le dentiste à 17 h 30. C'est tout."),
    channels: ["discord"],
    links: { ...discord, turn: "u-d1" },
  });

  // on Matrix, Mathis asks about the weather
  const matrix = { session: "s-matrix" };
  const askedWeather = ev({
    ago: 500,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr("Will it rain tomorrow morning?", "Il va pleuvoir demain matin ?"),
    people: [ref("mathis")],
    channels: ["matrix"],
    links: { ...matrix, turn: "u-m1" },
  });
  ev({
    ago: 499.95,
    type: "agent.tool.called",
    title: "Tool weather called",
    detail: '{"place": "home", "days": 2}',
    tool: "weather",
    brand: "open-meteo",
    people: [ref("mathis")],
    channels: ["matrix"],
    links: { ...matrix, turn: "u-m1", call: "k-m1" },
    cause: askedWeather,
  });
  ev({
    ago: 499.9,
    type: "agent.tool.completed",
    title: "Tool weather finished in 0.4 s",
    detail: fr("Tomorrow 7-10 am: light rain, 11 °C", "Demain 7-10 h : pluie faible, 11 °C"),
    tool: "weather",
    brand: "open-meteo",
    outcome: { ok: true, duration_s: 0.4 },
    links: { ...matrix, turn: "u-m1", call: "k-m1" },
  });
  ev({
    ago: 499.85,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("A little, until about 10. Take a jacket.", "Un peu, jusque vers 10 h. Prends une veste."),
    channels: ["matrix"],
    links: { ...matrix, turn: "u-m1" },
  });

  // on Signal, Léa names her studio's account: its tools are numbered beside her own Gmail's
  const signal = { session: "s-signal" };
  const askedStudio = ev({
    ago: 490,
    type: "conversation.turn.user",
    title: "Léa said",
    detail: fr(
      "What did the accountant send to @gmail-lea this week?",
      "Qu'est-ce que le comptable a envoyé sur @gmail-lea cette semaine ?",
    ),
    people: [ref("lea")],
    channels: ["signal"],
    links: { ...signal, turn: "u-g1" },
  });
  ev({
    ago: 489.9,
    type: "agent.tool.called",
    title: "Tool google_mail_search_2 called",
    detail: '{"query": "from:compta@cabinet-roux.fr newer_than:7d"}',
    tool: "google_mail_search_2",
    brand: "google",
    people: [ref("lea")],
    channels: ["signal"],
    links: { ...signal, turn: "u-g1", call: "k-g1", connection: "c-google-lea-studio" },
    cause: askedStudio,
  });
  ev({
    ago: 489.85,
    type: "agent.tool.completed",
    title: "Tool google_mail_search_2 finished in 0.9 s",
    detail: fr("1 email: “Q3 VAT return to sign”", "1 courriel : « Déclaration de TVA T3 à signer »"),
    tool: "google_mail_search_2",
    brand: "google",
    outcome: { ok: true, duration_s: 0.9 },
    links: { ...signal, turn: "u-g1", call: "k-g1", connection: "c-google-lea-studio" },
  });
  ev({
    ago: 489.8,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "One email, on Tuesday: the Q3 VAT return, to sign before the 20th.",
      "Un courriel, mardi : la déclaration de TVA du T3, à signer avant le 20.",
    ),
    channels: ["signal"],
    links: { ...signal, turn: "u-g1" },
  });

  // on WhatsApp, Odile sends a voice message
  const whatsapp = { session: "s-whatsapp" };
  const odileAsked = fr("Is Jules's handball still on Wednesday?", "Le hand de Jules, c'est toujours mercredi ?");
  ev({
    ago: 470,
    type: "conversation.turn.user",
    title: "Odile said",
    detail: odileAsked,
    people: [ref("odile")],
    channels: ["whatsapp"],
    links: { ...whatsapp, turn: "u-w1" },
    attachments: [voiceNote(odileAsked)],
  });
  ev({
    ago: 469.9,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("Yes, Wednesday, at 3 pm now.", "Oui, mercredi, à 15 h maintenant."),
    channels: ["whatsapp"],
    links: { ...whatsapp, turn: "u-w1" },
  });

  // a feed and a page, sorted against the alerts; a feed entry matches
  ev({
    ago: 465,
    type: "alert.sorted",
    title: `“${fr("Town hall: summer timetable", "Mairie : horaires d'été")}” checked against 1 alert: none match`,
    brand: "web-page",
  });
  const beta = fr("Python 3.15 beta 1 released", "Sortie de Python 3.15 bêta 1");
  ev({
    ago: 458.2,
    type: "alert.sorted",
    title: `“${beta}” checked against 1 alert: 1 matched`,
    brand: "rss",
  });
  const lwn = ev({
    ago: 458,
    type: "alert.rang",
    title: `Alert f31a rang: “${beta}” matched`,
    detail: fr("LWN covers the first beta of Python 3.15.", "LWN présente la première bêta de Python 3.15."),
    brand: "rss",
    links: { alert: "a-f31a" },
  });
  ev({
    ago: 457.8,
    type: "initiative.delivered",
    title: "Message passed on: alert f31a",
    detail: fr("“LWN has a piece on Python 3.15 beta 1.”", "« LWN a un article sur Python 3.15 bêta 1. »"),
    people: [ref("mathis")],
    channels: ["slack"],
    links: { alert: "a-f31a", delivery: "d-lwn" },
    cause: lwn,
  });

  // an invoice by email: the main model fails, its fallback answers, the due date goes to Outlook
  const email = { session: "s-email" };
  const mailed = ev({
    ago: 444,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr(
      "Can you add this invoice's due date to my calendar?",
      "Tu peux mettre l'échéance de cette facture dans mon agenda ?",
    ),
    people: [ref("mathis")],
    channels: ["email"],
    links: { ...email, turn: "u-e1" },
    attachments: [
      {
        index: 0,
        kind: "file",
        media_type: "application/pdf",
        size: 96_300,
        name: fr("invoice-plumber.pdf", "facture-plombier.pdf"),
        transcript: null,
      },
    ],
  });
  ev({
    ago: 443.9,
    type: "model.fell-back",
    title: "sonnet failed: haiku takes over",
    detail: "OpenRouter: 503 Service Unavailable",
    channels: ["email"],
    tone: "warning",
    links: { ...email, turn: "u-e1" },
    cause: mailed,
  });
  ev({
    ago: 443.8,
    type: "agent.tool.called",
    title: "Tool outlook_calendar_create called",
    detail: '{"title": "Pay the plumber", "start": "2026-11-28"}',
    tool: "outlook_calendar_create",
    brand: "microsoft",
    people: [ref("mathis")],
    channels: ["email"],
    links: { ...email, turn: "u-e1", call: "k-e1", connection: "c-microsoft-mathis" },
  });
  ev({
    ago: 443.7,
    type: "agent.tool.completed",
    title: "Tool outlook_calendar_create finished in 0.8 s",
    detail: fr("Event added on 28 November.", "Événement ajouté le 28 novembre."),
    tool: "outlook_calendar_create",
    brand: "microsoft",
    outcome: { ok: true, duration_s: 0.8 },
    links: { ...email, turn: "u-e1", call: "k-e1", connection: "c-microsoft-mathis" },
  });
  ev({
    ago: 443.6,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "Added to your Outlook calendar: pay the plumber, 28 November (€184).",
      "Ajouté à ton agenda Outlook : payer le plombier, le 28 novembre (184 €).",
    ),
    channels: ["email"],
    links: { ...email, turn: "u-e1" },
  });

  // from Open WebUI, through the OpenAI-compatible API
  const api = { session: "s-openai-api" };
  ev({
    ago: 436,
    type: "conversation.turn.user",
    title: "Mathis said",
    detail: fr("Sum up what the house did today.", "Résume ce que la maison a fait aujourd'hui."),
    people: [ref("mathis")],
    channels: ["openai-api"],
    links: { ...api, turn: "u-a1" },
  });
  ev({
    ago: 435.9,
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr(
      "Two tasks done, the school confirmed Friday's trip, and the washing machine ran twice.",
      "Deux tâches terminées, l'école a confirmé la sortie de vendredi, et la machine a tourné deux fois.",
    ),
    channels: ["openai-api"],
    links: { ...api, turn: "u-a1" },
  });

  // a reminder pushed to Jules's phone by ntfy
  ev({
    ago: 433,
    type: "initiative.delivered",
    title: "Message passed on: alert a-bins",
    detail: fr("“Bins out tonight.”", "« Les poubelles ce soir. »"),
    people: [ref("jules")],
    channels: ["ntfy"],
    links: { delivery: "alert:a-bins" },
  });

  // the nightly upkeep of the memories: a duplicate merged, an outdated one set aside
  const upkeep = ev({
    ago: 530,
    type: "memory.upkept",
    title: "Nightly upkeep of the memories: 1 merged, 1 retired",
  });
  ev({
    ago: 529.9,
    type: "memory.retired",
    title: "Memory merged into another",
    detail: fr("Jules has handball on Wednesday afternoons.", "Jules a handball le mercredi après-midi."),
    people: [ref("jules")],
    links: { memory: "m-r1" },
    cause: upkeep,
  });
  ev({
    ago: 529.8,
    type: "memory.retired",
    title: "Memory retired as outdated",
    detail: fr(
      "The boiler's next service is on 14 October.",
      "La prochaine révision de la chaudière est le 14 octobre.",
    ),
    links: { memory: "m-r2" },
    cause: upkeep,
  });
  // what Mathis wanted of the dependency update only held while it ran
  ev({
    ago: 520.7,
    type: "memory.retired",
    title: "Memory retired: its task ended",
    detail: fr(
      "Mathis wants the dependency update to keep Node 22.",
      "Mathis veut que la mise à jour des dépendances garde Node 22.",
    ),
    people: [ref("mathis")],
    links: { memory: "m-r3", task: "t-c1a9de" },
  });

  // the washing machine's webhook, and the message posted to Home Assistant's automation
  const cycle = fr("washing-machine · cycle finished", "washing-machine · cycle terminé");
  const machine = ev({
    ago: 427,
    type: "alert.rang",
    title: `Alert h5e0 rang: the event washing-machine arrived (“${cycle}”)`,
    detail: fr("The 40 °C cycle is done.", "Le cycle à 40 °C est fini."),
    brand: "webhook",
    links: { alert: "a-h5e0" },
  });
  ev({
    ago: 426.9,
    type: "initiative.delivered",
    title: "Message passed on: alert h5e0",
    detail: fr("“The washing machine is done.”", "« La machine est finie. »"),
    channels: ["webhook"],
    links: { alert: "a-h5e0", delivery: "d-machine" },
    cause: machine,
  });

  // positions, as the journal numbers its entries: oldest first, causes pointing at positions
  events.sort((a, b) => (a.item.at < b.item.at ? -1 : 1));
  // as the server stamps them: each session's talk is one conversation (Assist's model), and every
  // event of a turn (the message, its tool calls, memories, tasks, the reply) carries the turn's id
  const turnOf = new Map<string, string>();
  for (const { item } of events) {
    const session = item.links.session;
    if (!session) continue;
    item.links.conversation = `conv-${session}`;
    if (item.message.id === "journal-user-said") turnOf.set(session, item.links.turn ?? `turn-${item.id}`);
    item.links.turn = item.links.turn ?? turnOf.get(session) ?? null;
  }
  const position = new Map(events.map((e, i) => [e.item.id, i + 1]));
  for (const { item } of events) {
    item.position = position.get(item.id) ?? 0;
    const cause = causes.get(item.id);
    item.cause = cause ? (position.get(cause) ?? null) : null;
  }
  return events.reverse();
}

/** What the live stream brings, in turn, while `pnpm dev` runs. */
export const LIVE: ItemDraft[] = [
  {
    type: "task.turn.step",
    title: "Task 88b07e: new step",
    detail: fr("List grouped by aisle: 34 items.", "Liste regroupée par rayon : 34 articles."),
    links: { task: "t-88b07e" },
    brand: "codex",
  },
  {
    type: "satellite.woke",
    title: `reachy-living-room heard its wake word (room “${LIVING_ROOM}”)`,
    detail: fr("“hey jarvis”, confidence 94%", "« hey jarvis », confiance 94 %"),
    room: LIVING_ROOM,
    links: { satellite: "reachy-living-room" },
    brand: null,
  },
  {
    type: "conversation.turn.user",
    title: "Jules said",
    detail: fr("Richie, can you put some music on?", "Richie, tu peux mettre de la musique ?"),
    people: [ref("jules")],
    channels: ["voice"],
    room: LIVING_ROOM,
    links: { session: "s-live", turn: "u-live" },
    brand: "voice",
  },
  {
    type: "conversation.turn.assistant",
    title: "Richie answered",
    detail: fr("Playing your Wednesday playlist.", "Je lance ta playlist du mercredi."),
    channels: ["voice"],
    room: LIVING_ROOM,
    links: { session: "s-live", turn: "u-live" },
    brand: "voice",
  },
];
