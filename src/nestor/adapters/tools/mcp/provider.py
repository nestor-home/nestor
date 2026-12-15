"""The tools of a remote MCP server, offered to the central agent as direct tools.

One session stays open per server, held by a background task: the SDK's transports are anyio
task groups, whose cancel scopes must be left by the task that entered them. Calls run from the
caller's task over that session. The SDK (mcp 2.3) negotiates the protocol era: `auto` probes
`server/discover` (2026-07-28) and falls back to the `initialize` handshake of older servers such as
Home Assistant's; `legacy` skips the probe.

Change notifications arrive differently per era: handshake-era servers push
`notifications/tools/list_changed` to the message handler; 2026-07-28 servers deliver them only on a
`subscriptions/listen` stream the client opens. Either way the tool list is fetched again.

A dropped session (transport error, closed stream, protocol error), or a server down at start, leaves the provider
with no tools; it tries again every `retry_after_s` until the server answers, and a call meanwhile tries at once.
Tool results are passed on unchanged: the toolbox keeps a long one aside.
"""

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, Callable, Coroutine, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from enum import StrEnum
from typing import Any, Literal

import anyio
import httpx2
from mcp import Client, MCPError
from mcp.client.session import MessageHandlerFnT
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.client.subscriptions import Subscription
from mcp.types import (
    CONNECTION_CLOSED,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    AudioContent,
    CallToolResult,
    ContentBlock,
    ImageContent,
    Implementation,
    ResourceLink,
    ServerNotification,
    TextContent,
    ToolAnnotations,
    ToolListChangedNotification,
)
from mcp.types import Tool as RemoteTool
from mcp.types.version import MODERN_PROTOCOL_VERSIONS

from nestor import __version__
from nestor.adapters.common.availability import Availability
from nestor.core import Health, ProviderError
from nestor.core.i18n import Message
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Risk, SensitiveWhen, Tool, ToolContext, ToolFailed, ToolProvider

logger = logging.getLogger(__name__)

type Negotiation = Literal["auto", "legacy"]
MAX_NAME_LENGTH = 64
SSE_READ_TIMEOUT_S = 300.0  # an idle event stream is dropped after this; the next call reconnects
_INVALID_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9_-]")
# What the SDK reports for a closed connection, an expired session (HTTP 404) or an HTTP error status;
# other protocol errors (invalid arguments, unknown tool) concern the call only.
_SESSION_ERRORS = frozenset({CONNECTION_CLOSED, INVALID_REQUEST, INTERNAL_ERROR})


class McpTransport(StrEnum):
    STREAMABLE_HTTP = "streamable-http"
    SSE = "sse"  # the transport of 2024-11-05 servers, still offered by older Home Assistant versions


class BearerToken(httpx2.Auth):
    """A fixed bearer token, such as a Home Assistant long-lived access token.

    Credentials are an `httpx2.Auth`, so an OAuth 2.1 provider (the SDK's `OAuthClientProvider`)
    plugs in the same place. The token never appears in a repr or a log.
    """

    def __init__(self, token: str) -> None:
        self._token = token

    def auth_flow(self, request: httpx2.Request) -> Any:
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request

    def __repr__(self) -> str:
        return "BearerToken(<hidden>)"


class _Unreachable(Exception):
    """The session could not be opened; `transient` says whether trying again may help, `reason` what people read."""

    def __init__(self, message: str, *, transient: bool, reason: Message) -> None:
        super().__init__(message)
        self.transient, self.reason = transient, reason


class _HttpErrors:
    """The status of the last HTTP response when it was an error: the SDK reports a 401 as a bare internal error. A
    response that succeeds after it (a token renewed) clears it."""

    def __init__(self) -> None:
        self.status: int | None = None

    async def __call__(self, response: httpx2.Response) -> None:
        self.status = response.status_code if response.is_error else None


class _Session:
    """One open MCP session and the tools it lists; `closing` ends it."""

    def __init__(
        self,
        client: Callable[[MessageHandlerFnT], Client],
        hold: Callable[["_Session"], Coroutine[Any, Any, None]],
        name: str,
    ) -> None:
        self.client = client(self.on_message)
        self.tools: tuple[Tool, ...] = ()
        self.changed = asyncio.Event()
        self.closing = asyncio.Event()
        self.task = asyncio.create_task(hold(self), name=name)

    @property
    def alive(self) -> bool:
        return not self.task.done() and not self.closing.is_set()

    async def on_message(self, message: ServerNotification | Exception) -> None:
        if isinstance(message, Exception):  # the transport broke: this session is over
            self.closing.set()
        elif isinstance(message, ToolListChangedNotification):
            self.changed.set()

    async def close(self) -> None:
        self.closing.set()
        await self.task

    async def abort(self) -> None:
        """Stops a session still opening: it may be stuck waiting for a server that never answers."""
        self.task.cancel()
        await asyncio.wait([self.task])


class McpToolProvider(ToolProvider):
    """Offers the tools of one MCP server; tool names are the server's, made valid and unique.

    `include` and `exclude` select tools by their name on the server; `prefix` starts every name offered, to tell two
    servers' tools apart. A tool's annotations only tell reading from
    writing: MCP holds any tool that writes destructive unless it says otherwise, and Home Assistant marks turning on
    a light so, so the hint cannot tell what needs a person's go-ahead. What does is the household's to say: `risks`
    sets a tool's risk by its name, `sensitive` makes some calls of a tool sensitive by what they act on (a lock, the
    garage), where the tool also drives lights, and `never_from_satellites` restricted. `on_demand`: its tools are kept
    aside until the agent looks for them (`ToolProvider.on_demand`).
    """

    def __init__(
        self,
        url: str,
        *,
        name: str = "mcp",
        prefix: str = "",
        transport: McpTransport = McpTransport.STREAMABLE_HTTP,
        auth: httpx2.Auth | None = None,
        headers: Mapping[str, str] | None = None,
        timeout_s: float = 10.0,
        include: Sequence[str] | None = None,
        exclude: Sequence[str] = (),
        risks: Mapping[str, Risk] | None = None,
        sensitive: Sequence[SensitiveWhen] = (),
        never_from_satellites: Sequence[SensitiveWhen] = (),
        retry_after_s: float = 30.0,
        negotiation: Negotiation = "auto",
        on_demand: bool = False,
    ) -> None:
        self.name, self.prefix, self.on_demand = name, prefix, on_demand
        self._url, self._transport, self._auth = url, transport, auth
        self._headers = dict(headers or {})
        self._timeout_s, self._retry_after_s = timeout_s, retry_after_s
        self._include = None if include is None else frozenset(include)
        self._exclude = frozenset(exclude)
        self._risks = dict(risks or {})
        self._sensitive, self._restricted = tuple(sensitive), tuple(never_from_satellites)
        self._negotiation: Negotiation = negotiation
        self._session: _Session | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._retry: asyncio.Task[None] | None = None
        self._availability = Availability(logger, lambda: self.name, "its tools are missing until it answers")

    async def start(self) -> None:
        """Opens the session now. Refused credentials fail loudly: only a person can fix them. A server that is down,
        failing or still starting only leaves its tools missing (the home may reboot with Nestor) until it answers."""
        try:
            await self.connect()
        except ProviderError as error:
            if not error.transient:
                raise
            self._availability.lost(error)
            self._heal()

    async def connect(self) -> None:
        """Opens the session now, or says why not (`ProviderError`, transient when trying again may help)."""
        self._closed = False
        try:
            await self._open()
        except _Unreachable as error:
            raise ProviderError(self.name, str(error), transient=error.transient, reason=error.reason) from None

    async def endpoint(self) -> tuple[str, httpx2.Auth | None]:
        """Where the server is and how requests to it are authorised, read each time a session opens (`ProviderError`
        when that cannot be told)."""
        return self._url, self._auth

    brand = "mcp"

    def _unreachable(self) -> Message:
        return Message.of("mcp-unreachable", server=self.name)

    def health(self) -> Health:
        """Unavailable while the server does not answer: its tools are missing."""
        session = self._session
        return Health.STARTED if session is not None and session.alive else Health.UNAVAILABLE

    def health_detail(self) -> Message | None:
        return None if self.health() is Health.STARTED else Message.of("health-mcp-unreachable", server=self.name)

    def tools(self) -> Sequence[Tool]:
        session = self._session
        if session is not None and session.alive:
            return session.tools
        self._heal()
        return ()

    async def close(self) -> None:
        self._closed = True
        if self._retry is not None:
            self._retry.cancel()
        async with self._lock:
            session, self._session = self._session, None
            if session is not None:
                await session.close()

    # --- session --------------------------------------------------------------------------------

    async def _open(self) -> _Session:
        """The live session, opening a new one if there is none."""
        async with self._lock:
            if self._closed:
                raise _Unreachable("the provider is closed", transient=False, reason=self._unreachable())
            session = self._session
            if session is not None and session.alive:
                return session
            self._session = None
            if session is not None:
                await session.close()
            self._session = await self._connect()
            self._availability.back(f"{len(self._session.tools)} tools")
            return self._session

    async def _connect(self) -> _Session:
        errors = _HttpErrors()
        try:
            url, auth = await self.endpoint()
        except ProviderError as error:
            reason = error.reason or Message.of("mcp-unreachable", server=self.name)
            raise _Unreachable(str(error), transient=error.transient, reason=reason) from None
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        session = _Session(
            lambda handler: Client(
                self._transport_streams(url, auth, errors),
                mode=self._negotiation,
                message_handler=handler,
                read_timeout_seconds=self._timeout_s,
                client_info=Implementation(name="nestor", version=__version__),
                cache=None,  # the provider keeps its own list, refreshed on change notifications
            ),
            lambda session: self._hold(session, ready),
            f"mcp:{self.name}",
        )
        try:
            async with asyncio.timeout(self._timeout_s):
                await ready
        except TimeoutError:
            await session.abort()
            raise _Unreachable(
                f"no answer within {self._timeout_s:g} s", transient=True, reason=self._unreachable()
            ) from None
        except Exception as error:
            await session.close()
            raise _refusal(error, errors.status, self.name) from None
        return session

    async def _hold(self, session: _Session, ready: asyncio.Future[None]) -> None:
        """Runs in its own task for the whole life of the session."""
        try:
            async with session.client as client, AsyncExitStack() as stack:
                # Listen before listing: a change between the two would otherwise be missed.
                changes = None
                if _pushes_changes_on_listen(client):
                    changes = await stack.enter_async_context(client.listen(tools_list_changed=True))
                session.tools = self._convert(await _list_tools(client))
                ready.set_result(None)
                async with anyio.create_task_group() as group:
                    group.start_soon(self._refresh, session)
                    if changes is not None:
                        group.start_soon(_follow, changes, session)
                    await session.closing.wait()
                    group.cancel_scope.cancel()
        except Exception as error:
            if ready.done():
                self._availability.lost(_reason(error))
                self._heal()
            else:
                ready.set_exception(error)
        finally:
            session.closing.set()

    async def _refresh(self, session: _Session) -> None:
        while True:
            await session.changed.wait()
            session.changed.clear()
            session.tools = self._convert(await _list_tools(session.client))
            logger.info("%s: tool list changed, %d tools", self.name, len(session.tools))

    def _heal(self) -> None:
        """Tries again now, then every `retry_after_s` until the server answers, unless that is already under way."""
        if self._closed or (self._retry is not None and not self._retry.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # looked at outside the event loop: nothing to schedule on
            return
        self._retry = loop.create_task(self._healing(), name=f"mcp:{self.name}:reconnect")

    async def _healing(self) -> None:
        while not self._closed:
            try:
                await self._open()
                return
            except _Unreachable as error:
                self._availability.lost(error)
                if not error.transient:  # refused credentials: only a person can fix them
                    return
            await asyncio.sleep(self._retry_after_s)

    def _transport_streams(self, url: str, auth: httpx2.Auth | None, errors: _HttpErrors) -> Any:
        hooks: dict[str, list[Callable[..., Any]]] = {"response": [errors]}
        timeout = httpx2.Timeout(self._timeout_s, read=SSE_READ_TIMEOUT_S)
        if self._transport is McpTransport.SSE:

            def factory(
                headers: dict[str, str] | None = None,
                timeout: httpx2.Timeout | None = None,
                auth: httpx2.Auth | None = None,
            ) -> httpx2.AsyncClient:
                return httpx2.AsyncClient(headers=headers, timeout=timeout, auth=auth, event_hooks=hooks)

            return sse_client(
                url,
                headers=dict(self._headers),
                timeout=self._timeout_s,
                sse_read_timeout=SSE_READ_TIMEOUT_S,
                auth=auth,
                httpx_client_factory=factory,
            )
        http = httpx2.AsyncClient(headers=self._headers, auth=auth, timeout=timeout, event_hooks=hooks)
        return _streamable_http(url, http)

    # --- tools ----------------------------------------------------------------------------------

    def _convert(self, listed: Sequence[RemoteTool]) -> tuple[Tool, ...]:
        taken: set[str] = set()
        tools: list[Tool] = []
        for remote in listed:
            if (self._include is not None and remote.name not in self._include) or remote.name in self._exclude:
                continue
            valid = _INVALID_NAME_CHARACTERS.sub("_", self.prefix + remote.name)[:MAX_NAME_LENGTH]
            name = _unique(valid or "tool", taken)
            taken.add(name)
            spec = ToolSpec(name, remote.description or remote.title or remote.name, dict(remote.input_schema))
            risk = self._risk(remote)
            sensitive = [r for r in self._sensitive if r.applies_to(remote.name, risk)]
            restricted = [r for r in self._restricted if r.applies_to(remote.name, risk)]
            tools.append(
                Tool(
                    spec=spec,
                    run=self._runner(remote.name),
                    risk=risk,
                    assess=_assessed(risk, sensitive, restricted) if sensitive or restricted else None,
                    timeout_s=self._timeout_s,
                )
            )
        return tuple(tools)

    def _risk(self, remote: RemoteTool) -> Risk:
        if remote.name in self._risks:
            return self._risks[remote.name]
        hints = remote.annotations or ToolAnnotations()
        return Risk.READ if hints.read_only_hint else Risk.WRITE

    def _runner(self, remote_name: str) -> Callable[[Mapping[str, object], ToolContext], Any]:
        async def run(arguments: Mapping[str, object], context: ToolContext) -> str:
            return await self._call(remote_name, arguments)

        return run

    async def _call(self, remote_name: str, arguments: Mapping[str, object]) -> str:
        try:
            session = await self._open()
        except _Unreachable as error:
            raise ToolFailed(f"{self.name}: {error}") from None
        try:
            result = await session.client.call_tool(remote_name, dict(arguments))
        except MCPError as error:
            if error.code in _SESSION_ERRORS:  # the session is in doubt: the next call opens another
                session.closing.set()
            if error.code == CONNECTION_CLOSED:
                raise ToolFailed(f"{self.name} is unreachable (connection closed)") from None
            raise ToolFailed(f"{self.name}: {remote_name} failed: {error.message}") from None
        except Exception as error:  # the SDK rejects a reply that breaks the tool's output schema
            session.closing.set()
            raise ToolFailed(f"{self.name}: {remote_name} failed ({_reason(error)})") from None
        output = _render(result)
        if result.is_error:
            raise ToolFailed(output or f"{remote_name} failed without saying why")
        return output


@asynccontextmanager
async def _streamable_http(url: str, http: httpx2.AsyncClient) -> AsyncGenerator[Any]:
    """The SDK leaves a client it was given open; this closes it with the transport."""
    async with http, streamable_http_client(url, http_client=http) as streams:
        yield streams


async def _list_tools(client: Client) -> list[RemoteTool]:
    """Every page of the listing; none for a server without the tools capability (prompts only…)."""
    tools: list[RemoteTool] = []
    if client.server_capabilities.tools is None:
        return tools
    cursor: str | None = None
    while True:
        page = await client.list_tools(cursor=cursor)
        tools.extend(page.tools)
        cursor = page.next_cursor
        if cursor is None:
            return tools


def _pushes_changes_on_listen(client: Client) -> bool:
    """2026-07-28 servers announce tool changes only on a `subscriptions/listen` stream."""
    tools = client.server_capabilities.tools
    return client.protocol_version in MODERN_PROTOCOL_VERSIONS and tools is not None and bool(tools.list_changed)


async def _follow(changes: Subscription, session: _Session) -> None:
    async for _event in changes:
        session.changed.set()


def _unique(name: str, taken: set[str]) -> str:
    candidate, count = name, 1
    while candidate in taken:
        count += 1
        suffix = f"_{count}"
        candidate = name[: MAX_NAME_LENGTH - len(suffix)] + suffix
    return candidate


def _render(result: CallToolResult) -> str:
    """Text parts as they are; structured content as JSON when no text carries it; media as a note."""
    parts = [_describe(block) for block in result.content]
    has_text = any(isinstance(block, TextContent) for block in result.content)
    if result.structured_content is not None and not has_text:
        parts.append(json.dumps(result.structured_content, ensure_ascii=False))
    return "\n".join(parts)


def _describe(block: ContentBlock) -> str:
    if isinstance(block, TextContent):
        return block.text
    if isinstance(block, ImageContent | AudioContent):
        return f"[{block.type} ({block.mime_type}) not shown]"
    if isinstance(block, ResourceLink):
        return f"[resource link: {block.uri}]"
    return f"[resource: {block.resource.uri}]"


def _refusal(error: Exception, status: int | None, server: str) -> _Unreachable:
    if status in (401, 403):
        refused = Message.of("mcp-refused", server=server)
        return _Unreachable(f"the server refused the credentials (HTTP {status})", transient=False, reason=refused)
    if status is not None:  # a server still starting answers 404 (Home Assistant before its MCP is loaded)
        answered = Message.of("mcp-answered", server=server, status=status)
        return _Unreachable(f"the server answered HTTP {status}", transient=True, reason=answered)
    unreachable = Message.of("mcp-unreachable", server=server)
    return _Unreachable(f"unreachable ({_reason(error)})", transient=True, reason=unreachable)


def _reason(error: BaseException) -> str:
    """The innermost cause of a failure: anyio wraps transport errors in exception groups."""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


def _assessed(
    risk: Risk, sensitive: Sequence[SensitiveWhen], restricted: Sequence[SensitiveWhen]
) -> Callable[[Mapping[str, object]], Risk]:
    """A call's risk: restricted or sensitive when a rule matches what it acts on, never below the tool's own."""

    def assess(arguments: Mapping[str, object]) -> Risk:
        if risk is Risk.RESTRICTED or any(rule.matches(arguments) for rule in restricted):
            return Risk.RESTRICTED
        return Risk.SENSITIVE if any(rule.matches(arguments) for rule in sensitive) else risk

    return assess
