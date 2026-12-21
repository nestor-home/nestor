/** TanStack Query keys and options: screens ask for data through these, never through `api` directly. */
import {
  type InfiniteData,
  infiniteQueryOptions,
  keepPreviousData,
  queryOptions,
  skipToken,
} from "@tanstack/react-query";
import { setCsrfToken } from "./client";
import { api } from "./resources";
import type {
  ChatMessage,
  ChatThread,
  ChatUnread,
  Id,
  JournalFilters,
  MemoryQuery,
  UsageDimension,
  UsageQuery,
} from "./types";

export const keys = {
  me: ["me"] as const,
  people: ["people"] as const,
  person: (id: Id) => ["people", id] as const,
  voice: (id: Id) => ["people", id, "voice"] as const,
  accounts: ["accounts"] as const,
  account: (id: Id) => ["accounts", id] as const,
  invitations: ["invitations"] as const,
  invitation: (token: string) => ["invitation", token] as const,
  journal: (filters: JournalFilters) => ["journal", filters] as const,
  journalFacets: (filters: JournalFilters) => ["journal", "facets", filters] as const,
  journalEvent: (position: number) => ["journal", "event", position] as const,
  system: ["system"] as const,
  updates: ["system", "updates"] as const,
  executors: ["executors"] as const,
  push: ["push"] as const,
  pushDevices: ["push", "devices"] as const,
  connectors: ["connectors"] as const,
  connector: (kind: string) => ["connectors", kind] as const,
  connections: ["connections"] as const,
  connection: (id: Id) => ["connections", id] as const,
  satellites: ["satellites"] as const,
  satellite: (id: string) => ["satellites", id] as const,
  pairingMethods: ["satellites", "pairing-methods"] as const,
  wakeWord: ["satellites", "wake-word"] as const,
  addition: (id: Id) => ["satellites", "additions", id] as const,
  mediaDevices: ["media", "devices"] as const,
  tasks: ["tasks"] as const,
  archivedTasks: ["tasks", "archived"] as const,
  task: (id: Id) => ["tasks", id] as const,
  alerts: ["alerts"] as const,
  alert: (id: Id) => ["alerts", id] as const,
  messages: ["messages"] as const,
  confirmations: ["confirmations"] as const,
  home: ["home"] as const,
  activity: ["agent", "activity"] as const,
  initiative: ["agent", "initiative"] as const,
  config: ["config"] as const,
  configSchema: ["config", "schema"] as const,
  configHistory: ["config", "history"] as const,
  configVersion: (id: Id) => ["config", "history", id] as const,
  secrets: ["config", "secrets"] as const,
  allMemories: ["memories"] as const,
  memories: (query: MemoryQuery) => ["memories", query] as const,
  retired: ["memories", "retired"] as const,
  chat: ["chat", "thread"] as const,
  chatUnread: ["chat", "unread"] as const,
  chatLive: ["chat", "live"] as const,
  mentions: ["chat", "mentions"] as const,
  usage: (part: string, query: object) => ["usage", part, query] as const,
  usagePrices: ["usage", "prices"] as const,
};

export const meQuery = queryOptions({
  queryKey: keys.me,
  queryFn: async ({ signal }) => {
    const me = await api.me(signal);
    setCsrfToken(me.csrf_token);
    return me;
  },
  staleTime: 60_000,
  retry: false,
});

export const peopleQuery = queryOptions({ queryKey: keys.people, queryFn: api.people, staleTime: 30_000 });
export const personQuery = (id: Id) => queryOptions({ queryKey: keys.person(id), queryFn: () => api.person(id) });
export const voiceQuery = (id: Id) =>
  queryOptions({ queryKey: keys.voice(id), queryFn: () => api.voice(id), retry: false });
export const accountsQuery = queryOptions({ queryKey: keys.accounts, queryFn: api.accounts });
export const accountQuery = (id: Id) => queryOptions({ queryKey: keys.account(id), queryFn: () => api.account(id) });
export const invitationsQuery = queryOptions({ queryKey: keys.invitations, queryFn: api.invitations });
export const invitationQuery = (token: string) =>
  queryOptions({ queryKey: keys.invitation(token), queryFn: () => api.invitation(token), retry: false });

export const journalQuery = (filters: JournalFilters) =>
  infiniteQueryOptions({
    queryKey: keys.journal(filters),
    queryFn: ({ pageParam, signal }) => api.journal(filters, pageParam, signal),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => last.next_before ?? undefined,
  });

export const journalFacetsQuery = (filters: JournalFilters) =>
  queryOptions({
    queryKey: keys.journalFacets(filters),
    queryFn: ({ signal }) => api.journalFacets(filters, signal),
    placeholderData: (previous) => previous, // counts change in place instead of blinking
  });

/** A short list of the latest matching items (overview, related activity). */
export const journalLatestQuery = (filters: JournalFilters, limit = 8) =>
  queryOptions({
    queryKey: ["journal", "latest", filters, limit] as const,
    queryFn: ({ signal }) => api.journal(filters, undefined, signal, limit),
  });

export const journalEventQuery = (position: number) =>
  queryOptions({ queryKey: keys.journalEvent(position), queryFn: () => api.journalEvent(position) });

export const systemQuery = queryOptions({ queryKey: keys.system, queryFn: api.system, refetchInterval: 15_000 });

export const executorsQuery = queryOptions({ queryKey: keys.executors, queryFn: api.executors });
export const pushQuery = queryOptions({ queryKey: keys.push, queryFn: api.push, staleTime: Infinity });
export const pushDevicesQuery = queryOptions({ queryKey: keys.pushDevices, queryFn: api.pushDevices });
/** The feed is read by Nestor once a day: asking hourly is plenty. */
export const updatesQuery = queryOptions({
  queryKey: keys.updates,
  queryFn: api.updates,
  staleTime: 3_600_000,
  refetchInterval: (q) => (q.state.data?.installing ? 1_000 : false), // an install runs on the server
});

export const connectorsQuery = queryOptions({ queryKey: keys.connectors, queryFn: api.connectors });
export const connectorQuery = (kind: string) =>
  queryOptions({ queryKey: keys.connector(kind), queryFn: () => api.connector(kind) });
export const connectionsQuery = queryOptions({ queryKey: keys.connections, queryFn: api.connections });
export const connectionQuery = (id: Id) =>
  queryOptions({ queryKey: keys.connection(id), queryFn: () => api.connection(id) });

export const satellitesQuery = queryOptions({
  queryKey: keys.satellites,
  queryFn: api.satellites,
  refetchInterval: 5_000, // a device asking to pair appears without reloading
});
export const wakeWordQuery = queryOptions({ queryKey: keys.wakeWord, queryFn: api.wakeWord });
export const pairingMethodsQuery = queryOptions({
  queryKey: keys.pairingMethods,
  queryFn: api.pairingMethods,
  staleTime: Number.POSITIVE_INFINITY,
});
/** An addition in progress, polled for its stage until it is over. */
export const additionQuery = (id: Id) =>
  queryOptions({
    queryKey: keys.addition(id),
    queryFn: ({ signal }) => api.addition(id, signal),
    refetchInterval: (q) => (q.state.data && !["waiting", "device_seen"].includes(q.state.data.stage) ? false : 1_500),
  });
/** The devices one may watch or call through; kept fresh by the live journal (connections, who may use each). */
/** The live journal refreshes it for whoever reads device connections there; a member reads only their own. */
export const mediaDevicesQuery = queryOptions({
  queryKey: keys.mediaDevices,
  queryFn: api.mediaDevices,
  refetchInterval: 30_000,
});
/** Kept fresh by the live journal (its connections and what it reports about its software). */
export const satelliteQuery = (id: string) =>
  queryOptions({ queryKey: keys.satellite(id), queryFn: () => api.satellite(id) });
export const tasksQuery = queryOptions({ queryKey: keys.tasks, queryFn: () => api.tasks(), refetchInterval: 5_000 });
/** The tasks put away: asked for only when someone opens them. */
export const archivedTasksQuery = queryOptions({ queryKey: keys.archivedTasks, queryFn: () => api.tasks(true) });
export const taskQuery = (id: Id) =>
  queryOptions({
    queryKey: keys.task(id),
    queryFn: () => api.task(id),
    refetchInterval: (q) => (q.state.data?.state === "working" ? 5_000 : false),
  });
export const alertsQuery = queryOptions({ queryKey: keys.alerts, queryFn: api.alerts, refetchInterval: 60_000 });
export const alertQuery = (id: Id) => queryOptions({ queryKey: keys.alert(id), queryFn: () => api.alert(id) });
/** The thread, a page at a time from the newest: the next page is the one before (`before`), none at its start. */
export const chatQuery = infiniteQueryOptions({
  queryKey: keys.chat,
  queryFn: ({ pageParam }) => api.chat(pageParam),
  initialPageParam: null as number | null,
  getNextPageParam: (page) => page.before,
  staleTime: Number.POSITIVE_INFINITY, // the live stream joins what is new to it, never reads every page again
  retry: false,
});
/** The thread's pages with the message `id` changed by `change`, wherever it is; as they were when none has it. */
export function updateMessage(
  data: InfiniteData<ChatThread>,
  id: string,
  change: (message: ChatMessage) => ChatMessage,
): InfiniteData<ChatThread> {
  return {
    ...data,
    pages: data.pages.map((page) =>
      page.messages.some((m) => m.id === id)
        ? { ...page, messages: page.messages.map((m) => (m.id === id ? change(m) : m)) }
        : page,
    ),
  };
}
/** Never fetched: the live stream's `read` events fill it (`ChatUnread`). */
export const chatUnreadQuery = queryOptions<ChatUnread>({ queryKey: keys.chatUnread, queryFn: skipToken });
export const mentionsQuery = queryOptions({ queryKey: keys.mentions, queryFn: api.mentions, staleTime: 300_000 });

export const messagesQuery = queryOptions({ queryKey: keys.messages, queryFn: api.messages, refetchInterval: 60_000 });
export const confirmationsQuery = queryOptions({
  queryKey: keys.confirmations,
  queryFn: api.confirmations,
  refetchInterval: 60_000,
});
export const homeQuery = queryOptions({ queryKey: keys.home, queryFn: api.home, refetchInterval: 60_000 });
export const memoriesQuery = (query: MemoryQuery) =>
  queryOptions({ queryKey: keys.memories(query), queryFn: () => api.memories(query) });
/** What the nightly upkeep and the ends of tasks retired lately; under `memories`, so a change to one refreshes it. */
export const retiredQuery = queryOptions({ queryKey: keys.retired, queryFn: api.retiredMemories });

/** Kept current by the stream's `activity` events; fetched once, and again after a reconnect. */
export const activityQuery = queryOptions({
  queryKey: keys.activity,
  queryFn: ({ signal }) => api.activity(signal),
  staleTime: Number.POSITIVE_INFINITY,
});
export const initiativeQuery = queryOptions({
  queryKey: keys.initiative,
  queryFn: ({ signal }) => api.initiative(signal),
  refetchInterval: 60_000,
});

export const configSchemaQuery = queryOptions({
  queryKey: keys.configSchema,
  queryFn: api.configSchema,
  staleTime: Number.POSITIVE_INFINITY, // the installed plugins only change with a restart
});
export const configQuery = queryOptions({ queryKey: keys.config, queryFn: api.config });
export const configHistoryQuery = queryOptions({ queryKey: keys.configHistory, queryFn: api.configHistory });
export const configVersionQuery = (id: Id) =>
  queryOptions({ queryKey: keys.configVersion(id), queryFn: () => api.configVersion(id) });
export const secretsQuery = queryOptions({ queryKey: keys.secrets, queryFn: api.secrets });

// -- what Nestor costs: a period is a name the server resolves, so a reading asks the same thing all day; it keeps
// the previous answer while the next loads, so that the charts hold their frame

export const usageSummaryQuery = (query: UsageQuery) =>
  queryOptions({
    queryKey: keys.usage("summary", query),
    queryFn: () => api.usageSummary(query),
    placeholderData: keepPreviousData,
  });
export const usageSeriesQuery = (query: UsageQuery & { by?: UsageDimension | null }) =>
  queryOptions({
    queryKey: keys.usage("series", query),
    queryFn: () => api.usageSeries(query),
    placeholderData: keepPreviousData,
  });
export const usageGroupsQuery = (query: UsageQuery & { by: UsageDimension }) =>
  queryOptions({
    queryKey: keys.usage("groups", query),
    queryFn: () => api.usageGroups(query),
    placeholderData: keepPreviousData,
  });
export const usageRhythmQuery = (query: UsageQuery) =>
  queryOptions({
    queryKey: keys.usage("rhythm", query),
    queryFn: () => api.usageRhythm(query),
    placeholderData: keepPreviousData,
  });
export const usageCallsQuery = (query: UsageQuery) =>
  infiniteQueryOptions({
    queryKey: keys.usage("calls", query),
    queryFn: ({ pageParam }) => api.usageCalls({ ...query, before: pageParam, limit: 15 }),
    initialPageParam: null as number | null,
    getNextPageParam: (page) => page.next_before,
  });
export const usagePricesQuery = queryOptions({
  queryKey: keys.usagePrices,
  queryFn: api.usagePrices,
  staleTime: 300_000,
});
