"""The configuration file: what to plug in, for whom, with which persona.

YAML, validated before anything starts. Secrets are never written in it: `${NAME}` is replaced by
the environment variable `NAME`, `${secret:name}` by the secret `name` of the encrypted vault (set
with `nestor secrets set` or from the admin); a missing one is an error that names it. The variables
are the process environment's, completed by the `.env` next to the file (`environment`).
"""

import os
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from datetime import time
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import yaml
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from nestor.core import ModelType, NestorError, PersonId, Unit
from nestor.core.i18n import Locale, language_of
from nestor.modules.channels import Address
from nestor.modules.cognition.tools.results import RESULT_CHARS
from nestor.modules.conversation import AgentSettings, Persona
from nestor.modules.household import Account, Location, Person
from nestor.modules.identity import VoiceSettings
from nestor.modules.initiative import QuietHours
from nestor.modules.memory.recall import RecallSettings, Strategy
from nestor.modules.satellites import IceServers
from nestor.modules.satellites.ice import TTL_S
from nestor.modules.satellites.types import MAX_WAKE_WORD

_MODEL_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_VARIABLE = re.compile(r"\$\{(?:(?P<secret>secret):)?(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)\}")
SECRET_KEY = "NESTOR_SECRET_KEY"
ENV_FILE = ".env"  # next to the configuration: what `nestor init` writes
BCP_47 = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$"  # a language tag: "fr", "fr-FR", "zh-Hans-CN"
# Clear of the ports local model servers and dev tools use (llama.cpp's 8080, Gradio's 7860, Ollama's 11434…);
# the satellites channel serves them on the next one.
ADMIN_PORT = 8470

type SecretLookup = Callable[[str], str | None]  # a secret's value by name, None when it is not set


ADVANCED: dict[str, Any] = {"advanced": True}  # forms fold such a field away by default
# a key of `models`, of the type of model the field takes: forms offer only those
LANGUAGE_MODEL: dict[str, Any] = {"reference": "models", "model_type": ModelType.LANGUAGE.value}
EMBEDDING_MODEL: dict[str, Any] = {"reference": "models", "model_type": ModelType.EMBEDDING.value}
SPEAKER_MODEL: dict[str, Any] = {"reference": "models", "model_type": ModelType.SPEAKER.value}
TRANSCRIPTION_MODEL: dict[str, Any] = {"reference": "models", "model_type": ModelType.TRANSCRIPTION.value}
SPEECH_MODEL: dict[str, Any] = {"reference": "models", "model_type": ModelType.SPEECH.value}
IMAGE_MODEL: dict[str, Any] = {"reference": "models", "model_type": ModelType.IMAGE.value}


def _located[T](parse: Callable[[str], T], value: str) -> T:
    """A domain parser inside a validator: its refusal becomes a `ValueError`, so pydantic says where."""
    try:
        return parse(value)
    except NestorError as error:
        raise ValueError(str(error)) from None


class ProblemCode(StrEnum):
    """What is wrong in a configuration; each names its message, `config-error-<code>`."""

    MISSING = "missing"
    EXTRA = "extra"
    INVALID = "invalid"
    UNKNOWN_KIND = "unknown_kind"  # no plugin of that kind is installed
    REFERENCE = "reference"  # an environment variable that is not set
    SECRET = "secret"  # a secret that is not set
    NO_ANSWERING_MODEL = "no_answering_model"
    NOT_ANSWERING = "not_answering"
    NOT_EMBEDDING = "not_embedding"
    NOT_SPEAKER = "not_speaker"
    NOT_TRANSCRIBING = "not_transcribing"
    NOT_SPEAKING = "not_speaking"
    UNKNOWN_MODEL = "unknown_model"  # an adapter's settings name a model `models` does not have
    SHARED_ACCOUNT = "shared_account"


class ConfigError(NestorError):
    """The configuration cannot be used; the message says where and why. For the admin, which says it in the
    reader's language, `path` locates it in the document and `code` names its message (`config-error-<code>`,
    with `detail`)."""

    def __init__(
        self,
        message: str,
        *,
        path: tuple[str | int, ...] = (),
        code: ProblemCode = ProblemCode.INVALID,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.path, self.code = path, code
        self.detail = message if detail is None else detail


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PersonaConfig(Section):
    # by default the household's wake word too: 1 to 64 characters, a letter or a digit among them
    name: str = Field(min_length=1, max_length=MAX_WAKE_WORD, pattern=r"\w")
    character: str
    # what the household speaks, BCP 47 ("fr-FR", "en"), the most spoken first, one per language: the first is the
    # household's language (the admin's and its fixed texts, the answers by default), and speech is heard among them
    languages: tuple[Annotated[Locale, Field(pattern=BCP_47)], ...] = Field(default=(Locale("en"),), min_length=1)
    timezone: str = "UTC"  # IANA name ("Europe/Paris"): the household's clock

    @field_validator("languages")
    @classmethod
    def _one_per_language(cls, value: tuple[Locale, ...]) -> tuple[Locale, ...]:
        counted = Counter(language_of(language) for language in value)
        if twice := sorted(language for language, times in counted.items() if times > 1):
            raise ValueError(f"name each language once: {', '.join(twice)} more than once")
        return value

    @property
    def locale(self) -> Locale:
        """The household's language (`Persona.locale`)."""
        return self.to_persona().locale

    def to_persona(self, *, version: str | None = None) -> Persona:
        """The persona, running on `version` of Nestor when it is told."""
        return Persona(**self.model_dump(), version=version)


class PersonConfig(Section):
    id: str
    name: str
    accounts: tuple[str, ...] = ()
    reach: str | None = None
    may_message: tuple[str, ...] = (
        "*",
    )  # whom else they may have the agent write to: person ids, or "*" (themselves always)
    location: Location = Location.HOME  # what others are told of where they are when out

    @field_validator("accounts")
    @classmethod
    def _accounts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for account in value:
            _located(Account.parse, account)
        return value

    def to_person(self) -> Person:
        return Person(
            id=PersonId(self.id),
            name=self.name,
            accounts=tuple(Account.parse(a) for a in self.accounts),
            reach=Address.parse(self.reach) if self.reach else None,
            may_message=self.may_message,
            location=self.location,
        )


class InitiativeConfig(Section):
    quiet_hours: str | None = None  # "22:30-07:30", in the persona's timezone: nothing spoken, messages go in writing
    main_room: str | None = None  # the satellite to speak through when the home only knows someone is home
    # spoken but unanswered → written after this delay
    follow_up_after_s: float = Field(default=180.0, gt=0, json_schema_extra=ADVANCED)

    @field_validator("quiet_hours")
    @classmethod
    def _quiet_hours(cls, value: str | None) -> str | None:
        if value is not None:
            _located(QuietHours.parse, value)
        return value


class AdminConfig(Section):
    """The admin web interface; without this section, Nestor serves none. Who may sign in is not
    configured here: accounts live in the database (`nestor init`, `nestor accounts create-owner`)."""

    host: str = "127.0.0.1"
    port: int = Field(default=ADMIN_PORT, ge=0, le=65535)
    public_url: str | None = None  # how the household's browsers reach it: "https://nestor.example.org"
    # OAuth redirect when not served over HTTPS
    relay_url: str = Field(default="https://nestorhome.dev/redirect/oauth", json_schema_extra=ADVANCED)


class UpdatesConfig(Section):
    """Whether Nestor reads its release feed to tell the admin about newer releases. It installs one only
    when a person asks in the admin, and only where it runs from its own Python environment."""

    check: bool = True
    feed: str = Field(default="https://github.com/nestor-home/nestor/releases/latest/download/releases.json",
                      json_schema_extra=ADVANCED)  # fmt: skip


# What the WebRTC libraries the core and the satellites run all use (aiortc drops the rest unsaid): a host name or an
# IPv4 address, a port, and for TURN its transport, TLS over TCP only.
STUN_URL = r"^stun:[^?:\s]+(:[0-9]{1,5})?$"
TURN_URL = r"^(turn:[^?:\s]+(:[0-9]{1,5})?(\?transport=(udp|tcp))?|turns:[^?:\s]+(:[0-9]{1,5})?(\?transport=tcp)?)$"


class IceConfig(Section):
    """How every peer reaches Nestor live (a satellite's voice, watching and calling through it, the admin's browser):
    the STUN and TURN servers the core gives them and uses itself. Without, they must reach it directly, on the same
    network: not from another network, nor to a core in a container's bridge network."""

    stun: str | None = Field(default=None, pattern=STUN_URL)  # "stun:turn.example.org:3478"
    # one TURN server, by every URL it answers at: "turn:turn.example.org:3478?transport=udp", "turns:…:5349"
    turn: tuple[Annotated[str, Field(pattern=TURN_URL)], ...] = Field(default=(), max_length=7)
    secret: SecretStr | None = None  # shared with the TURN server (coturn's `static-auth-secret`)
    username: str | None = Field(default=None, json_schema_extra=ADVANCED)  # fixed credentials, without a secret
    credential: SecretStr | None = Field(default=None, json_schema_extra=ADVANCED)
    ttl_s: int = Field(default=TTL_S, ge=600, le=30 * 86_400, json_schema_extra=ADVANCED)

    @model_validator(mode="after")
    def _servers(self) -> "IceConfig":
        try:
            self.servers()
        except NestorError as error:
            raise ValueError(str(error)) from None
        return self

    def servers(self) -> IceServers:
        return IceServers(
            stun=self.stun,
            turn=self.turn,
            secret=self.secret.get_secret_value() if self.secret else None,
            username=self.username,
            credential=self.credential.get_secret_value() if self.credential else None,
            ttl_s=self.ttl_s,
        )


class ComponentConfig(BaseModel):
    """`kind` picks the plugin; the other keys are its settings, validated by the plugin."""

    model_config = ConfigDict(extra="allow", frozen=True)
    kind: str

    @property
    def plugin(self) -> str:
        """The id of the plugin it picks (`Plugin.id`)."""
        return self.kind

    def settings(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class ModelPrices(BaseModel):
    """What a model costs when its provider does not say what it billed, as providers write their prices: dollars per
    million tokens or characters, per minute of speech heard, per picture or call. What it leaves out is not billed;
    the tokens read from or written to the cache cost as input unless priced apart."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    input_tokens: NonNegativeFloat | None = None
    cached_input_tokens: NonNegativeFloat | None = None
    cache_write_tokens: NonNegativeFloat | None = None
    output_tokens: NonNegativeFloat | None = None
    characters: NonNegativeFloat | None = None
    audio_minutes: NonNegativeFloat | None = None
    images: NonNegativeFloat | None = None
    requests: NonNegativeFloat | None = None

    def by_unit(self) -> dict[Unit, float]:
        """The prices set, by the unit they price (`audio_minutes` prices `Unit.AUDIO_SECONDS`, by the minute)."""
        named = {"audio_minutes": Unit.AUDIO_SECONDS}
        return {named[k] if k in named else Unit(k): v for k, v in self.model_dump(exclude_none=True).items()}


class PricesConfig(Section):
    """Where a cost comes from when a provider does not say what it billed: a model's own `price`, else the public
    price list of hosted models, downloaded once a day (nothing of the household is sent)."""

    catalogue: bool = True
    catalogue_url: str = Field(
        default="https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
        json_schema_extra=ADVANCED,
    )


class ModelConfig(BaseModel):
    """A model of `models`: its `type` and its `provider` pick the plugin; `fallback` names the language model of
    `models` that answers when this one fails before answering, for every role it holds; the other keys are its
    settings."""

    model_config = ConfigDict(extra="allow", frozen=True)
    type: ModelType
    provider: str
    fallback: str | None = None
    price: ModelPrices | None = None  # what it costs when its provider does not say

    @property
    def plugin(self) -> str:
        return f"{self.provider}-{self.type}"

    def settings(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class AdapterConfig(ComponentConfig):
    """A component in a list or on its own: `name` tells it apart, its kind by default. A model needs
    none: its key in `models` is its name."""

    name: str | None = None


_AGENT = AgentSettings()


class AgentConfig(Section):
    """Which model of `models` answers in each medium. One left out takes the other's; with a single
    model, neither needs saying. `transcription` hears the voice messages people send and `speech` records the
    answers to them, `images` draws the pictures asked for; each defaults to the only model of its type, and without
    one, voice messages go unheard, answers stay written and no picture is drawn. `addressed` decides whether what a
    satellite hears aside was said to the assistant, before it answers; without it, the assistant decides alone."""

    spoken: str | None = Field(default=None, json_schema_extra=LANGUAGE_MODEL)  # the voice: first words fast
    written: str | None = Field(default=None, json_schema_extra=LANGUAGE_MODEL)  # writing allows a few seconds
    transcription: str | None = Field(default=None, json_schema_extra=TRANSCRIPTION_MODEL)
    speech: str | None = Field(default=None, json_schema_extra=SPEECH_MODEL)
    images: str | None = Field(default=None, json_schema_extra=IMAGE_MODEL)
    # whether what a satellite hears aside was said to the assistant, before it answers: none by default
    addressed: str | None = Field(default=None, json_schema_extra=LANGUAGE_MODEL)
    addressed_wait_s: float = Field(default=_AGENT.addressed_wait_s, gt=0, le=10)  # past this, it was
    # how long a turn waits for a tool before it goes on in the background and its result comes back by itself
    spoken_tool_wait_s: float = Field(default=_AGENT.spoken_tool_wait_s, gt=0, le=60)
    written_tool_wait_s: float = Field(default=_AGENT.written_tool_wait_s, gt=0, le=600)
    # past this, a tool's result goes to the blob store and the turn keeps its start and end
    tool_result_chars: int = Field(default=RESULT_CHARS, ge=1000, le=200_000)
    # the latest events of its conversation a turn reads; past `compact_after_events` since its last summary, the start
    # of a conversation is summed up in the background, `compact_keeps_events` or so staying word for word
    history_events: int = Field(default=_AGENT.history_events, ge=10, le=1000, json_schema_extra=ADVANCED)
    compact_after_events: int = Field(default=_AGENT.compact_after_events, ge=4, le=1000, json_schema_extra=ADVANCED)
    compact_keeps_events: int = Field(default=_AGENT.compact_keeps_events, ge=2, le=1000, json_schema_extra=ADVANCED)

    @model_validator(mode="after")
    def _compaction(self) -> "AgentConfig":
        # a summary that keeps up must leave the turns after it within what a turn reads, or the middle falls off
        if not self.compact_keeps_events < self.compact_after_events < self.history_events:
            raise ValueError("compact_keeps_events < compact_after_events < history_events, or turns are left out")
        return self


class AlertsConfig(Section):
    """The model that sorts incoming items for the alerts: the agent's written one by default."""

    model: str | None = Field(default=None, json_schema_extra=LANGUAGE_MODEL)


_RECALL = RecallSettings()


class MemoryConfig(Section):
    """Which memories each turn's instructions carry (`memory-recall` bench): the latest within `shown_chars`
    characters, cached with the household, then those the person's last messages find among the others."""

    strategy: Strategy = _RECALL.strategy
    shown_chars: int = Field(default=_RECALL.shown_chars, ge=0, le=200_000)
    found: int = Field(default=_RECALL.found, ge=0, le=50)
    recent_episodes: int = Field(default=_RECALL.recent_episodes, ge=0, le=20)  # whoever speaks: latest conversations
    found_episodes: int = Field(default=_RECALL.found_episodes, ge=0, le=20)  # and older ones their words find
    # the model that summarizes each conversation once it is over: the written one by default
    consolidation: str | None = Field(default=None, json_schema_extra=LANGUAGE_MODEL)
    # an embedding model of `models`: memories are then found by meaning as well as by words
    embedder: str | None = Field(default=None, json_schema_extra=EMBEDDING_MODEL)
    # how long a turn waits for the question's vector before searching by words only
    query_timeout_s: float = Field(default=1.0, gt=0, json_schema_extra=ADVANCED)
    # when the consolidation model tidies the memories every night (merges duplicates, retires the outdated), in the
    # persona's timezone; none to never
    upkeep_at: time | None = time(3, 30)

    @field_validator("upkeep_at", mode="before")
    @classmethod
    def _upkeep_at(cls, value: object) -> object:
        # YAML reads an unquoted 23:15 as the number 1395, which pydantic would take for seconds
        if isinstance(value, int | float):
            raise ValueError('a time of day, quoted: "03:30"')
        return value

    def recall(self) -> RecallSettings:
        return RecallSettings(
            strategy=self.strategy,
            shown_chars=self.shown_chars,
            found=self.found,
            recent_episodes=self.recent_episodes,
            found_episodes=self.found_episodes,
        )


_VOICES = VoiceSettings()


class VoicesConfig(Section):
    """Who speaks on a shared device (a satellite), from their voice: a speaker model of `models` turns speech into
    voiceprints, compared on this machine. Without it, whoever speaks there is someone of the household, nobody
    in particular, and the agent asks who when it matters."""

    embedder: str | None = Field(default=None, json_schema_extra=SPEAKER_MODEL)
    # the similarity from which a voice is someone's: the model's own, calibrated on the `speaker-id` bench
    threshold: float | None = Field(default=None, gt=0, lt=1, json_schema_extra=ADVANCED)
    # how long a turn waits for its voiceprint (computed while the speech is transcribed)
    wait_s: float = Field(default=0.5, gt=0, json_schema_extra=ADVANCED)
    keep: int = Field(default=_VOICES.keep, ge=0, le=500, json_schema_extra=ADVANCED)  # learned voiceprints a person
    per_room: int = Field(default=_VOICES.per_room, ge=0, le=500, json_schema_extra=ADVANCED)  # of them from one room
    anchor_weight: float = Field(default=_VOICES.anchor_weight, ge=0, le=1, json_schema_extra=ADVANCED)
    learn_margin: float = Field(default=_VOICES.learn_margin, ge=0, lt=1, json_schema_extra=ADVANCED)
    learn_lead: float = Field(default=_VOICES.learn_lead, ge=0, lt=1, json_schema_extra=ADVANCED)

    def settings(self) -> VoiceSettings:
        return VoiceSettings(
            threshold=self.threshold,
            keep=self.keep,
            per_room=self.per_room,
            anchor_weight=self.anchor_weight,
            learn_margin=self.learn_margin,
            learn_lead=self.learn_lead,
        )


class NestorConfig(Section):
    data_dir: Path = Field(default=Path("data"), json_schema_extra=ADVANCED)
    persona: PersonaConfig
    household: tuple[PersonConfig, ...] = Field(min_length=1)
    # the models it may use, under names the household chooses; the roles below refer to them by name, and each
    # role checks the model's type
    models: dict[str, ModelConfig] = Field(min_length=1)
    agent: AgentConfig = Field(default=AgentConfig(), validate_default=True)
    alerts: AlertsConfig = AlertsConfig()
    memory: MemoryConfig = MemoryConfig()
    voices: VoicesConfig = VoicesConfig()
    executors: tuple[AdapterConfig, ...] = ()
    channels: tuple[AdapterConfig, ...] = Field(min_length=1)
    tools: tuple[AdapterConfig, ...] = ()  # tool providers (an MCP server: Home Assistant, Linear…)
    inbound: tuple[AdapterConfig, ...] = ()  # sources alerts can wait for (a mailbox, a webhook…)
    home: ComponentConfig | None = None  # the home system (Home Assistant): presence and actions
    initiative: InitiativeConfig = InitiativeConfig()
    admin: AdminConfig | None = None
    updates: UpdatesConfig = UpdatesConfig()
    prices: PricesConfig = PricesConfig()
    ice: IceConfig = IceConfig()  # the core's, whatever reaches it live: not a channel's
    # services accounts are plugged into from the admin; by default every installed one when the admin is on
    connectors: tuple[AdapterConfig, ...] | None = None

    @field_validator("models")
    @classmethod
    def _model_keys(cls, value: dict[str, ModelConfig]) -> dict[str, ModelConfig]:
        for key, model in value.items():
            if not _MODEL_KEY.fullmatch(key):
                raise ValueError(f"{key!r} cannot name a model: letters, digits, `_`, `.` and `-`, starting with one")
            if model.fallback is None:
                continue
            fallback = value.get(model.fallback)
            if fallback is None:
                raise ValueError(f"{key}.fallback: no model named {model.fallback!r} in models ({', '.join(value)})")
            if model.type is not ModelType.LANGUAGE or fallback.type is not ModelType.LANGUAGE:
                raise ValueError(f"{key}.fallback: only a language model falls back, on another language model")
        for key in value:
            _chain(value, key)  # no model falls back on itself, through others or not
        return value

    @field_validator("agent")
    @classmethod
    def _agent(cls, value: AgentConfig, info: ValidationInfo) -> AgentConfig:
        _known(
            info,
            {
                "spoken": value.spoken,
                "written": value.written,
                "transcription": value.transcription,
                "speech": value.speech,
                "images": value.images,
                "addressed": value.addressed,
            },
        )
        return value

    @field_validator("alerts")
    @classmethod
    def _alerts(cls, value: AlertsConfig, info: ValidationInfo) -> AlertsConfig:
        _known(info, {"model": value.model})
        return value

    @field_validator("memory")
    @classmethod
    def _memory(cls, value: MemoryConfig, info: ValidationInfo) -> MemoryConfig:
        _known(info, {"embedder": value.embedder, "consolidation": value.consolidation})
        return value

    @field_validator("voices")
    @classmethod
    def _voices(cls, value: VoicesConfig, info: ValidationInfo) -> VoicesConfig:
        _known(info, {"embedder": value.embedder})
        return value

    def roles(self, answering: Collection[str]) -> dict[str, str]:
        """The key of the model each role uses, defaults applied: `spoken`, `written`, `alerts`,
        `consolidation`.
        `answering` are the models that answer (not those that embed): with a single one, every role takes it. A model
        that is only some model's fallback does not count: it answers when that one fails."""
        fallbacks = {m.fallback for m in self.models.values()}
        answering = [key for key in answering if key not in fallbacks]
        sole = answering[0] if len(answering) == 1 else None
        written = self.agent.written or self.agent.spoken or sole
        if written is None:
            among = ", ".join(answering) or "-"
            raise ConfigError(
                f"agent: several models can answer ({among}); say which in `spoken`, `written` or both",
                path=("agent",),
                code=ProblemCode.NO_ANSWERING_MODEL,
                detail=among,
            )
        return {
            "spoken": self.agent.spoken or written,
            "written": written,
            "alerts": self.alerts.model or written,
            "consolidation": self.memory.consolidation or written,
        }

    def chain(self, key: str) -> tuple[str, ...]:
        """The model `key` and those that answer in turn when the previous one fails (`fallback`)."""
        return _chain(self.models, key)

    def voice_messages(self) -> tuple[str | None, str | None]:
        """The models that hear voice messages and record the answers to them: those `agent` names, else the only
        model of each type; `None` without one."""
        return (
            self.agent.transcription or _sole(self.models, ModelType.TRANSCRIPTION),
            self.agent.speech or _sole(self.models, ModelType.SPEECH),
        )

    def images(self) -> str | None:
        """The model that draws pictures: the one `agent` names, else the only image model; `None` without one."""
        return self.agent.images or _sole(self.models, ModelType.IMAGE)


def _chain(models: Mapping[str, "ModelConfig"], key: str) -> tuple[str, ...]:
    chain = [key]
    while (fallback := models[chain[-1]].fallback) is not None:
        if fallback in chain:
            raise ValueError(f"{key}.fallback: {' → '.join([*chain, fallback])} falls back in a circle")
        chain.append(fallback)
    return tuple(chain)


def _sole(models: Mapping[str, "ModelConfig"], kind: ModelType) -> str | None:
    of_kind = [key for key, model in models.items() if model.type is kind]
    return of_kind[0] if len(of_kind) == 1 else None


def _known(info: ValidationInfo, references: Mapping[str, str | None]) -> Mapping[str, ModelConfig]:
    """The models declared before, once each reference is checked to name one of them."""
    models: Mapping[str, ModelConfig] = info.data.get("models") or {}
    for field, key in references.items():
        if key is not None and models and key not in models:
            raise ValueError(f"{field}: no model named {key!r} in models ({', '.join(models)})")
    return models


def environment(config: Path | str, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The variables a configuration sees: `environ` (the process environment by default), completed by
    the `.env` next to the file when there is one. A variable already set always wins: the shell, a
    service manager or Docker keep the last word, and the file only fills what is missing.

    Standard dotenv syntax (comments, `export`, quotes, empty values); values are taken literally,
    without `${...}` expansion, so a key holding a `$` stays intact. A line that cannot be parsed is
    skipped with a warning naming its line.
    """
    environ = os.environ if environ is None else environ
    path = Path(config).parent / ENV_FILE
    found = dotenv_values(path, interpolate=False, encoding="utf-8") if path.is_file() else {}
    return {**{k: v for k, v in found.items() if v is not None}, **environ}


def load_config(
    path: Path | str, environ: dict[str, str] | None = None, *, secrets: SecretLookup | None = None
) -> NestorConfig:
    """The configuration in `path`, resolved with `environ` (by default, its `environment`)."""
    path = Path(path)
    try:
        text = path.read_text()
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}") from None
    environ = environ if environ is not None else environment(path)
    return parse_config(text, environ, origin=str(path), secrets=secrets)


def parse_config(
    text: str, environ: dict[str, str], *, origin: str = "configuration", secrets: SecretLookup | None = None
) -> NestorConfig:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ConfigError(f"{origin} is not valid YAML: {error}") from None
    return validate_config(raw, environ, origin=origin, secrets=secrets)


def problems(error: ValidationError) -> str:
    """A validation error on one line: each place, then what is wrong there."""
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'value'}: {e['msg']}" for e in error.errors())


def validate_config(
    raw: Any, environ: dict[str, str], *, origin: str = "configuration", secrets: SecretLookup | None = None
) -> NestorConfig:
    """The configuration of a parsed document, its references resolved (the vault of its `data_dir` by
    default, opened with `NESTOR_SECRET_KEY`)."""
    lookup = secrets or vault_lookup(raw, environ)
    try:
        config = NestorConfig.model_validate(substitute(raw, environ, lookup))
    except ValidationError as error:
        raise ConfigError(f"{origin}: {problems(error)}") from None
    except NestorError as error:
        raise ConfigError(f"{origin}: {error}") from None
    return config


def vault_lookup(raw: Any, environ: dict[str, str]) -> SecretLookup:
    """Secrets read from the vault in the document's `data_dir`, only if the document refers to one."""
    if "${secret:" not in str(raw):
        return lambda name: None
    key = environ.get(SECRET_KEY)
    if not key:
        raise ConfigError(
            f"the configuration refers to secrets, but {SECRET_KEY} is not set to open the vault "
            f"(in the environment or the {ENV_FILE} next to the configuration)"
        )
    from nestor.runtime.secrets import vault_reader  # the vault adapter, only when needed

    data_dir = raw.get("data_dir", "data") if isinstance(raw, dict) else "data"
    return vault_reader(Path(str(substitute(data_dir, environ, lambda name: None))), key)


def substitute(value: Any, environ: dict[str, str], secrets: SecretLookup) -> Any:
    """`value` with every `${NAME}` and `${secret:name}` replaced; a missing one is a `ConfigError`."""
    if isinstance(value, str):

        def resolved(match: re.Match[str]) -> str:
            name = match["name"]
            found = secrets(name) if match["secret"] else environ.get(name)
            if found is None:
                if match["secret"]:
                    raise ConfigError(f"secret {name} is not set: `nestor secrets set {name}`")
                raise ConfigError(
                    f"environment variable {name} is not set (in the environment or the {ENV_FILE} next to the "
                    "configuration)"
                )
            return found

        return _VARIABLE.sub(resolved, value)
    if isinstance(value, dict):
        return {k: substitute(v, environ, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, environ, secrets) for v in value]
    return value


def references(value: Any, path: tuple[str | int, ...] = ()) -> list[tuple[tuple[str | int, ...], str, bool]]:
    """Every reference in a document: its path, the name it refers to, whether it is a vault secret."""
    if isinstance(value, str):
        return [(path, m["name"], bool(m["secret"])) for m in _VARIABLE.finditer(value)]
    if isinstance(value, dict):
        return [r for k, v in value.items() for r in references(v, (*path, k))]
    if isinstance(value, list):
        return [r for i, v in enumerate(value) for r in references(v, (*path, i))]
    return []
