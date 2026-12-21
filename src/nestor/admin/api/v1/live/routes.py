"""The live stream: one per open page, everything the admin shows as it happens (Server-Sent Events). The journal's new
entries the caller may read (`journal.read.*`), what the agent does (`agent.read`), and the caller's thread with Nestor
(`agent.chat`): a message sent on any of their devices, Nestor writing, each message it sends, how far they read
it. A page tells whether the thread is in front of the person on it (`PUT /live/{stream}/viewing`): while one is,
nothing rings on their devices."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from nestor.admin.api.v1.access import Member, member
from nestor.admin.api.v1.chat.thread import Thread
from nestor.admin.api.v1.errors import not_found
from nestor.admin.api.v1.journal.feed import Feed, Filters
from nestor.admin.api.v1.live.schemas import LiveEventOut, LiveViewingIn
from nestor.admin.api.v1.live.stream import Reading, events
from nestor.admin.api.v1.security import Caller, allowed
from nestor.admin.state import state
from nestor.modules.accounts import Scope
from nestor.modules.channels import ChatChannel
from nestor.modules.journal import LogQuery

router = APIRouter(tags=["live"])
Listener = Annotated[
    Caller, Depends(allowed(Scope.JOURNAL_READ_ALL, Scope.JOURNAL_READ_OWN, Scope.AGENT_READ, Scope.AGENT_CHAT))
]


@router.get(
    "/live",
    response_class=StreamingResponse,
    responses={
        200: {
            "model": LiveEventOut,
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
            "description": (
                "Server-Sent Events: each `data` is a `LiveEventOut` as JSON, named by its `type`; comment lines as "
                "heartbeats. `hello` first, then what stands now, then everything as it happens. Events read from the "
                "journal (`item`, `message`) and `hello` carry an `id`, the journal position the stream resumes after "
                "(`Last-Event-ID`, or `after`); without either, it starts with what is logged next."
            ),
        }
    },
)
async def stream_live(
    request: Request,
    caller: Listener,
    after: Annotated[int | None, Query(ge=0)] = None,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    admin = state(request)
    nestor = admin.nestor
    reads = caller.principal.can(Scope.JOURNAL_READ_ALL) or caller.principal.can(Scope.JOURNAL_READ_OWN)
    feed = await Feed.of(admin, caller.principal, Filters(), caller.phrasebook) if reads else None
    resume = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    if resume is None:
        newest = await nestor.journal.log.read(LogQuery(limit=1, newest_first=True))
        start = newest[0].position if newest else 0
    else:
        start = resume
    return StreamingResponse(
        events(
            admin, caller, position=start, resumed=resume is not None, feed=feed, reading=_reading(nestor.chat, caller)
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.put("/live/{stream}/viewing", status_code=204)
async def set_live_viewing(
    request: Request, stream: str, body: LiveViewingIn, writer: Annotated[Member, Depends(member)]
) -> None:
    """Whether the thread is in front of the person on the page of this stream (`hello.stream`): shown, and the page
    visible. While it is on one of their pages, nothing rings on their devices; a page that closes stops it."""
    web = state(request).nestor.chat
    page = web.page(stream) if web is not None else None
    if page is None or page.account != writer.account:
        raise not_found("live_stream_unknown")
    page.viewing = body.viewing


def _reading(web: ChatChannel | None, caller: Caller) -> Callable[[], Reading] | None:
    """How the stream opens the caller's thread, once it starts: theirs, when they are someone of the household who
    writes to Nestor and the web is served."""
    person, account = caller.person, caller.account_id
    if web is None or person is None or account is None or not caller.principal.can(Scope.AGENT_CHAT):
        return None
    return lambda: Reading(Thread(web.thread(person)), web.open(person, account), account)
