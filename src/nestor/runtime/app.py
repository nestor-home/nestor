"""Nestor assembled from a configuration: storage, journal, agent, tasks, channels, delivery."""

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncGenerator, Callable, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self, cast

from nestor import __version__
from nestor.adapters.docs import SiteDocumentation
from nestor.adapters.documents import FileReader
from nestor.adapters.i18n import FluentLocalizer, catalogue_dirs
from nestor.adapters.oauth import HttpxTokenEndpoint
from nestor.adapters.prices import LiteLLMCatalogue
from nestor.adapters.push import WebPushService
from nestor.adapters.releases import HttpReleaseFeed, PipInstaller, probe
from nestor.adapters.storage.file import FileBlobStore
from nestor.adapters.storage.sqlite import (
    GENERATE,
    SQLiteActivityStore,
    SQLiteDatabase,
    SQLiteEpisodeStore,
    SQLiteEventLog,
    SQLiteMemoryStore,
    SQLitePushSubscriptions,
    SQLiteReadMarks,
    SQLiteUsageStore,
    SQLiteVault,
    SQLiteVectorIndex,
    SQLiteVerifierStore,
)
from nestor.adapters.storage.sqlite.identity import SQLiteVoiceprintStore
from nestor.core import Component, ContractError, Model, ModelType, ProviderError
from nestor.core.i18n import Locale
from nestor.modules.accounts import Accounts
from nestor.modules.activity import ActivityMonitor
from nestor.modules.channels import Channel, ChatChannel, SpeechModel, TranscriptionModel, surfaces
from nestor.modules.cognition import Executor, FallingBack, LanguageModel, ToolCall
from nestor.modules.cognition.delegation import ExecutorKeys, NestorTools, TaskArchived
from nestor.modules.cognition.delegation.assistant import Delegation
from nestor.modules.cognition.delegation.service import TaskManager
from nestor.modules.cognition.embedding import EmbeddingModel
from nestor.modules.cognition.images import ImageModel, ImageTools
from nestor.modules.cognition.tools import Results, Toolbox, ToolContext, ToolProvider
from nestor.modules.connectors import ConnectedInbound, Connections, Connector, ConnectorTools, TokenEndpoint
from nestor.modules.conversation import (
    Agent,
    AgentSettings,
    Attachments,
    Compaction,
    Mentions,
    ModelChoice,
    RunningNotes,
    Speakers,
)
from nestor.modules.home import Home, HomeContext, HomeMentions, PresenceSource
from nestor.modules.household import Account, Household, Person, Reach, SharedAccount
from nestor.modules.identity import Departures, SpeakerModel, Voices
from nestor.modules.initiative import (
    AlertBook,
    AlertEnded,
    AlertKeeper,
    AlertTools,
    Courier,
    DeliveryPolicy,
    DoNotDisturbBook,
    DoNotDisturbTools,
    InboundEventSource,
    MessageBook,
    MessageTools,
    Messenger,
    QuietHours,
    Returns,
    Triage,
)
from nestor.modules.initiative.confirmations import Confirmations
from nestor.modules.journal import Journal
from nestor.modules.memory import Memories, SearchIndex, Tie, Ties, Upkeep
from nestor.modules.memory.assistant import MemoryTools
from nestor.modules.memory.episodes import Consolidator, Episodes
from nestor.modules.push import WebPush
from nestor.modules.satellites import LookTools, MediaSessions, Pairing, SatelliteHost, WakeWords
from nestor.modules.system import ReleaseFeed, RestartRequested, Updates
from nestor.modules.system.selfmap import AboutNestor
from nestor.modules.usage import Consumer, Ledger, Meter, PriceBook, PriceCatalogue, Rates, metered
from nestor.modules.web import WebSearch, WebSearchTools
from nestor.runtime.config import AdapterConfig, ComponentConfig, ConfigError, ModelConfig, NestorConfig, ProblemCode
from nestor.runtime.plugins import Family, Plugged, Registry, Services
from nestor.runtime.selfmap import survey

log = logging.getLogger("nestor")

SECRET_KEY = "NESTOR_SECRET_KEY"
MCP_PATH = "/mcp"  # Nestor's MCP server, on the admin's address
DATABASE = "nestor.db"
BLOBS = "blobs"  # what is too heavy for the journal, by content
WAKE_MODELS = "wake-models"  # the wake word's model files: their own store, dropped without touching other blobs
PRICES = "prices/litellm.json"  # the last copy of the public price list
CONFIGURED = "config"  # the source of a price the configuration sets


def database_path(data_dir: Path) -> Path:
    return data_dir / DATABASE


@dataclass(frozen=True)
class Backoff:
    """How a channel that stopped is served again: after `initial_s`, doubling up to `maximum_s` while it
    keeps failing; a run that lasted `healthy_after_s` starts over from `initial_s`."""

    initial_s: float = 1.0
    maximum_s: float = 60.0
    healthy_after_s: float = 60.0


class Nestor:
    """Build with `Nestor(config)`, then `async with nestor: await nestor.serve()`.

    `environ` is where secrets are read from (the process environment by default); `token_endpoint`
    replaces the HTTP OAuth client (tests use a fake provider), `release_feed` the one read over HTTP;
    `backoff` paces serving a channel again after it stopped.
    """

    def __init__(
        self,
        config: NestorConfig,
        registry: Registry | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        token_endpoint: TokenEndpoint | None = None,
        release_feed: ReleaseFeed | None = None,
        price_catalogue: PriceCatalogue | None = None,
        source: Path | None = None,
        backoff: Backoff | None = None,
    ) -> None:
        self.config = config
        self._backoff = backoff or Backoff()
        self.source = source  # the configuration file it was loaded from, when it was (the admin edits it)
        self.registry = registry = registry or Registry.installed()
        self.localizer = FluentLocalizer(catalogue_dirs(["nestor", *registry.packages()]), default=Locale("en"))
        self.ice = config.ice.servers()  # every live peer's, the admin's browser included
        services = Services(
            data_dir=config.data_dir,
            localizer=self.localizer,
            languages=config.persona.languages,
            ice=self.ice,
        )
        self.plugged: list[Plugged] = []  # every adapter built from the configuration, in build order
        environ = os.environ if environ is None else environ
        self.environ: Mapping[str, str] = environ

        self.database = SQLiteDatabase(database_path(config.data_dir))
        self.journal = Journal(SQLiteEventLog(self.database))
        self.restart = Restart(self.journal)
        self.household = _household(config)
        self.accounts = Accounts(
            self.journal, SQLiteVerifierStore(self.database), self.household, SQLiteActivityStore(self.database)
        )

        # what each call costs: the providers' word, the configuration's prices, the public list
        self.price_catalogue = price_catalogue or (
            LiteLLMCatalogue(config.data_dir / PRICES, url=config.prices.catalogue_url)
            if config.prices.catalogue
            else None
        )
        configured = {k: Rates.written(m.price.by_unit(), CONFIGURED) for k, m in config.models.items() if m.price}
        self.meter = Meter(self.journal, PriceBook(configured, self.price_catalogue))
        self.ledger = Ledger(self.journal, SQLiteUsageStore(self.database), config.persona.timezone)

        self.models = build_models(config, registry, services, self.plugged)
        # plugins get the models themselves (a voice pipeline runs their services); Nestor calls them counted
        services = replace(services, models=lambda key, wanted, path: chosen(self.models, key, wanted, path))
        self.consumers = [  # what the ledger prices: each model of `models`, named by the brand that bills it
            Consumer(
                key=key,
                kind=built.type,
                provider=built.brand or config.models[key].provider,
                model=built.details().get("model"),  # to price it when its provider names none
                local=built.local,
            )
            for key, built in self.models.items()
        ]
        models = {c.key: metered(self.models[c.key], c, self.meter) for c in self.consumers}
        roles = config.roles([k for k, m in config.models.items() if m.type is ModelType.LANGUAGE])

        answering: dict[str, LanguageModel] = {}

        def model(role: str, key: str) -> LanguageModel:
            """The model of a role, with those that answer when it fails (one per key, whatever its roles)."""
            first = chosen(models, key, LanguageModel, tuple(role.split(".")))
            if key not in answering:
                fallbacks = [(k, chosen(models, k, LanguageModel, ("models", k))) for k in config.chain(key)[1:]]
                answering[key] = FallingBack([(key, first), *fallbacks], self.journal) if fallbacks else first
            return answering[key]

        hearing, voicing = config.voice_messages()
        drawing = config.images()

        def optional[M: Model](key: str | None, wanted: type[M], role: str) -> M | None:
            return chosen(models, key, wanted, ("agent", role)) if key else None

        self.executors = build_each(
            config.executors, "executors", Family.EXECUTOR, Executor, registry, services, self.plugged
        )
        self.channels = build_each(
            config.channels, "channels", Family.CHANNEL, Channel, registry, services, self.plugged
        )
        if len({c.channel_id for c in self.channels}) != len(self.channels):
            raise ContractError("two channels have the same name: give each a distinct `name`")
        # where each person is written to: their `reach`, else their thread on the web once they have an account
        self.reach = Reach(
            thread=self.chat.thread if self.chat else None,
            signed_up=lambda person: self.accounts.of_person(person) is not None,
        )
        self.read_marks = SQLiteReadMarks(self.database)  # how far each account read its thread
        # tool providers and search engines, in the configuration's order
        self.tools = build_each(config.tools, "tools", Family.TOOLS, Component, registry, services, self.plugged)
        offered = offered_tools(self.tools)
        self.inbound = build_each(
            config.inbound, "inbound", Family.INBOUND, InboundEventSource, registry, services, self.plugged
        )
        self.home = (
            _build(self.plugged, registry, Family.HOME, config.home, "home", ("home",), services, Home)
            if config.home
            else None
        )
        self.presence: PresenceSource | None = self.home.presence if self.home else None

        self.connectors = _connectors(self.plugged, registry, config, services)
        self.token_endpoint: TokenEndpoint | None = None
        self.connections: Connections | None = None
        connected: list[InboundEventSource] = []
        secret = environ.get(SECRET_KEY)
        # the vault: connectors' tokens and the configuration's secrets; without the instance key, neither
        self.vault = SQLiteVault(self.database, secret) if secret else None
        if self.connectors:
            if self.vault is None:
                raise ConfigError(
                    f"{SECRET_KEY} is not set: connectors keep their tokens encrypted with it. Generate one with "
                    f"{GENERATE} and set it in the environment or the .env next to the configuration, never in the "
                    "configuration file"
                )
            self.token_endpoint = token_endpoint or HttpxTokenEndpoint()
            self.connections = Connections(self.journal, self.vault, self.token_endpoint, self.connectors)
            inbound = ConnectedInbound(self.connections)
            connected = [inbound] if inbound.kinds else []
        self.sources = [*self.inbound, *connected]

        self.pairing = Pairing(self.journal)
        installation = probe()
        self.updates = (
            Updates(
                release_feed or HttpReleaseFeed(config.updates.feed),
                __version__,
                self.journal,
                self.restart.ask,
                installation,
                installer=PipInstaller.found(source, __version__) if source and installation.installable else None,
            )
            if config.updates.check
            else None
        )
        self.blobs = FileBlobStore(config.data_dir / BLOBS)
        self.wake_words = WakeWords(
            self.journal, FileBlobStore(config.data_dir / WAKE_MODELS), default=config.persona.name
        )
        for channel in self.channels:
            if isinstance(channel, SatelliteHost):
                channel.host_satellites(self.pairing, self.journal, self.wake_words)
        # watching and calling through the devices, when a host relays their media (aiortc, the `media` extra)
        relays = (relay for c in self.channels if isinstance(c, SatelliteHost) and (relay := c.media_relay()))
        relay = next(relays, None)
        self.media = (
            MediaSessions(
                self.journal,
                self.pairing,
                relay,
                self.blobs,
                presence=self.presence,
                household=[p.id for p in self.household.people],
                timezone=config.persona.timezone,
            )
            if relay
            else None
        )
        # executors reach Nestor's MCP server where the admin is: its public address, and keys kept in the vault
        public_url = config.admin.public_url if config.admin else None
        # what Nestor writes on a person's thread rings on their devices; its key is kept in the vault
        self.push_service = WebPushService(self.vault, public_url=public_url) if self.vault is not None else None
        self.push = WebPush(
            self.journal,
            SQLitePushSubscriptions(self.database),
            self.push_service,
            web=self.chat,
            account_of=self.accounts.of_person,
            localizer=self.localizer,
            locale=config.persona.locale,
            title=config.persona.name,
        )
        self.executor_keys: ExecutorKeys | None = None
        if public_url and self.vault is not None:
            url = f"{public_url.rstrip('/')}{MCP_PATH}"
            self.executor_keys = ExecutorKeys(self.journal, self.vault, url, [e.name for e in self.executors])
        elif wanting := [e.name for e in self.executors if e.nestor_tools is not NestorTools.NONE]:
            log.warning(
                "%s would use Nestor's tools, which need the admin's public_url and NESTOR_SECRET_KEY: they work "
                "without them",
                ", ".join(wanting),
            )
        self.tasks = TaskManager(self.journal, self.executors, blobs=self.blobs, keys=self.executor_keys)
        delegation = Delegation(self.tasks)
        embedder = (
            chosen(models, config.memory.embedder, EmbeddingModel, ("memory", "embedder"))
            if config.memory.embedder
            else None
        )
        voice_model = (
            chosen(models, config.voices.embedder, SpeakerModel, ("voices", "embedder"))
            if config.voices.embedder
            else None
        )
        self.voiceprints = SQLiteVoiceprintStore(self.database)
        self.voices = (
            Voices(voice_model, self.voiceprints, self.journal, settings=config.voices.settings())
            if voice_model is not None
            else None
        )
        self.speakers = Speakers(self.journal, self.household, self.voices, wait_s=config.voices.wait_s)
        self.memories, self.episodes, self._memory_parts = assemble_memories(
            self.journal, self.database, embedder, query_timeout_s=config.memory.query_timeout_s
        )
        recall = config.memory.recall()
        self.alert_book = AlertBook(self.journal, self.sources, timezone=config.persona.timezone)
        self.memory_ties = Ties(
            self.journal,
            self.memories,
            [
                Tie("task", TaskArchived, lambda e: e.task_id, self.tasks.running),
                Tie("alert", AlertEnded, lambda e: e.alert_id, lambda alert_id: alert_id in self.alert_book.alerts),
            ],
        )
        self.memory_tools = memory = MemoryTools(
            self.memories,
            self.episodes,
            self.household,
            self.journal,
            assistant=config.persona.name,
            timezone=config.persona.timezone,
            recall=recall,
            ties=self.memory_ties,
            notes=lambda task, person: found.notes if (found := self.tasks.visible(task, person)) else None,
        )
        alert_tools = AlertTools(self.alert_book)
        self.do_not_disturb = DoNotDisturbBook(self.journal)
        quiet_tools = DoNotDisturbTools(
            self.do_not_disturb,
            rooms=lambda: frozenset(s.room for s in self.pairing.satellites()),
            timezone=config.persona.timezone,
        )
        self.message_book = MessageBook(self.journal)
        kinds = {p.name: p.id for p in self.plugged if p.family is Family.CHANNEL}  # `Bot Mathis` is a `telegram`
        message_tools = MessageTools(self.message_book, self.household, channels=kinds, reach=self.reach)
        self.connector_tools = connector_tools = [ConnectorTools(self.connections)] if self.connections else []
        self.confirmations = Confirmations(self.journal, self.household, self.message_book)
        # what it is made of, read online where its documentation is
        self.documentation = SiteDocumentation()
        about = AboutNestor(survey(registry, self.plugged), self.documentation)
        rooms_on = frozenset(c.channel_id for c in self.channels if isinstance(c, SatelliteHost))
        self.toolbox = toolbox = Toolbox(
            self.journal,
            providers=[
                self.speakers,
                delegation,
                memory,
                alert_tools,
                quiet_tools,
                message_tools,
                self.confirmations,
                about,
                *offered,
                *([self.home.tools] if self.home and self.home.tools else []),
                *connector_tools,
                *(t for c in self.channels if isinstance(c, SatelliteHost) for t in c.tool_providers()),
                *([ImageTools(images)] if (images := optional(drawing, ImageModel, "images")) else []),
                *([LookTools(self.media, self.accounts, rooms_on=rooms_on)] if self.media else []),
            ],
            in_writing=self.confirmations,
            results=(results := Results(self.journal, self.blobs, budget=config.agent.tool_result_chars)),
            blobs=self.blobs,
        )
        home_context = HomeContext(self.home, self.household, self._satellites) if self.home else None
        self.agent = Agent(
            models=ModelChoice(
                spoken=model("agent.spoken", roles["spoken"]),
                written=model("agent.written", roles["written"]),
            ),
            persona=config.persona.to_persona(version=__version__),
            journal=self.journal,
            household=self.household,
            toolbox=toolbox,
            surfaces=surfaces(self.channels),
            presence=home_context,
            context=[
                *([home_context] if home_context else []),
                delegation,
                memory,
                alert_tools,
                quiet_tools,
                message_tools,
                self.confirmations,
                about,
                RunningNotes(
                    lambda: dict.fromkeys(
                        [*(p.component for p in self.plugged if isinstance(p.component, Component)), *offered]
                    )
                ),
            ],
            speakers=self.speakers,
            mentions=Mentions(
                [message_tools, *([HomeMentions(self.home)] if self.home else []), delegation, *connector_tools]
            ),
            attachments=Attachments(
                self.blobs,
                transcription=optional(hearing, TranscriptionModel, "transcription"),
                speech=optional(voicing, SpeechModel, "speech"),
                documents=(FileReader(), results),
            ),
            commands=self.home.commands if self.home else None,
            addressed=model("agent.addressed", config.agent.addressed) if config.agent.addressed else None,
            settings=AgentSettings(
                spoken_tool_wait_s=config.agent.spoken_tool_wait_s,
                written_tool_wait_s=config.agent.written_tool_wait_s,
                addressed_wait_s=config.agent.addressed_wait_s,
                history_events=config.agent.history_events,
                compact_after_events=config.agent.compact_after_events,
                compact_keeps_events=config.agent.compact_keeps_events,
            ),
        )
        initiative = config.initiative
        quiet_hours = QuietHours.parse(initiative.quiet_hours) if initiative.quiet_hours else None
        self.courier = Courier(
            self.journal,
            self.agent,
            self.channels,
            policy=DeliveryPolicy(
                quiet_hours=quiet_hours,
                main_room=initiative.main_room,
                timezone=config.persona.timezone,
            ),
            reach=self.reach,
            presence=self.presence,
            silenced=self.do_not_disturb.silenced,
            follow_up_after_s=initiative.follow_up_after_s,
        )

        async def confirmed(call: ToolCall, context: ToolContext) -> str:
            return (await toolbox.call(call, context, confirmed=True)).output

        self.confirmations.attach(self.courier, confirmed)
        self.returns = Returns(self.journal, self.household, self.courier, self.tasks)
        self.messenger = Messenger(self.message_book, self.household, self.courier)
        self.alerts = AlertKeeper(
            self.alert_book,
            self.household,
            self.courier,
            Triage(model("alerts.model", roles["alerts"]), language=config.persona.locale),
            self.sources,
        )
        self.consolidator = Consolidator(
            self.journal,
            model("memory.consolidation", roles["consolidation"]),
            self.memories,
            self.episodes,
            self.household,
            over_after_s=self.agent.conversations.over_after_s,
            assistant=config.persona.name,
            language=config.persona.locale,
            timezone=config.persona.timezone,
            known_chars=config.memory.shown_chars,
        )
        self.compaction = Compaction(
            self.agent.conversations,
            model("memory.consolidation", roles["consolidation"]),
            self.household,
            assistant=config.persona.name,
            timezone=config.persona.timezone,
            settings=self.agent.settings,
        )
        self.upkeep = (
            Upkeep(
                self.journal,
                model("memory.consolidation", roles["consolidation"]),
                self.memories,
                self.household,
                at=config.memory.upkeep_at,
                assistant=config.persona.name,
                language=config.persona.locale,
                timezone=config.persona.timezone,
            )
            if config.memory.upkeep_at is not None
            else None
        )
        self.activity = ActivityMonitor(
            self.journal, self.agent.replies, self.tasks, quiet_hours=quiet_hours, timezone=config.persona.timezone
        )
        self._stack = AsyncExitStack()

    def satellite_url(self, seen_as: str) -> str | None:
        """Where devices reach the first host that serves satellites (for pairing URIs), if any."""
        hosts = (c for c in self.channels if isinstance(c, SatelliteHost))
        return next((url for host in hosts if (url := host.satellite_url(seen_as))), None)

    @property
    def chat(self) -> ChatChannel | None:
        """The web, Nestor's own written channel a page serves (the admin's), when one is configured."""
        return next((c for c in self.channels if isinstance(c, ChatChannel)), None)

    def spoken_channels(self) -> frozenset[str]:
        """The ids of the channels people speak through: their conversations are rooms."""
        return frozenset(c.channel_id for c in self.channels if c.spoken)

    def heard_rooms(self) -> frozenset[str] | None:
        """Rooms a spoken channel can hear right now; `None` without any spoken channel to tell."""
        spoken = [c.rooms for c in self.channels if c.spoken]
        return frozenset().union(*spoken) if spoken else None

    @property
    def components(self) -> Sequence[Component]:
        """In start order; they are closed in reverse."""
        home = [self.home] if self.home else []
        connections = (
            [
                *(c for c in self.connectors if isinstance(c, Component)),  # their sessions close after their accounts
                self.token_endpoint,
                self.connections,
                *self.connector_tools,  # once the accounts are known
            ]
            if self.token_endpoint and self.connections
            else []
        )
        vault = [self.vault] if self.vault else []
        updates = [self.updates] if self.updates else []
        voices = [self.voices] if self.voices else []
        catalogue = [self.price_catalogue] if self.price_catalogue else []
        return [
            self.database,
            *catalogue,
            self.meter,  # closes after every model: the last calls are written
            self.ledger,
            *vault,
            self.accounts.verifiers,
            self.accounts.activity,
            self.accounts,
            self.read_marks,
            *([self.push_service] if self.push_service else []),  # after the vault that keeps its key
            self.push.subscriptions,
            self.push,  # before anything writes on a thread: what Returns brings back on start rings too
            self.pairing,
            self.wake_words,
            *([self.media] if self.media else []),  # after the pairing: it reads who may watch
            *connections,
            *self.models.values(),
            *self._memory_parts,  # after its embedder
            self.voiceprints,
            Departures(self.voiceprints, self.journal, [p.id for p in self.household.people]),  # after its store
            *voices,  # after its model, its store, and who left
            self.speakers,
            *self.executors,
            *([self.executor_keys] if self.executor_keys else []),  # after the vault
            *self.tools,
            *home,  # its presence and its tools
            self.documentation,  # read by about_nestor
            self.toolbox,  # after its tools: its calls in the background stop first
            self.tasks,
            *self.channels,
            self.do_not_disturb,
            self.courier,
            self.returns,
            self.message_book,
            self.messenger,
            self.confirmations,
            self.alert_book,
            self.memory_ties,  # after the tasks and the alerts it reads
            *self.sources,
            self.alerts,
            self.activity,
            self.consolidator,
            *([self.upkeep] if self.upkeep else []),
            self.compaction,
            *updates,
        ]

    def _satellites(self) -> Iterable[tuple[str, str]]:
        """Each paired satellite: the room it is in, as named at pairing, and its name."""
        return ((s.room, s.name or s.model) for s in self.pairing.satellites())

    async def __aenter__(self) -> Self:
        try:
            for component in self.components:
                await self._stack.enter_async_context(component)
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    async def serve(self) -> None:
        """Serve every channel until cancelled. A channel that stops is logged and served again after a
        pause (the others keep going)."""
        await asyncio.gather(*(self._serve(channel) for channel in self.channels))

    async def _serve(self, channel: Channel) -> None:
        loop = asyncio.get_running_loop()
        delay = self._backoff.initial_s
        while True:
            started = loop.time()
            try:
                await channel.serve(self.agent)
            except asyncio.CancelledError:
                raise
            except ProviderError as error:
                log.warning("channel %s stopped: %s", channel.channel_id, error)
            except Exception:
                log.exception("channel %s stopped", channel.channel_id)
            else:
                return  # it ends when closed
            if loop.time() - started >= self._backoff.healthy_after_s:
                delay = self._backoff.initial_s
            log.info("channel %s serves again in %.1f s", channel.channel_id, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._backoff.maximum_s)


def _household(config: NestorConfig) -> Household:
    """The household of the configuration; an account two people claim is located at the second one."""
    try:
        return Household(p.to_person() for p in config.household)
    except SharedAccount as error:
        claims = [
            ("household", i, "accounts", j)
            for i, person in enumerate(config.household)
            for j, account in enumerate(person.accounts)
            if Account.parse(account) == error.account
        ]
        raise ConfigError(
            str(error),
            path=claims[1],
            code=ProblemCode.SHARED_ACCOUNT,
        ) from None


def _connectors(
    plugged: list[Plugged], registry: Registry, config: NestorConfig, services: Services
) -> list[Connector]:
    """The configured connectors; by default every installed one when the admin is on (it is where they are used)."""
    if config.connectors is not None:
        chosen = config.connectors
    elif config.admin is not None:
        chosen = tuple(AdapterConfig(kind=kind) for kind in registry.ids(Family.CONNECTOR))
    else:
        chosen = ()
    connectors = [
        _build(plugged, registry, Family.CONNECTOR, c, c.name or c.plugin, ("connectors", i), services, Connector)
        for i, c in enumerate(chosen)
    ]
    kinds = [c.info.kind for c in connectors]
    if len(set(kinds)) != len(kinds):
        raise ContractError("two connectors declare the same kind: configure each service once")
    return connectors


# why a model of another type is refused where one of a type is wanted
_REFUSED: Mapping[ModelType, tuple[ProblemCode, str]] = {
    ModelType.LANGUAGE: (ProblemCode.NOT_ANSWERING, "cannot answer; choose a language model"),
    ModelType.EMBEDDING: (ProblemCode.NOT_EMBEDDING, "cannot search memories; choose a text embedding model"),
    ModelType.SPEAKER: (ProblemCode.NOT_SPEAKER, "cannot tell voices apart; choose a speaker recognition model"),
    ModelType.TRANSCRIPTION: (ProblemCode.NOT_TRANSCRIBING, "cannot transcribe speech; choose a transcription model"),
    ModelType.SPEECH: (ProblemCode.NOT_SPEAKING, "cannot speak; choose a speech model"),
}


def chosen[M: Model](models: Mapping[str, Model], key: str, wanted: type[M], path: tuple[str | int, ...]) -> M:
    """The model `key` names where the configuration, at `path`, wants one of type `wanted`."""
    where = ".".join(map(str, path))
    found = models.get(key)
    if found is None:
        known = ", ".join(models) or "none"
        raise ConfigError(
            f"{where}: no model named {key!r} in models ({known})",
            path=path,
            code=ProblemCode.UNKNOWN_MODEL,
            detail=key,
        )
    if not isinstance(found, wanted):
        code, why = _REFUSED[wanted.type]
        raise ConfigError(f"{where}: {key} {why}", path=path, code=code, detail=key)
    return found


def build_models(
    config: NestorConfig, registry: Registry, services: Services, plugged: list[Plugged] | None = None
) -> dict[str, Model]:
    """Every model of `models`, built but not started, of the type its configuration says."""
    built: dict[str, Model] = {}
    for key, profile in config.models.items():
        model = _build(
            plugged if plugged is not None else [],
            registry,
            Family.MODEL,
            profile,
            key,
            ("models", key),
            services,
            registry.get(Family.MODEL, profile.plugin).serves or Model,
        )
        built[key] = model
    return built


def offered_tools(tools: Iterable[Component]) -> list[ToolProvider]:
    """What the agent gets of the `tools` section: each tool provider, and one `web_search` over every search engine."""
    engines = [t for t in tools if isinstance(t, WebSearch)]
    for tool in tools:
        if not isinstance(tool, ToolProvider | WebSearch):
            raise ContractError(
                f"{tool.name} is under tools but is {type(tool).__name__}, not a ToolProvider or a WebSearch"
            )
    providers: list[ToolProvider] = [t for t in tools if isinstance(t, ToolProvider)]
    return [*providers, WebSearchTools(engines)] if engines else providers


def build_each[C](
    configs: Sequence[AdapterConfig],
    section: str,
    family: Family,
    expected: type[C],
    registry: Registry,
    services: Services,
    plugged: list[Plugged] | None = None,
) -> list[C]:
    """Every adapter of a section of the configuration (`executors`, `tools`…), named as configured, built but not
    started."""
    return [
        _build(
            plugged if plugged is not None else [],
            registry,
            family,
            c,
            c.name or c.plugin,
            (section, i),
            services,
            expected,
        )
        for i, c in enumerate(configs)
    ]


def _build[C](
    plugged: list[Plugged],
    registry: Registry,
    family: Family,
    config: ComponentConfig | ModelConfig,
    name: str,
    where: tuple[str | int, ...],
    services: Services,
    expected: type[C],
) -> C:
    """The adapter `config` describes, named `name`, at `where` in the configuration."""
    try:
        component = registry.get(family, config.plugin).create(config.settings(), name, services)
    except ConfigError as error:  # what its settings name, located in the whole document
        path = (*where, *error.path)
        raise ConfigError(
            f"{'.'.join(map(str, where))}.{error}", path=path, code=error.code, detail=error.detail
        ) from None
    if not isinstance(component, expected):
        raise ContractError(f"plugin {config.plugin!r} built a {type(component).__name__}, not a {expected.__name__}")
    plugged.append(Plugged(family, config.plugin, name, component, registry.origin(family, config.plugin)))
    return cast(C, component)


@contextlib.asynccontextmanager
async def open_accounts(data_dir: Path, people: Iterable[Person]) -> AsyncGenerator[Accounts]:
    """The account book kept in `data_dir`, without the rest of Nestor (for the command line: a running
    instance sees the change at its next start)."""
    database = SQLiteDatabase(database_path(data_dir))
    accounts = Accounts(
        Journal(SQLiteEventLog(database)),
        SQLiteVerifierStore(database),
        Household(people),
        SQLiteActivityStore(database),
    )
    async with database, accounts:
        yield accounts


@contextlib.asynccontextmanager
async def open_ledger(data_dir: Path, timezone: str) -> AsyncGenerator[Ledger]:
    """The usage ledger kept in `data_dir`, caught up with the journal, without the rest of Nestor (for the command
    line, whether the instance runs or not)."""
    database = SQLiteDatabase(database_path(data_dir))
    ledger = Ledger(Journal(SQLiteEventLog(database)), SQLiteUsageStore(database), timezone)
    async with database, ledger:
        yield ledger


def assemble_memories(
    journal: Journal, database: SQLiteDatabase, embedder: EmbeddingModel | None, *, query_timeout_s: float = 1.0
) -> tuple[Memories, Episodes, tuple[Component, ...]]:
    """The memories and episodes as every instance keeps them, and the components they need started (the vector
    index and the search indexes when there is an embedder, after it)."""
    store, episode_store = SQLiteMemoryStore(database), SQLiteEpisodeStore(database)
    if embedder is None:
        return Memories(journal, store), Episodes(journal, episode_store), ()
    vectors = SQLiteVectorIndex(database)
    memory_index = SearchIndex("memory", store, embedder, vectors, query_timeout_s=query_timeout_s)
    episode_index = SearchIndex("episode", episode_store, embedder, vectors, query_timeout_s=query_timeout_s)
    return (
        Memories(journal, store, memory_index),
        Episodes(journal, episode_store, episode_index),
        (vectors, memory_index, episode_index),
    )


@contextlib.asynccontextmanager
async def open_memories(
    data_dir: Path, embedder: EmbeddingModel | None = None, *, query_timeout_s: float = 1.0
) -> AsyncGenerator[tuple[Memories, Episodes]]:
    """The memories and episodes kept in `data_dir`, assembled and searched as a running instance does (the
    `embedder` is started by the caller), without the rest of Nestor: a bench measures recall on them."""
    database = SQLiteDatabase(database_path(data_dir))
    async with database, AsyncExitStack() as stack:
        memories, episodes, parts = assemble_memories(
            Journal(SQLiteEventLog(database)), database, embedder, query_timeout_s=query_timeout_s
        )
        for part in parts:
            await stack.enter_async_context(part)
        yield memories, episodes


class Restart:
    """A restart asked for by a person (never automatically): Nestor stops as on SIGTERM (channels close,
    remote tasks detach and are followed again after), then the command line re-executes itself.
    `ask` is the one way in: from the admin, the command line, or once a release is installed."""

    def __init__(self, journal: Journal, stop: Callable[[], None] | None = None, *, delay_s: float = 0.2) -> None:
        self.requested = False
        self.stop = stop or (lambda: os.kill(os.getpid(), signal.SIGTERM))
        self._journal, self._delay_s = journal, delay_s

    async def ask(self, by: str) -> None:
        """Journal who asked (an account id, or "cli"), then stop once the answer saying so is sent."""
        await self._journal.publish(RestartRequested(source="system", by=by))
        asyncio.get_running_loop().call_later(self._delay_s, self.request)

    def request(self) -> None:
        self.requested = True
        self.stop()


async def run_until_stopped(nestor: Nestor, extras: Sequence[Component] = ()) -> None:
    """Serve until SIGINT/SIGTERM, then close everything cleanly (remote tasks keep running).

    `extras` run alongside, started once Nestor is and closed before it (the admin web server)."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    async with nestor, AsyncExitStack() as stack:
        for extra in extras:
            await stack.enter_async_context(extra)
        serving = asyncio.create_task(nestor.serve())
        await asyncio.wait({serving, asyncio.create_task(stop.wait())}, return_when=asyncio.FIRST_COMPLETED)
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving
