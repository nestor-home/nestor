"""One live stream per open page, as Server-Sent Events: the journal's new entries the caller may read, what the agent
does, and the caller's thread (its messages and reactions as they are logged, whether Nestor writes, how far it was
read).

The journal is read from its log after the stream's position: the subscription only wakes the loop, so nothing is
missed, and a page that comes back resumes after the last entry it had (`Last-Event-ID`). What is not logged (the
agent's activity, whether Nestor writes, the unread count) is sent as it stands when the page connects, then as
it changes."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from nestor.admin.api.v1.agent.schemas import AgentActivityOut
from nestor.admin.api.v1.chat.thread import Thread, reactor
from nestor.admin.api.v1.journal.feed import Feed
from nestor.admin.api.v1.live.schemas import (
    LiveActivityOut,
    LiveFileOut,
    LiveHelloOut,
    LiveItemOut,
    LiveMessageOut,
    LiveReactionOut,
    LiveReadOut,
    LiveReceivedOut,
    LiveTypingOut,
)
from nestor.admin.api.v1.security import Caller
from nestor.admin.state import AdminState
from nestor.modules.accounts import Scope
from nestor.modules.channels import Page, Received, ThreadNews, ThreadSeen, Typing
from nestor.modules.conversation import AnswerFailed, AssistantTurn, MessageReacted
from nestor.modules.journal import LogQuery

BATCH = 200  # journal entries read at once
SAID = frozenset({AssistantTurn.event_type, AnswerFailed.event_type})  # what Nestor writes: the unread count moves


@dataclass(frozen=True, slots=True)
class Reading:
    """The caller's thread, as their page reads it: `page` hears it live; `account` read it up to its read mark."""

    thread: Thread
    page: Page
    account: str


def frame(event: BaseModel, position: int | None = None) -> str:
    """A Server-Sent Event: the event as JSON, with the journal position it resumes after, when it has one."""
    head = f"id: {position}\n" if position is not None else ""
    return f"{head}data: {event.model_dump_json()}\n\n"


async def events(
    admin: AdminState,
    caller: Caller,
    *,
    position: int,
    resumed: bool,
    feed: Feed | None,
    reading: Callable[[], Reading] | None,
) -> AsyncIterator[str]:
    """From after `position`, until the client leaves, its session ends, its page cannot keep up or the server
    stops. `reading` opens the caller's thread, when they have one."""
    nestor = admin.nestor
    log, words, assistant = nestor.journal.log, caller.phrasebook, nestor.config.persona.name
    subscription = nestor.journal.subscribe()
    closing = asyncio.ensure_future(admin.closing.wait())
    monitor = nestor.activity if caller.principal.can(Scope.AGENT_READ) else None
    sent: AgentActivityOut | None = None
    waits: set[asyncio.Future[Any]] = set()

    thread = reading() if reading else None  # open while the stream is: closed with it

    async def unread() -> str:
        assert thread is not None
        seen = await nestor.read_marks.seen(thread.account)
        return frame(LiveReadOut(unread=await thread.thread.unread(log, seen)))

    try:
        yield "retry: 3000\n\n"
        yield frame(LiveHelloOut(stream=thread.page.id if thread else None, resumed=resumed), position)
        if thread is not None:
            yield await unread()
        while True:
            changed = asyncio.ensure_future(monitor.changes().wait()) if monitor else None  # before reading it
            if monitor is not None and (activity := AgentActivityOut.of(monitor.current())) != sent:
                sent = activity
                yield frame(LiveActivityOut(activity=activity))
            if thread is not None:  # what was told before reading the log
                for news in thread.page.news():
                    if (said := await _said(news, unread)) is not None:
                        yield said
            entries = await log.read(LogQuery(after=position, limit=BATCH))
            frames: list[tuple[int, str]] = []
            if feed is not None:
                frames += [
                    (e.position, frame(LiveItemOut(item=i), e.position)) for e in entries if (i := await feed.item(e))
                ]
            if thread is not None:
                changes = await thread.thread.changes(log, entries, words, assistant)
                frames += [(at, frame(LiveMessageOut(message=message), at)) for at, message in changes]
                frames += [(at, frame(_reaction(event), at)) for at, event in thread.thread.reacted(entries)]
            for _, text in sorted(frames, key=lambda f: f[0]):
                yield text
            if entries:
                position = entries[-1].position
            if thread is not None and any(thread.thread.holding(e) and e.type in SAID for e in entries):
                yield await unread()
            more = len(entries) == BATCH
            gone = not signed_in(admin, caller) or closing.done() or (thread is not None and thread.page.closed)
            if more or gone:
                if changed:
                    changed.cancel()
                if gone:
                    return
                continue
            woken = asyncio.ensure_future(subscription.next())
            heard = asyncio.ensure_future(thread.page.changed()) if thread else None
            waits = {woken, closing} | ({changed} if changed else set()) | ({heard} if heard else set())
            done, _ = await asyncio.wait(waits, timeout=admin.settings.heartbeat_s, return_when=asyncio.FIRST_COMPLETED)
            for pending in waits - {closing} - done:
                pending.cancel()
            if not done:
                yield ": heartbeat\n\n"
    finally:
        for pending in waits:
            pending.cancel()
        closing.cancel()
        subscription.close()
        if thread is not None:
            thread.page.close()


async def _said(news: ThreadNews, unread: Callable[[], Awaitable[str]]) -> str | None:
    """The thread's news as the page reads it."""
    match news:
        case Received(id, text, at, files):
            shown = [LiveFileOut(kind=f.kind, media_type=f.media_type, name=f.name) for f in files]
            return frame(LiveReceivedOut(id=id, text=text, at=at, files=shown))
        case Typing(typing, working):
            tool, site = (working.tool, working.site) if working else (None, None)
            return frame(LiveTypingOut(typing=typing, tool=tool, site=site))
        case ThreadSeen():
            return await unread()
    return None


def _reaction(event: MessageReacted) -> LiveReactionOut:
    return LiveReactionOut(message=event.message, by=reactor(event), emoji=event.emoji)


def signed_in(admin: AdminState, caller: Caller) -> bool:
    """The caller's session is still open, on an account still enabled."""
    if caller.session is None or not admin.sessions.alive(caller.session):
        return False
    account = admin.accounts.accounts.get(caller.session.account_id or "")
    return account is not None and not account.disabled
