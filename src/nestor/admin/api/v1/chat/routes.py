"""The thread a person has with Nestor on the web (`agent.chat`): one for good, as on a messaging app. They write in it
from the admin and read each answer as it is written; what Nestor brings them by itself arrives there too, or shows
there from the other channel it went to. Needs a `web` channel in the configuration and an account linked to a person
of the household. The thread is read from the journal; its files at `/journal/{position}/attachments/{index}`."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from nestor.admin.api.v1.chat.schemas import (
    ChatMessageIn,
    ChatSeenIn,
    ChatStreamOut,
    ChatThreadOut,
    ChatUnreadOut,
    MentionOut,
)
from nestor.admin.api.v1.chat.thread import Thread
from nestor.admin.api.v1.errors import ApiError
from nestor.admin.api.v1.security import Caller, allowed
from nestor.admin.state import state
from nestor.modules.accounts import Scope
from nestor.modules.channels import Attachment, ChatBusy, ChatChannel, InboundMessage, LiveAnswer, Sender
from nestor.modules.household import Person

router = APIRouter(tags=["chat"])
Chatter = Annotated[Caller, Depends(allowed(Scope.AGENT_CHAT))]
STREAM = "application/x-ndjson"
STREAMED: dict[int | str, dict[str, Any]] = {
    200: {
        "model": ChatStreamOut,
        "content": {STREAM: {}},
        "description": "The answer as it is written: one `ChatStreamOut` per line, `done` last",
    }
}


@dataclass(frozen=True, slots=True)
class Chatting:
    """Who writes, and where: the web, their thread on it, their person and their account."""

    caller: Caller
    web: ChatChannel
    thread: Thread
    person: Person
    account: str


def chatting(request: Request, caller: Chatter) -> Chatting:
    """404 without a web channel, 403 for a caller who is no one of the household."""
    nestor = state(request).nestor
    web = nestor.chat
    if web is None:
        raise ApiError(404, "chat_off")
    if caller.person is None or caller.account_id is None:
        raise ApiError(403, "chat_needs_person")
    person = nestor.household.person(caller.person)
    return Chatting(caller, web, Thread.of(web.thread(person.id), person, nestor.reach), person, caller.account_id)


Chat = Annotated[Chatting, Depends(chatting)]


@router.get("/chat")
async def get_chat(
    request: Request,
    chat: Chat,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ChatThreadOut:
    """The caller's thread, a page at a time from the newest: its messages before position `before`, oldest first,
    with the tools called on the way; how far it was read and what Nestor wrote since."""
    nestor, thread = state(request).nestor, chat.thread
    entries, earlier = await thread.page(nestor.journal.log, before=before, limit=limit)
    seen = await nestor.read_marks.seen(chat.account)
    return ChatThreadOut(
        session=thread.address.session,
        sessions=thread.sessions,
        messages=thread.messages(entries, chat.caller.phrasebook, nestor.config.persona.name, nestor.channel_kinds),
        before=earlier,
        answering=chat.web.following(thread.address) is not None,
        seen=seen,
        unread=await thread.unread(nestor.journal.log, seen),
    )


@router.get("/chat/unread")
async def get_chat_unread(request: Request, chat: Chat) -> ChatUnreadOut:
    """How far the caller read their thread and what Nestor wrote there since: what the sidebar counts."""
    nestor = state(request).nestor
    seen = await nestor.read_marks.seen(chat.account)
    return ChatUnreadOut(seen=seen, unread=await chat.thread.unread(nestor.journal.log, seen))


@router.post("/chat/seen")
async def mark_chat_seen(request: Request, chat: Chat, body: ChatSeenIn) -> ChatUnreadOut:
    """The page showed the thread up to `position`; never moves back."""
    nestor = state(request).nestor
    seen = await nestor.read_marks.mark(chat.account, body.position)
    return ChatUnreadOut(seen=seen, unread=await chat.thread.unread(nestor.journal.log, seen))


@router.post("/chat/viewing", status_code=204)
async def mark_chat_viewing(request: Request, chat: Chat) -> None:
    """The thread is in front of the person (the page is visible and focused): nothing rings on their devices for the
    next 45 seconds. The page says it on opening, every 20 seconds while it stays, and when it is in front again."""
    state(request).nestor.push.viewing(chat.account)


@router.get("/chat/mentions")
async def list_chat_mentions(request: Request, chat: Chat) -> list[MentionOut]:
    """What the caller's messages can name with `@handle`: the household's people, the home's rooms, the executors,
    the connected accounts they may use. Any channel reads the same handles in a message's text."""
    return [MentionOut.of(m) for m in state(request).nestor.agent.mentions.available(chat.person)]


@router.post("/chat/messages", response_class=StreamingResponse, responses=STREAMED)
async def post_chat_message(chat: Chat, body: ChatMessageIn) -> Response:
    """Write in the thread and stream the answer. The answer goes on if the page is left: `GET /chat/answer` follows
    it again. 409 while the previous answer is still being written."""
    message = InboundMessage(
        address=chat.thread.address,
        sender=Sender(chat.account, chat.person.name, chat.person.id),
        text=body.text.strip(),
        attachments=tuple(
            Attachment(kind=f.kind, data=f.data, media_type=f.media_type, name=f.name) for f in body.files
        ),
    )
    try:
        live = chat.web.say(message)
    except ChatBusy:
        raise ApiError(409, "chat_busy") from None
    return _stream(live)


@router.get("/chat/answer", response_class=StreamingResponse, responses=STREAMED)
async def follow_chat_answer(chat: Chat) -> Response:
    """The answer being written in the thread, from its start; 204 when none is."""
    live = chat.web.following(chat.thread.address)
    return _stream(live) if live is not None else Response(status_code=204)


@router.post("/chat/stop", status_code=204)
async def stop_chat_answer(chat: Chat) -> None:
    """Stop the answer being written: what was written so far stays, marked as stopped."""
    live = chat.web.following(chat.thread.address)
    if live is not None:
        await live.stop()


def _stream(live: LiveAnswer) -> StreamingResponse:
    async def lines() -> AsyncIterator[str]:
        async for part in live.parts():
            yield ChatStreamOut.of(part).model_dump_json(exclude_none=True) + "\n"
        yield ChatStreamOut(type="done").model_dump_json(exclude_none=True) + "\n"

    return StreamingResponse(lines(), media_type=STREAM, headers={"X-Accel-Buffering": "no"})
