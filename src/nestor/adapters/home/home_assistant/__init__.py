"""Home Assistant as the household's home: its presence over the WebSocket API, its actions through an MCP server:
by default its own (Assist's tools, at `<url>/api/mcp`, with the same token), another one, or none.

Configuration (`home`, kind `home-assistant`):

    url: http://homeassistant.local:8123   # http(s) base, reverse-proxy prefix allowed
    token: ${HOME_ASSISTANT_TOKEN}        # a long-lived access token
    people: {alice: person.alice}         # household person id → person entity
    rooms: {alice: sensor.alice_phone_area}  # optional room trackers (Bermuda, ESPresense…)
    occupancy_sensors: [binary_sensor.kitchen_motion]  # optional: overrides discovery
    sensitive: {domains: [lock], device_classes: [garage, door], names: [porte]}  # asked on a satellite: done at
                                          # once; on one's account, or for an alert: confirmed by the person first
    never_from_satellites: {domains: [alarm_control_panel]}  # optional, none by default: sensitive, and refused on a
                                          # satellite (asked for from one's account only)
    mcp: {url: https://mcp.example/mcp, token: ${HOME_MCP_TOKEN}}  # optional: another server, as under `tools:`;
                                                                   # `false`: presence only, no actions
    assist: {timeout_s: 3}  # requests go to Assist first where the turn's surface shows an action done without a
                            # word; `false`: never. Only with Home Assistant's own actions
"""

from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

from nestor.adapters.home.home_assistant.actions import acknowledged
from nestor.adapters.home.home_assistant.assist import AssistSettings, HomeAssistantCommands
from nestor.adapters.home.home_assistant.client import websocket_url
from nestor.adapters.home.home_assistant.home import HomeAssistant
from nestor.adapters.home.home_assistant.installation import PresenceMapping
from nestor.adapters.home.home_assistant.presence import HomeAssistantPresence
from nestor.adapters.tools.mcp.provider import McpToolProvider
from nestor.adapters.tools.mcp.settings import McpSettings
from nestor.adapters.tools.mcp.settings import provider as mcp_provider
from nestor.core import ContractError, PersonId
from nestor.modules.cognition.tools import Risk, SensitiveWhen
from nestor.modules.system.selfmap import Card, Need
from nestor.runtime import AdapterSettings, Family, Plugin, RequiredSecret, Services
from nestor.runtime.editing import Suggest

__all__ = ["HomeAssistant", "HomeAssistantPresence", "HomeAssistantSettings", "PresenceMapping", "plugin"]


class Targets(BaseModel):
    """What an action of Home Assistant acts on, whatever the tool: one of these values in the call's `domain`,
    `device_class` or `name`, ignoring case. None by default."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, json_schema_extra={"messages": "home-home-assistant-targets"}
    )
    domains: tuple[str, ...] = ()
    device_classes: tuple[str, ...] = ()
    names: tuple[str, ...] = ()

    def rule(self, risk: Risk) -> SensitiveWhen | None:
        """The calls they name, whatever the tool, as a rule giving them `risk`; none when nothing is named."""
        named = {"domain": self.domains, "device_class": self.device_classes, "name": self.names}
        arguments = {key: values for key, values in named.items() if values}
        return SensitiveWhen(None, arguments, risk) if arguments else None


class SensitiveTargets(Targets):
    """What makes an action sensitive by default: locks, the alarm, garages, gates and doors. Lights, heating and media
    are not."""

    domains: tuple[str, ...] = ("lock", "alarm_control_panel")
    device_classes: tuple[str, ...] = ("garage", "gate", "door")
    names: tuple[str, ...] = ("lock", "alarm", "garage", "gate", "door")


class HomeAssistantSettings(AdapterSettings):
    url: str
    token: RequiredSecret
    people: dict[str, str] = Field(  # household person id → person entity
        default_factory=dict, json_schema_extra={"suggest_keys": Suggest.PEOPLE, "suggest_values": Suggest.RESIDENTS}
    )
    rooms: dict[str, str] = Field(  # household person id → room tracker entity
        default_factory=dict, json_schema_extra={"suggest_keys": Suggest.PEOPLE}
    )
    occupancy_sensors: list[str] | None = None  # `None`: every occupancy, presence or motion sensor with an area
    sensitive: SensitiveTargets = SensitiveTargets()  # done at once on a satellite, confirmed first elsewhere
    never_from_satellites: Targets = Targets()  # sensitive, and refused on a satellite
    sync_timeout_s: PositiveFloat = Field(default=30.0, json_schema_extra={"advanced": True})
    reconnect_min_s: PositiveFloat = Field(default=1.0, json_schema_extra={"advanced": True})
    reconnect_max_s: PositiveFloat = Field(default=60.0, json_schema_extra={"advanced": True})
    tool_timeout_s: PositiveFloat = Field(default=10.0, json_schema_extra={"advanced": True})  # its own server's
    # the server of its actions: unset, Home Assistant's own; another one; `False`, none (presence only)
    mcp: McpSettings | Literal[False] | None = None
    # Home Assistant's own agent asked first, without a language model; `False`, never. Unset: asked when the home's
    # actions are Home Assistant's own (`mcp` unset), never otherwise
    assist: AssistSettings | Literal[False] | None = None

    @field_validator("url")
    @classmethod
    def _http_url(cls, url: str) -> str:
        try:
            websocket_url(url)
        except ContractError as error:
            raise ValueError(str(error)) from None
        return url

    @field_validator("mcp", mode="wrap")
    @classmethod
    def _one_form(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        """A mapping is a server: its problems are said at its fields, not once per form it could have been."""
        return handler(McpSettings.model_validate(value)) if isinstance(value, dict) else handler(value)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if strangers := sorted(set(self.rooms) - set(self.people)):
            raise ValueError(f"room trackers for people without a person entity: {', '.join(strangers)}")
        if self.reconnect_max_s < self.reconnect_min_s:
            raise ValueError("reconnect_max_s must not be below reconnect_min_s")
        if "tool_timeout_s" in self.model_fields_set and self.mcp is not None:
            raise ValueError("tool_timeout_s is for Home Assistant's own server: set mcp.timeout_s instead")
        if self.assist and self.mcp is not None:
            raise ValueError(
                "assist acts through Home Assistant itself: it needs the home's actions to be its own (mcp unset)"
            )
        return self

    def rules(self) -> list[SensitiveWhen]:
        """The household's targets as rules over the home's calls, whichever server acts for it."""
        rules = (self.sensitive.rule(Risk.SENSITIVE), self.never_from_satellites.rule(Risk.RESTRICTED))
        return [rule for rule in rules if rule is not None]

    def covers(self, domain: str, device_class: str | None, name: str) -> bool:
        """Whether acting on this entity is sensitive, or restricted, by the same rules as its calls: never on Assist's
        quick path."""
        entity = {"domain": domain, "device_class": device_class, "name": name}
        return any(rule.matches(entity) for rule in self.rules())

    @property
    def local(self) -> AssistSettings | None:
        """What goes to Home Assistant's own agent first: nothing unless the home's actions are its own."""
        if self.mcp is not None or self.assist is False:
            return None
        return self.assist or AssistSettings()


def build(settings: HomeAssistantSettings, name: str, services: Services) -> HomeAssistant:
    token = settings.token.get_secret_value()
    presence = HomeAssistantPresence(
        settings.url,
        token,
        PresenceMapping(
            people={PersonId(person): entity for person, entity in settings.people.items()},
            rooms={PersonId(person): entity for person, entity in settings.rooms.items()},
            occupancy_sensors=None if settings.occupancy_sensors is None else tuple(settings.occupancy_sensors),
        ),
        sync_timeout_s=settings.sync_timeout_s,
        reconnect_min_s=settings.reconnect_min_s,
        reconnect_max_s=settings.reconnect_max_s,
        covers=settings.covers if settings.mcp is not False else _nothing,  # no actions: nothing to guard
    )
    presence.name = f"{name}-presence"
    local = settings.local
    commands = HomeAssistantCommands(settings.url, token, local, presence.guarded) if local else None
    return HomeAssistant(name, presence, _actions(settings, name), commands)


def _nothing(domain: str, device_class: str | None, name: str) -> bool:
    return False


def _actions(settings: HomeAssistantSettings, name: str) -> McpToolProvider | None:
    """The server of the home's actions, Home Assistant's own by default, the household's sensitive and restricted
    targets applying to whichever it is. Only its own says what came of an action in a form known here
    (`acknowledged`)."""
    if settings.mcp is False:
        return None
    if settings.mcp is not None:
        return mcp_provider(settings.mcp, name, rules=settings.rules())
    server = McpSettings(
        url=f"{settings.url.rstrip('/')}/api/mcp",
        token=settings.token,
        timeout_s=settings.tool_timeout_s,
        negotiation="legacy",  # Home Assistant's server answers the classic handshake only
    )
    return mcp_provider(server, name, rules=settings.rules(), acknowledged=acknowledged)


plugin = Plugin(
    Family.HOME,
    "home-assistant",
    HomeAssistantSettings,
    build,
    card=Card(
        summary="Connects Home Assistant: who is home and in which room, and the devices it exposes and their state "
        "(lights, heating, appliances such as the dishwasher, locks).",
        docs="home#set-up",
        needs=(Need.SERVER, Need.KEY),
    ),
)
