/**
 * The signed-in person's thread with the household's assistant: two weeks of it, oldest first (alerts that rang, a
 * task's result with its file, a voice exchange, a morning summary), the last two messages not read yet; and how the
 * mock answers a new message: whole, after the tools it uses, Markdown when it lists or compares.
 */
import type { ChatFile, ChatMessage, Mention } from "@/api";
import { find, NAMED, nameKey } from "@/features/chat/mentions";
import { connections, minutes, ROOMS, ref, SHOWN, services, tasks } from "./fixtures";
import { fr } from "./french";
import { document, household, plugged } from "./instance";

export interface MockThread {
  messages: ChatMessage[]; // oldest first
  seen: number; // how far it was read
}

let position = 90_000; // the thread's entries, past the day's journal: their files are served by position
const next = () => ++position;

function message(role: ChatMessage["role"], text: string, at: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  const entry = next();
  return {
    position: entry,
    id: `ev-${entry}`,
    at,
    role,
    text,
    interrupted: false,
    ...extra,
    reply_to: extra.reply_to ?? null,
    reactions: extra.reactions ?? [],
    mentions: extra.mentions ?? [],
    files: (extra.files ?? []).map((f, index) => ({ ...f, position: entry, index })), // served with their entry
  };
}

function file(kind: ChatFile["kind"], extra: Partial<ChatFile> = {}): ChatFile {
  return {
    position: 0, // given by the message it comes with
    index: 0,
    kind,
    media_type: kind === "image" ? "image/png" : kind === "voice" ? "audio/ogg" : "application/pdf",
    size: kind === "image" ? 182_400 : kind === "voice" ? 24_600 : 412_000,
    name: null,
    transcript: null,
    ...extra,
  };
}

const DAY = 24 * 60;

/** Each moment of the thread, `n` minutes ago; a turn is a person's message and its answer, or what Nestor brought. */
export function thread(): MockThread {
  const said = (text: string, n: number, extra: Partial<ChatMessage> = {}) =>
    message("person", text, minutes(n), extra);
  const answered = (text: string, n: number, extra: Partial<ChatMessage> = {}) =>
    message("assistant", text, minutes(n), extra);
  const quoted = (m: ChatMessage | undefined): ChatMessage["reply_to"] =>
    m ? { id: m.id, role: m.role, text: m.text } : null;

  // the first days: short questions, a few a day
  const early: [string, string, string, string][] = [
    [
      "Is the back door locked?",
      "La porte de derrière est fermée ?",
      "Yes, locked since 22:10.",
      "Oui, fermée depuis 22 h 10.",
    ],
    [
      "Set the heating to 20°",
      "Mets le chauffage à 20°",
      "The heating is set to 20°.",
      "Le chauffage est réglé sur 20°.",
    ],
    [
      "What's on tomorrow?",
      "Qu'est-ce qu'il y a demain ?",
      "Nothing before noon, then tennis at 18:00.",
      "Rien avant midi, puis tennis à 18 h.",
    ],
    [
      "Add batteries to the list",
      "Ajoute des piles à la liste",
      "Batteries are on the list.",
      "Les piles sont sur la liste.",
    ],
    [
      "Is anyone home?",
      "Il y a quelqu'un à la maison ?",
      "Léa is home, in the living room.",
      "Léa est à la maison, au salon.",
    ],
    [
      "Turn off the porch light",
      "Éteins la lumière du porche",
      "Done, the porch is off.",
      "C'est fait, le porche est éteint.",
    ],
    ["When is the recycling collected?", "Quand passe le recyclage ?", "Thursday morning.", "Jeudi matin."],
    [
      "Remind me to water the plants tonight",
      "Rappelle-moi d'arroser les plantes ce soir",
      "I'll remind you at 20:00.",
      "Je te le rappelle à 20 h.",
    ],
    ["Close the shutters", "Ferme les volets", "The shutters are closed.", "Les volets sont fermés."],
    ["How warm is it upstairs?", "Il fait combien en haut ?", "19.5° in the bedrooms.", "19,5° dans les chambres."],
    ["Did the parcel come?", "Le colis est arrivé ?", "Yes, it was left at 14:20.", "Oui, il a été déposé à 14 h 20."],
    ["Pause the music", "Mets la musique en pause", "Paused.", "C'est en pause."],
  ];
  const messages: ChatMessage[] = early.flatMap(([asked, demande, answer, réponse], i) => {
    const n = (26 - i) * DAY + 500;
    return [said(fr(asked, demande), n), answered(fr(answer, réponse), n)];
  });
  messages.push(
    said(fr("Hi Richie, can you read me here?", "Salut Richie, tu me lis ici ?"), 14 * DAY + 600),
    answered(
      fr("Loud and clear. Write to me here whenever you like.", "Parfaitement. Écris-moi ici quand tu veux."),
      14 * DAY + 600,
    ),
    said(fr("Add milk to the shopping list", "Ajoute du lait à la liste de courses"), 13 * DAY + 300),
    answered(fr("Milk is on the list.", "Le lait est sur la liste."), 13 * DAY + 300),
    said(fr("When does the boiler service come?", "Quand passe l'entretien de la chaudière ?"), 13 * DAY + 120),
    answered(
      fr(
        "Thursday, between 8 and 10. I'll remind you the day before.",
        "Jeudi, entre 8 h et 10 h. Je te le rappelle la veille.",
      ),
      13 * DAY + 120,
    ),
    answered(
      fr(
        "The boiler service is tomorrow, between 8 and 10.",
        "L'entretien de la chaudière, c'est demain entre 8 h et 10 h.",
      ),
      12 * DAY + 700,
    ),
    said(fr("Turn off all the lights downstairs", "Éteins toutes les lumières en bas"), 11 * DAY + 90),
    answered(fr("Done, downstairs is dark.", "C'est fait, le rez-de-chaussée est éteint."), 11 * DAY + 90),
    said(fr("How long to the station by bike?", "Combien de temps jusqu'à la gare à vélo ?"), 10 * DAY + 400),
    answered(fr("About 14 minutes, 3.6 km.", "Environ 14 minutes, 3,6 km."), 10 * DAY + 400),
    said(
      fr("What does this contract cover for water damage?", "Que couvre ce contrat pour un dégât des eaux ?"),
      9 * DAY + 500,
      { files: [file("file", { name: "home-insurance-2026.pdf" })] },
    ),
    answered(
      fr(
        "Hermes is reading it; I'll come back here with the answer.",
        "Hermes le lit ; je reviens ici avec la réponse.",
      ),
      9 * DAY + 500,
    ),
    answered(
      fr(
        "Water damage is covered up to **€15,000**, with a €150 deductible.",
        "Le dégât des eaux est couvert jusqu'à **15 000 €**, avec une franchise de 150 €.",
      ),
      9 * DAY + 460,
    ),
  );
  const covered = messages.at(-1);
  messages.push(
    answered(
      fr(
        "Leaks from appliances are included; a slow leak you could have seen is not.",
        "Les fuites d'appareils sont incluses ; une fuite lente qu'on aurait pu voir ne l'est pas.",
      ),
      9 * DAY + 460,
    ),
    said(
      fr("Remember that Odile's birthday is on 14 March.", "Retiens que l'anniversaire d'Odile est le 14 mars."),
      7 * DAY + 200,
    ),
    // a burst pipe, asked about the line on water damage
    said(fr("And a burst pipe?", "Et une canalisation qui casse ?"), 9 * DAY + 440, { reply_to: quoted(covered) }),
    answered(
      fr(
        "Covered too, as sudden damage: the same €150 deductible.",
        "Couverte aussi, comme un dommage soudain : la même franchise de 150 €.",
      ),
      9 * DAY + 440,
      { reactions: [{ by: "person", emoji: "👍" }] },
    ),
    answered(fr("Noted: 14 March for Odile.", "C'est noté : le 14 mars pour Odile."), 7 * DAY + 200, {
      reactions: [{ by: "person", emoji: "❤️" }],
    }),
    // a thanks the agent only reacts to
    said(fr("Thanks!", "Merci !"), 7 * DAY + 199, { reactions: [{ by: "assistant", emoji: "🙏" }] }),
    said(fr("What's the weather tomorrow?", "Quel temps demain ?"), 6 * DAY + 100),
    answered(
      fr(
        "Sunny, 14° in the afternoon. A light jacket in the morning.",
        "Ensoleillé, 14° l'après-midi. Une veste légère le matin.",
      ),
      6 * DAY + 100,
    ),
    said("", 4 * DAY + 560, {
      files: [
        file("voice", {
          transcript: fr(
            "Remind me to call grandma on Sunday at ten.",
            "Rappelle-moi d'appeler mamie dimanche à dix heures.",
          ),
        }),
      ],
    }),
    answered(
      fr("Done: Sunday at ten, I'll remind you to call her.", "C'est noté : dimanche à dix heures, je te le rappelle."),
      4 * DAY + 560,
      { files: [file("voice")] },
    ),
    said(
      fr(
        "Ask @claude-code to update the dashboard's dependencies, then add a reminder to check it on @todo.",
        "Demande à @claude-code de mettre à jour les dépendances du tableau de bord, puis ajoute un rappel pour vérifier sur @todo.",
      ),
      2 * DAY + 265,
      { mentions: MENTIONS.filter((m) => m.handle === "claude-code" || m.handle === "todo") },
    ),
    answered(
      fr(
        "Claude Code is on it, and the reminder is in your To Do. I'll post the report here.",
        "Claude Code s'en occupe, et le rappel est dans ton To Do. Je poste le rapport ici.",
      ),
      2 * DAY + 265,
    ),
    answered(
      fr(
        "Done: **12 dependencies** updated and the tests are green. Here is the report and a capture of the dashboard.",
        "C'est fait : **12 dépendances** à jour et les tests sont au vert. Voici le rapport et une capture du tableau de bord.",
      ),
      2 * DAY + 230,
      { files: [file("file", { name: "report.md", media_type: "text/markdown", size: 3_412 }), file("image")] },
    ),
    said(fr("Why are its leaves turning yellow?", "Pourquoi ses feuilles jaunissent ?"), DAY - 50, {
      files: [file("image", { name: "plant.png" })],
    }),
    answered(
      fr(
        "It looks like a **pothos**. Yellow leaves near the base usually mean too much water.",
        "On dirait un **pothos**. Des feuilles jaunes près de la base veulent souvent dire trop d'eau.",
      ),
      DAY - 50,
    ),
    answered(
      fr(
        "Let the top 3 cm of soil dry between waterings, and keep it out of direct sun.",
        "Laisse sécher les 3 premiers centimètres de terre entre deux arrosages, et garde-le hors du soleil direct.",
      ),
      DAY - 50,
    ),
    answered(
      fr(
        "Good morning Mathis. A mild day: 12° this morning, 17° this afternoon, no rain.",
        "Bonjour Mathis. Journée douce : 12° ce matin, 17° cet après-midi, pas de pluie.",
      ),
      630,
    ),
    answered(
      fr(
        "On your agenda: the dentist at 11:30. Léa picks Jules up from school.",
        "À ton agenda : le dentiste à 11 h 30. Léa récupère Jules à l'école.",
      ),
      630,
    ),
    said(
      fr(
        "Turn on the kitchen lights and tell me what's left for dinner.",
        "Allume la cuisine et dis-moi ce qu'il reste pour le dîner.",
      ),
      42,
    ),
  );
  messages.push(
    answered(
      fr(
        "The kitchen lights are on.\n\nFrom what you bought on Tuesday, you could make:\n\n- **Leek and comté quiche**, about 45 minutes\n- **Leek omelette**, ready in 15\n\n| Dish | Time | Missing |\n| --- | --- | --- |\n| Quiche | 45 min | pastry |\n| Omelette | 15 min | nothing |",
        "La cuisine est allumée.\n\nAvec ce que tu as acheté mardi, tu pourrais faire :\n\n- **Une quiche poireaux et comté**, environ 45 minutes\n- **Une omelette aux poireaux**, prête en 15\n\n| Plat | Temps | Il manque |\n| --- | --- | --- |\n| Quiche | 45 min | la pâte |\n| Omelette | 15 min | rien |",
      ),
      42,
    ),
  );
  const dinner = messages.at(-1);
  messages.push(
    said(fr("The omelette, then.", "Va pour l'omelette."), 40, {
      reply_to: quoted(dinner),
      reactions: [{ by: "assistant", emoji: "👍" }],
    }),
  );
  const seen = messages.at(-1)?.position ?? 0; // read up to the dinner; what follows came after
  messages.push(
    answered(fr("The dishwasher has finished.", "Le lave-vaisselle a terminé."), 20),
    answered(
      fr(
        "The Samsung TV is down to **€1,199** at Boulanger, under the €1,250 you set.",
        "La télé Samsung est à **1 199 €** chez Boulanger, sous les 1 250 € que tu avais fixés.",
      ),
      8,
    ),
  );
  return { messages, seen };
}

/** What a page starts with: a person's message, which opens a turn, so that no turn is split between two pages. */
export const opensTurn = (messages: ChatMessage[], index: number) => messages[index]?.role === "person";

const mention = (
  kind: Mention["kind"],
  handle: string,
  label: string,
  extra: Partial<Pick<Mention, "aliases" | "detail" | "brand">> = {},
): Mention => ({ kind, handle, label, aliases: [label], detail: "", brand: null, ...extra });

const ME = "mathis";

/**
 * What Mathis, who is signed in, may name in a message, as the server lists it from the instance: the people of the
 * household, the rooms of the home, his tasks, the executors of the file with what each is for, and the services of the
 * accounts he may use (his own and the household's, while connected), by the handle a message names them with.
 */
function mentions(): Mention[] {
  const doc = document();
  const mine = connections().filter((c) => c.owner === null || c.owner.id === ME);
  return [
    ...household(doc).map((p) => mention("person", p.id, p.name)),
    ...ROOMS.map(([id, name]) => mention("room", id.replaceAll(" ", "-"), name)),
    // what Home Assistant shows the assistant in those rooms
    ...Object.values(SHOWN).flatMap(({ devices }) =>
      devices.map((d) => mention("device", nameKey(d.name), d.name, { aliases: [d.name, ...d.aliases] })),
    ),
    // his own tasks, those not put away, by their title
    ...tasks()
      .filter((task) => task.owner?.id === ME && task.state !== "archived")
      .map((task) => mention("task", nameKey(task.title), task.title, { detail: task.executor })),
    ...plugged(doc)
      .filter((p) => p.slot === "executor")
      .map((p) =>
        mention("executor", p.name, p.name, { aliases: [], brand: p.brand, detail: String(p.entry.description) }),
      ),
    // named from where he stands: with the start of the address when two of the accounts he may use have the service
    ...mine.flatMap((c) =>
      services({ ...c, owner: ref(ME) }, mine).flatMap((service) =>
        service.handle
          ? [
              mention("connection", service.handle, c.account, {
                aliases: [c.kind, c.brand ?? c.kind, c.account.split("@")[0] ?? c.account, c.account],
                brand: c.brand,
              }),
            ]
          : [],
      ),
    ),
  ];
}

export const MENTIONS: Mention[] = mentions();

/** What a text names, as the server reads it. */
export function mentionedIn(text: string): Mention[] {
  const found = [...text.matchAll(NAMED)].map((m) => find(MENTIONS, (m[1] ?? "").slice(1)));
  return MENTIONS.filter((m) => found.includes(m));
}

/** The mock's answer to `text`: the tools it uses first, as the stream says them, then words. */
/** A tool the agent uses on the way, and the public site it reads. */
export interface Using {
  tool: string;
  site: string | null;
}

export function answerTo(text: string, files: number): { working: Using[]; answer: string; reaction?: string } {
  const words = text.toLocaleLowerCase();
  if (/^(thanks|thank you|merci|ok|okay|d'accord|parfait|super|top)\b/.test(words.trim()))
    return { working: [], answer: "", reaction: /^(ok|d'accord)/.test(words.trim()) ? "👍" : "❤️" };
  const using = (tool: string, site: string | null = null): Using => ({ tool, site });
  if (mentionedIn(text).some((m) => m.kind === "executor")) {
    return {
      working: [using("delegate_task")],
      answer: fr("It's in hand; I'll come back here when it's done.", "C'est lancé ; je reviens ici quand c'est fini."),
    };
  }
  if (/every morning|chaque matin/.test(words)) {
    return {
      working: [using("create_alert")],
      answer: fr(
        "Done: every morning at 8, a short summary of your day here.",
        "C'est fait : chaque matin à 8 h, un court résumé de ta journée ici.",
      ),
    };
  }
  if (/light|lamp|lumi|allum/.test(words)) {
    return {
      working: [using("intent__HassTurnOn")],
      answer: fr("Done, the living room lights are on.", "C'est fait, le salon est allumé."),
    };
  }
  if (/recipe|recette|weather|météo|news|actu/.test(words)) {
    return {
      working: [using("web_search"), using("read_page", "bbc.co.uk")],
      answer: fr(
        "From the BBC this morning: mild and dry until Thursday, rain at the weekend.",
        "D'après la BBC ce matin : doux et sec jusqu'à jeudi, pluie ce week-end.",
      ),
    };
  }
  if (files)
    return {
      working: [],
      answer: fr("I've got it. What would you like me to do with it?", "Bien reçu. Que voulez-vous que j'en fasse ?"),
    };
  return {
    working: [],
    answer: fr(
      "Here is what I can do from here:\n\n1. **Act in the house**: lights, heating, locks (those I confirm first)\n2. **Remember** what you tell me, and remind you of it\n3. **Read** photos, files and voice messages\n\nWhat would help?",
      "Voici ce que je peux faire d'ici :\n\n1. **Agir dans la maison** : lumières, chauffage, serrures (celles-ci après confirmation)\n2. **Retenir** ce que vous me dites, et vous le rappeler\n3. **Lire** photos, fichiers et messages vocaux\n\nQu'est-ce qui vous aiderait ?",
    ),
  };
}

/** Adds a message to `thread` now, after its last one: positions stay in order across reloads of the saved mock. */
export function addMessage(
  thread: MockThread,
  role: ChatMessage["role"],
  text: string,
  extra: Partial<ChatMessage> = {},
): ChatMessage {
  position = Math.max(position, thread.messages.at(-1)?.position ?? 0);
  const added = message(role, text, new Date().toISOString(), extra);
  thread.messages.push(added);
  return added;
}
