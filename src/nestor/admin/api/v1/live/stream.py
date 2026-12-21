"""One live stream per open page, as Server-Sent Events: the journal's new entries the caller may read, what the agent
does, and the caller's thread (its messages and reactions as they are logged, whether Nestor writes, how far it was
read).

The journal is read from its log after the stream's position, woken when something more is logged: nothing is missed,
and a page that comes back resumes after the last entry it had (`Last-Event-ID`). What is not logged (the agent's
activity, whether Nestor writes, the unread count) is sent as it stands when the page connects, then as it changes."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from nestor.admin.api.v1.agent.schemas import AgentActivityOut
from nestor.admin.api.v1.chat.schemas import ChatRole
from nestor.admin.api.v1.chat.thread import Thread, role_of
from nestor.admin.api.v1.journal.feed import Feed
from nestor.admin.api.v1.live.schemas import (
    LiveActivityOut,
    LiveHelloOut,
    LiveItemOut,
    LiveMessageOut,
    LiveReactionOut,
    LiveReadOut,
    LiveTypingOut,
)
from nestor.admin.api.v1.security import Caller
from nestor.admin.state import AdminState
from nestor.modules.accounts import Scope
from nestor.modules.channels import Page, ThreadSeen, Typing
from nestor.modules.conversation import MessageReacted
from nestor.modules.journal import LogQuery

BATCH = 200  # journal entries read at once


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
    closing = asyncio.ensure_future(admin.closing.wait())
    monitor = nestor.activity if caller.principal.can(Scope.AGENT_READ) else None
    sent: AgentActivityOut | None = None
    waits: set[asyncio.Future[Any]] = set()

    thread = reading() if reading else None  # open while the stream is: closed with it
    seen = await nestor.read_marks.seen(thread.account) if thread else 0

    async def read() -> str:
        """How far the thread was read, and what Nestor wrote since, counted now."""
        assert thread is not None
        return frame(LiveReadOut(seen=seen, unread=await thread.thread.unread(log, seen)))

    try:
        yield "retry: 3000\n\n"
        yield frame(
            LiveHelloOut(stream=thread.page.id if thread else None, resumed=resumed, position=position), position
        )
        if thread is not None:
            yield await read()
        while True:
            # what tells of a change, each taken before reading what it tells of
            changes = [nestor.journal.changed()]
            if monitor is not None:
                changes.append(monitor.changes())
                if (activity := AgentActivityOut.of(monitor.current())) != sent:
                    sent = activity
                    yield frame(LiveActivityOut(activity=activity))
            if thread is not None:  # what was told before reading the log
                changes.append(thread.page.changed())
                for news in thread.page.news():
                    match news:
                        case Typing(typing, working):
                            tool, site = (working.tool, working.site) if working else (None, None)
                            yield frame(LiveTypingOut(typing=typing, tool=tool, site=site))
                        case ThreadSeen(position=moved, unread=unread):  # counted once for every page
                            seen = moved
                            yield frame(LiveReadOut(seen=seen, unread=unread))
            entries = await log.read(LogQuery(after=position, limit=BATCH))
            frames: list[tuple[int, str]] = []
            if feed is not None:
                frames += [
                    (e.position, frame(LiveItemOut(item=i), e.position)) for e in entries if (i := await feed.item(e))
                ]
            wrote = False  # Nestor wrote in the thread: the unread count moves
            if thread is not None:
                for at, news in thread.thread.news(entries, words, assistant):
                    if isinstance(news, MessageReacted):
                        frames.append((at, frame(_reaction(news), at)))
                    else:
                        frames.append((at, frame(LiveMessageOut(message=news), at)))
                        wrote = wrote or news.role is not ChatRole.PERSON
            for _, text in sorted(frames, key=lambda f: f[0]):
                yield text
            if entries:
                position = entries[-1].position
            if wrote:
                yield await read()
            if not signed_in(admin, caller) or closing.done() or (thread is not None and thread.page.closed):
                return
            if len(entries) == BATCH:  # more to read
                continue
            waits = {asyncio.ensure_future(change.wait()) for change in changes}
            done, _ = await asyncio.wait(
                {*waits, closing}, timeout=admin.settings.heartbeat_s, return_when=asyncio.FIRST_COMPLETED
            )
            for pending in waits:
                pending.cancel()
            if not done:
                yield ": heartbeat\n\n"
    finally:
        for pending in waits:
            pending.cancel()
        closing.cancel()
        if thread is not None:
            thread.page.close()


def _reaction(event: MessageReacted) -> LiveReactionOut:
    return LiveReactionOut(message=event.message, by=role_of(event.person), emoji=event.emoji)


def signed_in(admin: AdminState, caller: Caller) -> bool:
    """The caller's session is still open, on an account still enabled."""
    if caller.session is None or not admin.sessions.alive(caller.session):
        return False
    account = admin.accounts.accounts.get(caller.session.account_id or "")
    return account is not None and not account.disabled
