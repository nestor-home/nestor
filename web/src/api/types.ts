/**
 * The API v1 as screens read it: names for the schemas generated from `web/openapi.json`
 * (`pnpm api:generate`). Nothing here restates a server shape, so a change of the API breaks the
 * screens that read it. Types the server never sends (the admin's own state) live with their screens.
 */
import type { components, paths } from "./schema.gen";

type S = components["schemas"];

export type Id = string;

// -- who is using the admin -----------------------------------------------------------------------

export type Role = S["Role"];
export type Scope = S["Scope"];
export type Account = S["AccountOut"];
export type Agent = S["AgentOut"];
export type Me = S["MeOut"];
export type Credentials = S["LoginIn"];
export type Invitation = S["InvitationOut"];
export type InvitationCreated = S["InvitationCreated"];
export type InvitationPreview = S["InvitationPreview"];
export type NewInvitation = S["InvitationIn"];
export type AcceptInvitation = Omit<S["InvitationAcceptIn"], "token">;
export type Languages = S["LanguagesOut"];

// -- the household --------------------------------------------------------------------------------

export type PersonRef = S["PersonRef"];
export type Presence = S["PresenceOut"];
export type Person = S["PersonOut"];
export type Voice = S["VoiceOut"];
export type VoiceRecording = S["RecordingOut"];
export type PhraseProblem = S["Problem"];
export type PhraseVerdict = S["PhraseOut"];
export type Heard = S["HeardOut"];

// -- server-owned texts and the journal -----------------------------------------------------------

export type Message = S["MessageOut"];
export type Rendered = S["ReasonOut"]; // a message and its text in the reader's language
export type Tone = S["Tone"];
export type Kind = S["Kind"];
export type EventLinks = S["LinksOut"];
export type JournalItem = S["JournalItem"];
export type AttachmentKind = S["AttachmentKind"];
export type JournalEvent = S["JournalEntryOut"];
export type JournalPage = S["JournalPage"];
export type JournalFacets = S["JournalFacets"];
export type Facet = S["FacetOut"];
export type JournalFilters = Omit<NonNullable<Query<"/api/v1/journal">>, "before" | "limit">;

// -- connectors and connections -------------------------------------------------------------------

export type AuthKind = S["AuthKind"];
export type ConnectionStatus = S["Status"];
export type Risk = S["Risk"];
export type Connector = S["ConnectorOut"];
export type Connection = S["ConnectionOut"];
export type ConnectionDetail = S["ConnectionDetail"];
export type Tool = S["ToolOut"];
export type Service = S["ServiceOut"];
export type OAuthClient = S["ClientIn"];
export type ConnectRequest = S["SecretsIn"];
export type ToolSettings = S["ConnectionSettingsIn"];

// -- the home -------------------------------------------------------------------------------------

export type Home = S["HomeOut"];
export type HomeDevice = S["HomeDeviceOut"];
export type Granularity = S["Granularity"];
export type Suggest = S["Suggest"];

// -- satellites -----------------------------------------------------------------------------------

export type Capability = S["CapabilityOut"];
export type PairingMethodId = S["PairingMethod"];
export type PairingMethod = S["MethodOut"];
export type PairingMethods = S["MethodsOut"];
export type PairingRequest = S["PendingOut"];
export type Addition = S["AdditionOut"];
export type NewAddition = S["AdditionIn"];
export type StartedAddition = S["StartedOut"];
export type SatelliteUpdate = S["UpdateOut"];
export type Satellite = S["SatelliteOut"];
export type WakeWord = S["WakeWordOut"];
export type SatelliteWake = S["WakeOut"];
export type WakeEngine = S["WakeEngine"];
export type WakeSensitivity = S["WakeSensitivity"];
export type WakeWordChange = S["WakeWordIn"];
export type Satellites = S["SatellitesOut"];
export type Approval = Omit<S["ApprovalIn"], "pairing_id">;

// -- watching and calling through satellites -------------------------------------------------------

export type MediaPurpose = S["Purpose"];
export type MediaDevice = S["MediaDeviceOut"];
export type MediaDevices = S["MediaDevicesOut"];
export type MediaSession = S["MediaSessionOut"];
export type MediaIce = S["MediaIceOut"];
export type MediaAccess = S["MediaAccessOut"];
export type MediaAccessChange = S["MediaAccessIn"];
export type Privacy = S["PrivacyOut"];
export type QuietHours = S["QuietHoursIO"];
export type CameraOff = S["Off"];

// -- tasks, alerts, memories ---------------------------------------------------------------------

export type TaskState = S["TaskState"];
export type TurnStatus = S["TurnStatus"];
export type Task = S["TaskOut"];
export type TaskThread = S["TaskThreadOut"];
export type TaskTurn = S["TurnOut"];
export type TaskSteer = S["SteeredOut"];
export type TaskFile = S["TaskFileOut"];
export type Tasks = S["TasksOut"];
export type Alert = S["AlertOut"];
export type Alerts = S["AlertsOut"];
export type Ring = S["RingOut"];
export type Frequency = S["Frequency"];
export type Trigger = S["Trigger"];
export type Day = S["Day"];
export type PassedMessage = S["PassedMessageOut"];
export type Messages = S["MessagesOut"];
export type Confirmation = S["ConfirmationOut"];
export type Memory = S["MemoryOut"];
export type MemoryQuery = NonNullable<Query<"/api/v1/memories">>;
export type Place = S["PlaceOut"];
export type Shelf = S["Shelf"];
export type Retired = S["RetiredOut"];
export type Retirement = S["Retirement"];

// -- system ---------------------------------------------------------------------------------------

export type Health = S["Health"];
export type Component = S["ComponentOut"];
export type ChangeKind = S["ChangeKind"];
export type Release = S["ReleaseOut"];
export type Installation = S["InstallKind"];
export type Updates = S["UpdatesOut"];
export type SystemInfo = S["SystemOut"];
export type Executors = S["ExecutorsOut"];
export type ExecutorInfo = S["ExecutorOut"];
export type PushState = S["PushOut"];
export type PushDevice = S["PushDeviceOut"];
export type NewPushDevice = S["PushDeviceIn"];
export type NestorTools = S["NestorTools"];
export type IssuedKey = S["IssuedKeyOut"];

// -- the agent ------------------------------------------------------------------------------------

export type AgentActivity = S["AgentActivityOut"];
export type Initiative = S["InitiativeOut"];
export type DoNotDisturb = S["DoNotDisturbOut"];

// -- the admin's chat -----------------------------------------------------------------------------

export type ChatThread = S["ChatThreadOut"];
/** How far the thread was read, and what the agent wrote there since: the live stream's `read`. */
export type ChatUnread = Omit<S["LiveReadOut"], "type">;
export type ChatMessage = S["ChatMessageOut"];
export type ChatFile = S["ChatFileOut"];
export type ChatReaction = S["ChatReactionOut"];
export type ChatQuote = S["ChatQuoteOut"];
export type ChatFileIn = S["ChatFileIn"];
export type ChatMessageIn = S["ChatMessageIn"];
/** A message as the composer writes it: its id is given as it is sent. */
export type ChatDraft = Omit<ChatMessageIn, "id">;
/** One event of the live stream (`GET /live`), named by its `type`. */
export type LiveEvent = S["LiveEventOut"];
export type LiveHello = S["LiveHelloOut"];
export type LiveTyping = S["LiveTypingOut"];
export type LiveReaction = S["LiveReactionOut"];
export type Mention = S["MentionOut"];

// -- what Nestor costs -----------------------------------------------------------------------------

export type UsageDimension = S["Dimension"];
export type UsagePeriod = S["Period"];
export type UsageInterval = S["Interval"];
export type UsageUnit = S["Unit"];
export type CallPurpose = S["CallPurpose"];
export type CostBasis = S["CostBasis"];
export type CallOutcome = S["Outcome"];
export type UsageTotals = S["TotalsOut"];
export type UsageSpan = S["SpanOut"];
export type UsageSummary = S["SummaryOut"];
export type UsageGroup = S["GroupOut"];
export type UsageGroups = S["GroupsOut"];
export type UsagePoint = S["PointOut"];
export type UsageSeries = S["SeriesOut"];
export type UsageBeat = S["BeatOut"];
export type UsageRhythm = S["RhythmOut"];
export type UsageCall = S["CallOut"];
export type UsageCalls = S["CallsOut"];
export type ModelPrice = S["PriceOut"];
export type UsagePrices = S["PricesOut"];
/** What a reading asks for: a period of the household's clock and the values kept of each dimension (an empty value
 * keeps the calls without one). */
export type UsageQuery = NonNullable<Query<"/api/v1/usage/summary">>;

// -- configuration --------------------------------------------------------------------------------

export type ModelType = S["ModelType"];
export type ConfigSlot = S["SlotOut"];
export type ConfigSchema = S["ConfigSchemaOut"];
export type ConfigDocument = S["ConfigOut"]["document"];
export type ConfigState = S["ConfigOut"];
export type ConfigProblem = S["ProblemOut"];
export type ConfigChange = S["ChangeOut"];
export type ConfigDiff = S["DiffOut"];
export type ConfigPreview = S["PreviewOut"];
export type ConfigWritten = S["WrittenOut"];
export type HistoryEntry = S["HistoryEntryOut"];
export type HistoryDocument = S["HistoryDocumentOut"];
export type Secret = S["SecretOut"];

// -- errors ---------------------------------------------------------------------------------------

export type ErrorCode = S["ErrorDetail"]["code"];
export type ErrorBody = S["ErrorOut"];

type Query<P extends keyof paths> = paths[P] extends { get: { parameters: { query?: infer Q } } } ? Q : never;
