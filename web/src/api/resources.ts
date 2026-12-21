/** One function per API operation, on the generated client: screens read the answers as the API sends them. */
import { attachmentName, client, unwrap } from "./client";
import type {
  AcceptInvitation,
  Approval,
  ChatMessageIn,
  ConfigDocument,
  Connection,
  Connector,
  ConnectRequest,
  Credentials,
  Id,
  JournalFilters,
  MediaAccessChange,
  MediaPurpose,
  MemoryQuery,
  NewAddition,
  NewInvitation,
  NewPushDevice,
  OAuthClient,
  Role,
  ToolSettings,
  UsageDimension,
  UsageQuery,
  WakeWordChange,
} from "./types";

/** A file as the body of a request, of that type: sent as it is, not as JSON. */
const raw = (file: ArrayBuffer | Blob, type: string) => ({
  body: file as unknown as string,
  bodySerializer: (body: unknown) => body as ArrayBuffer | Blob,
  headers: { "Content-Type": type },
});

/** An operation whose answer the screens do not read. */
const done = (call: Parameters<typeof unwrap>[0]): Promise<void> => unwrap(call).then(() => undefined);

/** How connecting ends: on the provider's consent page, or connected at once. */
export type ConnectResult = { kind: "redirect"; url: string } | { kind: "connected"; connection: Connection };

/** What the accounts screen changes: one of the role, or whether it may sign in. */
export type AccountChange = { role?: Role; disabled?: boolean };

export const api = {
  // session
  me: (signal?: AbortSignal) => unwrap(client.GET("/api/v1/me", { signal })),
  login: (body: Credentials) => unwrap(client.POST("/api/v1/session", { body })),
  logout: () => done(client.DELETE("/api/v1/session")),
  setLocale: (locale: string | null) => unwrap(client.PUT("/api/v1/me/locale", { body: { locale } })),
  invitation: (token: string) => unwrap(client.POST("/api/v1/invitations/inspect", { body: { token } })),
  acceptInvitation: (token: string, body: AcceptInvitation) =>
    unwrap(client.POST("/api/v1/invitations/accept", { body: { token, ...body } })),

  // accounts
  accounts: () => unwrap(client.GET("/api/v1/accounts")),
  account: (id: Id) => unwrap(client.GET("/api/v1/accounts/{account_id}", { params: { path: { account_id: id } } })),
  invitations: () => unwrap(client.GET("/api/v1/invitations")),
  invite: (body: NewInvitation) => unwrap(client.POST("/api/v1/invitations", { body })),
  revokeInvitation: (id: Id) =>
    done(client.DELETE("/api/v1/invitations/{invitation_id}", { params: { path: { invitation_id: id } } })),
  changeAccount: async (id: Id, change: AccountChange) => {
    const path = { params: { path: { account_id: id } } };
    if (change.role)
      return await unwrap(client.PUT("/api/v1/accounts/{account_id}/role", { ...path, body: { role: change.role } }));
    if (change.disabled) return await unwrap(client.POST("/api/v1/accounts/{account_id}/disable", path));
    return await unwrap(client.POST("/api/v1/accounts/{account_id}/enable", path));
  },

  // household
  people: () => unwrap(client.GET("/api/v1/household/people")),
  person: (id: Id) =>
    unwrap(client.GET("/api/v1/household/people/{person_id}", { params: { path: { person_id: id } } })),

  // journal
  journal: (filters: JournalFilters, before?: number, signal?: AbortSignal, limit?: number) =>
    unwrap(client.GET("/api/v1/journal", { params: { query: { ...filters, before, limit } }, signal })),
  journalFacets: (filters: JournalFilters, signal?: AbortSignal) =>
    unwrap(client.GET("/api/v1/journal/facets", { params: { query: filters }, signal })),
  journalEvent: (position: number) =>
    unwrap(client.GET("/api/v1/journal/{position}", { params: { path: { position } } })),

  // notifications on the caller's devices
  push: () => unwrap(client.GET("/api/v1/push")),
  pushDevices: () => unwrap(client.GET("/api/v1/push/devices")),
  addPushDevice: (device: NewPushDevice) => unwrap(client.POST("/api/v1/push/devices", { body: device })),
  removePushDevice: (id: string) =>
    done(client.DELETE("/api/v1/push/devices/{device_id}", { params: { path: { device_id: id } } })),
  /** The thread is in front of the person: nothing rings on their devices for a while. */
  /** Whether the thread is in front of the person on the page of this live stream (`hello.stream`). */
  viewing: (stream: string, viewing: boolean) =>
    done(client.PUT("/api/v1/live/{stream}/viewing", { params: { path: { stream } }, body: { viewing } })),

  // system
  system: () => unwrap(client.GET("/api/v1/system")),
  executors: () => unwrap(client.GET("/api/v1/executors")),
  /** A new key for the executor, replacing its last: this answer is the only place it is shown. */
  issueExecutorKey: (name: string) =>
    unwrap(client.POST("/api/v1/executors/{name}/key", { params: { path: { name } } })),
  revokeExecutorKey: (name: string) =>
    done(client.DELETE("/api/v1/executors/{name}/key", { params: { path: { name } } })),
  updates: () => unwrap(client.GET("/api/v1/system/updates")),
  /** Installs the newest release where Nestor runs, then restarts on it: a person's confirmed action. */
  installUpdate: (version: string) =>
    unwrap(client.POST("/api/v1/system/updates/install", { body: { version, confirm: true } })),
  /** Asks for a restart: always a person's explicit, confirmed action. */
  restart: () => done(client.POST("/api/v1/system/restart", { body: { confirm: true } })),
  /** Whether the instance answers at all (outside the API: it is up before a session is). */
  health: async (signal?: AbortSignal) => {
    try {
      return (await globalThis.fetch("/health", { cache: "no-store", signal })).ok;
    } catch {
      return false;
    }
  },

  // the agent
  activity: (signal?: AbortSignal) => unwrap(client.GET("/api/v1/agent/activity", { signal })),
  initiative: (signal?: AbortSignal) => unwrap(client.GET("/api/v1/agent/initiative", { signal })),

  // configuration
  configSchema: () => unwrap(client.GET("/api/v1/config/schema")),
  config: () => unwrap(client.GET("/api/v1/config")),
  previewConfig: (document: ConfigDocument, signal?: AbortSignal) =>
    unwrap(client.POST("/api/v1/config/preview", { body: { document }, signal })),
  writeConfig: (document: ConfigDocument) => unwrap(client.PUT("/api/v1/config", { body: { document } })),
  configHistory: () => unwrap(client.GET("/api/v1/config/history")),
  configVersion: (id: Id) =>
    unwrap(client.GET("/api/v1/config/history/{entry_id}", { params: { path: { entry_id: id } } })),
  restoreConfig: (id: Id) =>
    unwrap(client.POST("/api/v1/config/history/{entry_id}/restore", { params: { path: { entry_id: id } } })),
  secrets: () => unwrap(client.GET("/api/v1/config/secrets")),
  setSecret: (name: string, value: string) =>
    unwrap(client.PUT("/api/v1/config/secrets/{name}", { params: { path: { name } }, body: { value } })),
  deleteSecret: (name: string, force = false) =>
    done(client.DELETE("/api/v1/config/secrets/{name}", { params: { path: { name }, query: { force } } })),

  // connectors and connections
  connectors: () => unwrap(client.GET("/api/v1/connectors")),
  connector: (kind: string) => unwrap(client.GET("/api/v1/connectors/{kind}", { params: { path: { kind } } })),
  setClient: (kind: string, body: OAuthClient) =>
    unwrap(client.PUT("/api/v1/connectors/{kind}/client", { params: { path: { kind } }, body })),
  /**
   * OAuth answers with the provider's consent page; a service found by its address (a remote MCP server) is asked
   * how first, and may connect at once; other connectors connect at once.
   */
  connect: async (kind: string, request: ConnectRequest, auth: Connector["auth"]): Promise<ConnectResult> => {
    const path = { params: { path: { kind } } };
    if (auth === "oauth2" || auth === "discovered") {
      const begun = await unwrap(
        client.POST("/api/v1/connectors/{kind}/authorizations", {
          ...path,
          body: {
            person: request.person,
            replaces: request.replaces,
            values: auth === "discovered" ? request.values : {},
          },
        }),
      );
      if (begun.connection) return { kind: "connected", connection: begun.connection };
      return { kind: "redirect", url: begun.authorize_url ?? "" };
    }
    const made = await unwrap(client.POST("/api/v1/connectors/{kind}/connections", { ...path, body: request }));
    return { kind: "connected", connection: made };
  },
  connections: () => unwrap(client.GET("/api/v1/connections")),
  connection: (id: Id) =>
    unwrap(client.GET("/api/v1/connections/{connection_id}", { params: { path: { connection_id: id } } })),
  configureTools: (id: Id, body: ToolSettings) =>
    unwrap(client.PATCH("/api/v1/connections/{connection_id}", { params: { path: { connection_id: id } }, body })),
  disconnect: (id: Id) =>
    done(client.DELETE("/api/v1/connections/{connection_id}", { params: { path: { connection_id: id } } })),

  // satellites
  satellites: () => unwrap(client.GET("/api/v1/satellites")),
  pairingMethods: () => unwrap(client.GET("/api/v1/satellites/pairing-methods")),
  startAddition: (body: NewAddition) => unwrap(client.POST("/api/v1/satellites/additions", { body })),
  addition: (id: Id, signal?: AbortSignal) =>
    unwrap(client.GET("/api/v1/satellites/additions/{addition_id}", { params: { path: { addition_id: id } }, signal })),
  cancelAddition: (id: Id) =>
    done(client.DELETE("/api/v1/satellites/additions/{addition_id}", { params: { path: { addition_id: id } } })),
  identifyPending: (pairing: Id) =>
    done(
      client.POST("/api/v1/satellites/pending/{pairing_id}/identify", { params: { path: { pairing_id: pairing } } }),
    ),
  identify: (device: string) =>
    done(client.POST("/api/v1/satellites/{device_id}/identify", { params: { path: { device_id: device } } })),
  /** Asks a connected satellite to install the newer version it reported; answers that version. */
  updateSatellite: async (device: string) =>
    (await unwrap(client.POST("/api/v1/satellites/{device_id}/update", { params: { path: { device_id: device } } })))
      .version,
  satellite: (device: string) =>
    unwrap(client.GET("/api/v1/satellites/{device_id}", { params: { path: { device_id: device } } })),
  approve: (pairing: Id, body: Approval) =>
    unwrap(client.POST("/api/v1/satellites/approvals", { body: { ...body, pairing_id: pairing } })),
  revoke: (device: string) =>
    done(client.DELETE("/api/v1/satellites/{device_id}", { params: { path: { device_id: device } } })),

  // the household's wake word
  wakeWord: () => unwrap(client.GET("/api/v1/wake-word")),
  setWakeWord: (body: WakeWordChange) => unwrap(client.PUT("/api/v1/wake-word", { body })),
  /** A model trained for the word, in its format, sent as the file it is. */
  uploadWakeModel: (format: string, model: File) =>
    unwrap(
      client.PUT("/api/v1/wake-word/model", {
        params: { query: { format } },
        ...raw(model, "application/octet-stream"),
      }),
    ),
  removeWakeModel: () => unwrap(client.DELETE("/api/v1/wake-word/model")),
  // watching and calling through satellites
  mediaDevices: () => unwrap(client.GET("/api/v1/media/devices")),
  /** The ICE servers this browser gathers with, credentials of its own included: asked before each offer. */
  mediaIce: () => unwrap(client.GET("/api/v1/media/ice")),
  /** Watches or calls through a device from the browser's WebRTC offer; answers the session and its answer. */
  openMediaSession: (device: string, purpose: MediaPurpose, offer: string) =>
    unwrap(
      client.POST("/api/v1/satellites/{device_id}/media/sessions", {
        params: { path: { device_id: device } },
        body: { purpose, sdp: offer, type: "offer" },
      }),
    ),
  /** Ends a session; `keepalive` lets it leave with a page that closes. */
  closeMediaSession: (session: string, keepalive = false) =>
    done(
      client.DELETE("/api/v1/media/sessions/{session_id}", { params: { path: { session_id: session } }, keepalive }),
    ),
  /** A still picture of what the device films now, as a JPEG, with the name the server gives the file. */
  snapshot: async (device: string): Promise<{ blob: Blob; name: string | null }> => {
    let name: string | null = null;
    const blob = await unwrap(
      client
        .POST("/api/v1/satellites/{device_id}/media/snapshot", {
          params: { path: { device_id: device } },
          parseAs: "blob",
        })
        .then((result) => {
          name = attachmentName(result.response);
          return result;
        }),
    );
    return { blob: blob as Blob, name };
  },
  setAnswers: (device: string, awaits: boolean) =>
    done(
      client.PUT("/api/v1/satellites/{device_id}/answers", {
        params: { path: { device_id: device } },
        body: { awaits },
      }),
    ),
  setMediaAccess: (device: string, body: MediaAccessChange) =>
    unwrap(
      client.PUT("/api/v1/satellites/{device_id}/media/access", { params: { path: { device_id: device } }, body }),
    ),

  // voices
  voice: (person: Id) =>
    unwrap(client.GET("/api/v1/household/people/{person_id}/voice", { params: { path: { person_id: person } } })),
  startRecording: (person: Id, learning: boolean) =>
    unwrap(
      client.POST("/api/v1/household/people/{person_id}/voice/recording", {
        params: { path: { person_id: person } },
        body: { learning },
      }),
    ),
  sayPhrase: (recording: Id, phrase: number, audio: ArrayBuffer) =>
    unwrap(
      client.PUT("/api/v1/voice/recordings/{recording_id}/phrases/{phrase}", {
        params: { path: { recording_id: recording, phrase } },
        ...raw(audio, "audio/wav"),
      }),
    ),
  finishRecording: (recording: Id) =>
    unwrap(
      client.POST("/api/v1/voice/recordings/{recording_id}/finish", { params: { path: { recording_id: recording } } }),
    ),
  abandonRecording: (recording: Id) =>
    done(client.DELETE("/api/v1/voice/recordings/{recording_id}", { params: { path: { recording_id: recording } } })),
  hear: (audio: ArrayBuffer) => unwrap(client.POST("/api/v1/voice/hear", raw(audio, "audio/wav"))),
  setVoiceLearning: (person: Id, learning: boolean) =>
    unwrap(
      client.PUT("/api/v1/household/people/{person_id}/voice/learning", {
        params: { path: { person_id: person } },
        body: { learning },
      }),
    ),
  forgetVoice: (person: Id, learnedOnly = false) =>
    unwrap(
      client.DELETE("/api/v1/household/people/{person_id}/voice", {
        params: { path: { person_id: person }, query: { learned_only: learnedOnly } },
      }),
    ),

  // what Nestor costs
  usageSummary: (query: UsageQuery) => unwrap(client.GET("/api/v1/usage/summary", { params: { query } })),
  usageSeries: (query: UsageQuery & { by?: UsageDimension | null }) =>
    unwrap(client.GET("/api/v1/usage/series", { params: { query } })),
  usageGroups: (query: UsageQuery & { by: UsageDimension }) =>
    unwrap(client.GET("/api/v1/usage/groups", { params: { query } })),
  usageRhythm: (query: UsageQuery) => unwrap(client.GET("/api/v1/usage/rhythm", { params: { query } })),
  usageCalls: (query: UsageQuery & { before?: number | null; limit?: number }) =>
    unwrap(client.GET("/api/v1/usage/calls", { params: { query } })),
  usagePrices: () => unwrap(client.GET("/api/v1/usage/prices")),

  // tasks, alerts, memories
  tasks: (archived = false) => unwrap(client.GET("/api/v1/tasks", { params: { query: { archived } } })),
  task: (id: Id) => unwrap(client.GET("/api/v1/tasks/{task_id}", { params: { path: { task_id: id } } })),
  directTask: (id: Id, text: string) =>
    unwrap(client.POST("/api/v1/tasks/{task_id}/instructions", { params: { path: { task_id: id } }, body: { text } })),
  stopTask: (id: Id) => unwrap(client.POST("/api/v1/tasks/{task_id}/stop", { params: { path: { task_id: id } } })),
  renameTask: (id: Id, title: string) =>
    unwrap(client.PATCH("/api/v1/tasks/{task_id}", { params: { path: { task_id: id } }, body: { title } })),
  archiveTask: (id: Id) =>
    unwrap(client.POST("/api/v1/tasks/{task_id}/archive", { params: { path: { task_id: id } } })),
  alerts: () => unwrap(client.GET("/api/v1/alerts")),
  alert: (id: Id) => unwrap(client.GET("/api/v1/alerts/{alert_id}", { params: { path: { alert_id: id } } })),
  endDoNotDisturb: (id: Id) =>
    done(
      client.POST("/api/v1/agent/do-not-disturb/{do_not_disturb_id}/end", {
        params: { path: { do_not_disturb_id: id } },
      }),
    ),
  cancelAlert: (id: Id) =>
    done(client.POST("/api/v1/alerts/{alert_id}/cancel", { params: { path: { alert_id: id } } })),
  messages: () => unwrap(client.GET("/api/v1/messages")),

  // the thread with the agent; what happens in it comes on the live stream
  chat: (before: number | null, limit?: number) =>
    unwrap(client.GET("/api/v1/chat", { params: { query: { before, limit } } })),
  chatUnread: () => unwrap(client.GET("/api/v1/chat/unread")),
  markChatSeen: (position: number) => unwrap(client.POST("/api/v1/chat/seen", { body: { position } })),
  mentions: () => unwrap(client.GET("/api/v1/chat/mentions")),
  sendChat: (body: ChatMessageIn) => unwrap(client.POST("/api/v1/chat/messages", { body })),
  stopChat: () => done(client.POST("/api/v1/chat/stop")),
  reactInChat: (position: number, emoji: string | null) =>
    emoji === null
      ? done(client.DELETE("/api/v1/chat/messages/{position}/reaction", { params: { path: { position } } }))
      : done(
          client.PUT("/api/v1/chat/messages/{position}/reaction", { params: { path: { position } }, body: { emoji } }),
        ),
  confirmations: () => unwrap(client.GET("/api/v1/confirmations")),
  answerConfirmation: (id: Id, approved: boolean) =>
    unwrap(
      client.POST("/api/v1/confirmations/{confirmation_id}/answer", {
        params: { path: { confirmation_id: id } },
        body: { approved },
      }),
    ),
  home: () => unwrap(client.GET("/api/v1/home")),
  memories: (query: MemoryQuery) => unwrap(client.GET("/api/v1/memories", { params: { query } })),
  correctMemory: (id: Id, text: string) =>
    unwrap(client.PATCH("/api/v1/memories/{memory_id}", { params: { path: { memory_id: id } }, body: { text } })),
  forgetMemory: (id: Id) =>
    done(client.DELETE("/api/v1/memories/{memory_id}", { params: { path: { memory_id: id } } })),
  moveMemory: (id: Id, place: string) =>
    unwrap(client.POST("/api/v1/memories/{memory_id}/move", { params: { path: { memory_id: id } }, body: { place } })),
  retiredMemories: () => unwrap(client.GET("/api/v1/memories/retired")),
};

export type Api = typeof api;
