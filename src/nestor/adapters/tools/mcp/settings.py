"""Configuration of an MCP tool provider, as written under `tools:` in the Nestor configuration
(`McpServerSettings`), or as the server of a home's actions (`home.mcp`, `McpSettings`). Its words are the same
wherever it is embedded (`messages`)."""

from collections.abc import Callable, Sequence

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, SecretStr

from nestor.adapters.tools.mcp.provider import BearerToken, McpToolProvider, McpTransport, Negotiation
from nestor.modules.cognition.tools import Risk, SensitiveWhen, ToolOutput
from nestor.runtime import AdapterSettings, Services


class SensitiveCalls(BaseModel):
    """Calls told by what they act on, one of these values appearing in an argument: a server's tools may drive
    harmless and dangerous things alike. Under `sensitive`, they are confirmed by the person first unless asked on a
    satellite; under `never_from_satellites`, they are also refused on a satellite."""

    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_extra={"messages": "tools-mcp-sensitivecalls"})
    tool: str | None = None  # its name on the server (`delete_issue`); none: every tool that acts
    arguments: dict[str, list[str]]  # `{device_class: [garage, gate], domain: [lock], name: [porte]}`

    def rule(self, risk: Risk) -> SensitiveWhen:
        return SensitiveWhen(self.tool, {key: tuple(values) for key, values in self.arguments.items()}, risk)


class McpSettings(AdapterSettings):
    model_config = ConfigDict(json_schema_extra={"messages": "tools-mcp"})
    url: str
    transport: McpTransport = McpTransport.STREAMABLE_HTTP
    token: SecretStr | None = None  # sent as `Authorization: Bearer …`
    headers: dict[str, SecretStr] = Field(default_factory=dict)  # values may be credentials: kept secret
    timeout_s: PositiveFloat = 10.0  # connecting, and each tool call
    include: list[str] | None = None  # server tool names offered to the agent; all when unset
    exclude: list[str] = Field(default_factory=list)
    risks: dict[str, Risk] = Field(default_factory=dict)  # by server tool name, over the annotations
    sensitive: list[SensitiveCalls] = Field(default_factory=list)  # calls confirmed first, by what they act on
    never_from_satellites: list[SensitiveCalls] = Field(default_factory=list)  # and refused on a satellite
    retry_after_s: PositiveFloat = 30.0  # least delay between two reconnection attempts
    negotiation: Negotiation = "auto"  # `legacy` skips the 2026-07-28 discovery probe

    def rules(self) -> list[SensitiveWhen]:
        """The household's rules over the server's calls, each with the risk it gives the calls it matches."""
        return [
            *(calls.rule(Risk.SENSITIVE) for calls in self.sensitive),
            *(calls.rule(Risk.RESTRICTED) for calls in self.never_from_satellites),
        ]


class McpServerSettings(McpSettings):
    """A server of the `tools` section: its tools are kept aside until the agent looks for them (`find_tools`), unless
    `always`. A home's own server is always offered."""

    always: bool = False  # its tools in every request to the model


def build(settings: McpServerSettings, name: str, services: Services) -> McpToolProvider:
    return provider(settings, name, on_demand=not settings.always)


def provider(
    settings: McpSettings,
    name: str,
    *,
    on_demand: bool = False,
    rules: Sequence[SensitiveWhen] = (),
    acknowledged: Callable[[ToolOutput], bool] | None = None,
) -> McpToolProvider:
    """The provider of a server, its tools offered `on_demand` or always; `rules`, the household's beyond its own
    (a home's targets, whichever server acts for it); `acknowledged`, how its actions say they are done and need no word
    (`Tool.acknowledged`)."""
    return McpToolProvider(
        settings.url,
        name=name,
        transport=settings.transport,
        auth=None if settings.token is None else BearerToken(settings.token.get_secret_value()),
        headers={key: value.get_secret_value() for key, value in settings.headers.items()},
        timeout_s=settings.timeout_s,
        include=settings.include,
        exclude=settings.exclude,
        risks=settings.risks,
        sensitive=[*settings.rules(), *rules],
        retry_after_s=settings.retry_after_s,
        negotiation=settings.negotiation,
        on_demand=on_demand,
        acknowledged=acknowledged,
    )
