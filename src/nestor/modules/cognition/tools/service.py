"""The toolbox: every tool the agent may call, run safely and logged."""

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from nestor.core import Component, ContractError, SessionId
from nestor.modules.channels import Attachment
from nestor.modules.cognition.model import ToolCall, ToolSpec
from nestor.modules.cognition.tools.events import ToolCalled, ToolCompleted, ToolDeferred, ToolReturned
from nestor.modules.cognition.tools.ports import InWriting, ToolProvider
from nestor.modules.cognition.tools.results import Results
from nestor.modules.cognition.tools.types import Made, Risk, Tool, ToolContext, ToolFailed, ToolOutput
from nestor.modules.journal import BlobStore, FileRef, Journal

logger = logging.getLogger(__name__)

FIND_TOOLS = "find_tools"
FOUND_AT_MOST = 8  # tools `find_tools` offers at once, the best matches first
FOUND_CHARS = 160  # of each one's description, in what it answers: its whole schema comes with the next request
_WORDS = re.compile(r"[^\W_]{2,}")


@dataclass(frozen=True, slots=True)
class Called:
    """What a call gave the turn: `output` for the model, whether it worked, the files it made and the pictures it
    gave the model to look at, kept."""

    output: str
    ok: bool = True
    files: tuple[FileRef, ...] = ()
    seen: tuple[FileRef, ...] = ()


class Toolbox(Component):
    """Fixed tools plus providers whose tools may change. A failing tool never breaks the
    conversation: the model receives the error and says so.

    A turn waits for a call a while at most (`wait_s`): past that, the call goes on in the background, the model is told
    its result will come back, and the turn ends; the agent stays available. The result comes back as `ToolReturned`,
    which the conversation receives as a notification. A result too long for a turn goes to `results`; the files a
    tool makes (`Made`) go to `blobs`, and with the answer.

    It is also where who asked matters, the same for every tool:
    - a sensitive call waits for the person who asks to confirm it (`InWriting.confirm`): in the conversation when it
      is on their own account, in writing on that account when asked aloud on a shared device or in a turn nobody
      takes part in (an alert); a tool whose call their account is enough for (`account_vouches`) runs at once in
      such a conversation. The model never confirms anything itself: it asks, and the person answers;
    - a tool on someone's own data (`owner`) serves them only, and what it finds for a voice nobody recognised is
      written to them rather than said in the room.

    The tools of a provider `on_demand` are offered in a conversation once `find_tools` found them there, or once the
    model called one by its name (it read of it earlier in the conversation, before a restart), for the rest of that
    conversation: its next one starts without them. The model is told where to look (`guidance`).
    """

    name = "toolbox"

    def __init__(
        self,
        journal: Journal,
        tools: Iterable[Tool] = (),
        providers: Iterable[ToolProvider] = (),
        in_writing: InWriting | None = None,
        results: Results | None = None,
        blobs: BlobStore | None = None,
    ) -> None:
        self._journal, self._blobs = journal, blobs
        self._fixed = tuple(tools)
        self._providers = (*providers, *((results,) if results else ()))
        self.in_writing = in_writing  # set once built: it runs confirmed calls through this toolbox
        self._results = results
        self._late: set[asyncio.Task[None]] = set()  # deferred calls still running
        # each session's conversation where on-demand tools were found, and their names
        self._found: dict[SessionId, tuple[str | None, frozenset[str]]] = {}
        self._finder = Tool(
            spec=ToolSpec(
                FIND_TOOLS,
                "Search the tools kept aside by what they do; those found are offered to you for the rest of the "
                "conversation.",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "A few English keywords"}},
                    "required": ["query"],
                },
            ),
            run=self._find,
        )
        self._tools()  # fail early on duplicate names

    async def close(self) -> None:
        """Stop the deferred calls: their results never come back (`Returns` tells so after a restart)."""
        for task in tuple(self._late):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def guidance(self) -> str | None:
        """What the model is told of the tools kept aside, the same on every turn; `None` when there are none."""
        groups = self._groups()
        if not groups:
            return None
        return (
            f"More tools than those offered to you are kept aside, from: {', '.join(groups)}. When none of yours fits "
            f"what is asked, call {FIND_TOOLS}: what it finds is offered to you for the rest of the conversation."
        )

    def specs(self, context: ToolContext | None = None) -> tuple[ToolSpec, ...]:
        """What the model is offered in `context`: those offered everywhere, then the conversation's own and the
        on-demand tools found in it; without one, the tools offered everywhere."""
        aside = self._aside()
        found = self._found_in(context) if context is not None else frozenset()
        return tuple(_spec(t) for name, t in self._tools(context).items() if name not in aside or name in found)

    async def call(
        self, call: ToolCall, context: ToolContext, *, confirmed: bool = False, wait_s: float | None = None
    ) -> Called:
        """Run `call` for `context`; `confirmed`: the person already approved it (`InWriting.confirm`). `wait_s`: how
        long the turn waits for it before it goes on in the background; `None`, until it ends. Files it made come with
        it, or with its result when it went on in the background."""
        tool = self._tools(context).get(call.name)
        if tool is not None and call.name in self._aside():  # called by its name: it is the conversation's now
            self._keep(context, {call.name})
        await self._journal.publish(
            ToolCalled(
                source="toolbox",
                session=context.address.session,
                address=context.address,
                call_id=call.id,
                name=call.name,
                arguments=dict(call.arguments),
                person=context.person,
                exchange=context.exchange,
                connection_id=tool.connection if tool else None,
            )
        )
        started = time.monotonic()
        running = asyncio.create_task(self._result(call, tool, context, confirmed=confirmed), name=f"tool {call.name}")
        try:
            await asyncio.wait({running}, timeout=wait_s)
        except asyncio.CancelledError:  # the turn was cut: so is what it waited for
            running.cancel()
            raise
        if not running.done():
            return Called(await self._defer(call, context, running, started))
        called = running.result()
        await self._journal.publish(_ended(ToolCompleted, call, context, called, started))
        return called

    async def _defer(self, call: ToolCall, context: ToolContext, running: asyncio.Task[Called], started: float) -> str:
        output = json.dumps(
            {
                "pending": f"{call.name} is still running. Its result will come back in this conversation by itself: "
                "say so if it matters, do not wait for it or call it again."
            }
        )
        await self._journal.publish(
            ToolDeferred(
                source="toolbox",
                session=context.address.session,
                address=context.address,
                call_id=call.id,
                name=call.name,
                arguments=dict(call.arguments),
                output=output,
                person=context.person,
                exchange=context.exchange,
                thread=context.thread,
                asked=context.asked,
            )
        )

        async def returned() -> None:
            await self._journal.publish(_ended(ToolReturned, call, context, await running, started))

        late = asyncio.create_task(returned(), name=f"tool {call.name} returning")
        self._late.add(late)
        late.add_done_callback(self._late.discard)
        return output

    async def _result(self, call: ToolCall, tool: Tool | None, context: ToolContext, *, confirmed: bool) -> Called:
        try:
            ran = await self._run(call, tool, context, confirmed=confirmed)
        except ToolFailed as failure:
            return Called(_error(str(failure)), ok=False)
        except Exception as error:  # a broken tool must not break the conversation
            return Called(_error(f"{call.name} failed ({type(error).__name__})"), ok=False)
        output = _text(ran.output)
        if self._results is not None:
            output = await self._results.fit(call, output, context)
        blobs = self._blobs
        if blobs is None:
            if ran.files or ran.seen:
                logger.warning("%s gave files, but there is nowhere to keep them: they are left out", call.name)
            return Called(output)
        return Called(output, files=await _kept(blobs, ran.files), seen=await _kept(blobs, ran.seen))

    async def _run(self, call: ToolCall, tool: Tool | None, context: ToolContext, *, confirmed: bool) -> Made:
        """What the tool gave: for the model, files and pictures; `ToolFailed` says why it did not run, any other error
        that the tool broke."""
        if tool is None:
            raise ToolFailed(f"unknown tool {call.name!r}")
        missing = [name for name in _required(tool) if name not in call.arguments]
        if missing:
            raise ToolFailed(f"missing arguments: {', '.join(missing)}")
        arguments = call.arguments
        if tool.owner is not None and context.person != tool.owner:
            who = "ask who is asking first" if context.person is None else f"only {tool.owner} may use it"
            raise ToolFailed(f"this belongs to {tool.owner}: {who}")
        if tool.risk_of(arguments) is Risk.SENSITIVE and not confirmed and not (tool.account_vouches and context.live):
            return Made(await self._confirm(call, tool, context))
        try:
            async with asyncio.timeout(tool.timeout_s):
                ran = await tool.run(arguments, context)
        except TimeoutError:
            raise ToolFailed(f"{tool.name} did not answer within {tool.timeout_s:g} s") from None
        made = ran if isinstance(ran, Made) else Made(ran)
        if tool.owner is not None and not context.speaker.private and self.in_writing is not None:
            return Made(await self.in_writing.send(call, _text(made.output), context))
        return made

    async def _confirm(self, call: ToolCall, tool: Tool, context: ToolContext) -> ToolOutput:
        if context.person is None:
            raise ToolFailed("this is sensitive: ask who is asking, then they confirm it on their account")
        if self.in_writing is None:
            raise ToolFailed("this is sensitive and cannot be confirmed from here: it needs the person's own account")
        return await self.in_writing.confirm(call, context, about=tool.spec.description)

    def _tools(self, context: ToolContext | None = None) -> dict[str, Tool]:
        """The tools that may be called in `context` (only those of every conversation without one), by name: a call
        to any other is refused as unknown. In the order they are offered: those offered everywhere first, then those
        of `context` and the on-demand ones, by name, so that the model's cached prompt prefix is the same in every
        conversation. A tool that `looks` is only for a model that sees the pictures it takes."""
        found: dict[str, Tool] = {}
        always = [p for p in self._providers if not p.on_demand]
        finder = (self._finder,) if self._groups() else ()
        everywhere = (*self._fixed, *(t for p in always for t in p.tools()), *finder)
        here = sorted((t for p in self._providers for t in p.tools_for(context)), key=_name) if context else ()
        aside = sorted((t for p in self._providers if p.on_demand for t in p.tools()), key=_name)
        for tool in (*everywhere, *here, *aside):
            if tool.name in found:
                raise ContractError(f"two tools are named {tool.name!r}")
            found[tool.name] = tool
        sees = context is not None and context.sees
        return {name: tool for name, tool in found.items() if sees or not tool.looks}

    def _groups(self) -> list[str]:
        return [p.name for p in self._providers if p.on_demand]

    def _aside(self) -> frozenset[str]:
        """The names of the on-demand tools."""
        return frozenset(t.name for p in self._providers if p.on_demand for t in p.tools())

    def _found_in(self, context: ToolContext) -> frozenset[str]:
        """The on-demand tools found in `context`'s conversation; those of the session's earlier one are dropped."""
        session, conversation = context.address.session, _conversation(context)
        kept = self._found.get(session)
        if kept is None:
            return frozenset()
        if kept[0] != conversation:
            del self._found[session]
            return frozenset()
        return kept[1]

    def _keep(self, context: ToolContext, names: Iterable[str]) -> None:
        self._found[context.address.session] = (_conversation(context), self._found_in(context) | set(names))

    async def _find(self, arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
        """The on-demand tools whose group, name or description hold the most of the query's words, offered from
        now on in the conversation."""
        wanted = set(_WORDS.findall(str(arguments.get("query", "")).casefold()))
        scored = []
        for provider in (p for p in self._providers if p.on_demand):
            for tool in provider.tools():
                if tool.looks and not context.sees:
                    continue
                text = f"{provider.name} {tool.name} {tool.spec.description}".casefold().replace("_", " ")
                if score := sum(word in text for word in wanted):
                    scored.append((score, provider.name, tool))
        best = sorted(scored, key=lambda s: -s[0])[:FOUND_AT_MOST]
        if not best:
            return {"found": [], "groups": self._groups(), "hint": "nothing matches: try other words"}
        self._keep(context, (tool.name for _, _, tool in best))
        return {
            "found": [
                {"name": tool.name, "group": group, "description": _shortened(tool.spec.description)}
                for _, group, tool in best
            ]
        }


def _name(tool: Tool) -> str:
    return tool.name


def _conversation(context: ToolContext) -> str | None:
    return context.exchange.conversation_id if context.exchange is not None else None


def _shortened(text: str) -> str:
    return text if len(text) <= FOUND_CHARS else f"{text[: FOUND_CHARS - 1].rstrip()}…"


def _spec(tool: Tool) -> ToolSpec:
    """What the model sees of a tool: one that may need confirming says so."""
    if not tool.may_need_confirming:
        return tool.spec
    description = f"{tool.spec.description} Sensitive: the person confirms first."
    return ToolSpec(tool.spec.name, description, tool.spec.parameters)


async def _kept(blobs: BlobStore, files: tuple[Attachment, ...]) -> tuple[FileRef, ...]:
    return tuple([FileRef(await blobs.put(f.data, f.media_type), f.file_name) for f in files])


def _ended[E: ToolCompleted | ToolReturned](
    kind: type[E], call: ToolCall, context: ToolContext, called: Called, started: float
) -> E:
    """The record of what came back: within the turn (`ToolCompleted`) or after it (`ToolReturned`)."""
    return kind(
        source="toolbox",
        session=context.address.session,
        call_id=call.id,
        name=call.name,
        output=called.output,
        ok=called.ok,
        duration_s=round(time.monotonic() - started, 3),
        files=called.files,
        seen=called.seen,
        exchange=context.exchange,
    )


def _text(output: ToolOutput) -> str:
    return output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)


def _required(tool: Tool) -> Sequence[str]:
    required = tool.spec.parameters.get("required", ())
    return [str(name) for name in required] if isinstance(required, list | tuple) else []


def _error(reason: str) -> str:
    return json.dumps({"error": reason}, ensure_ascii=False)
