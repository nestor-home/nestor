"""The thread a person has with Nestor on the web (`agent.chat`): one for good, as on a messaging app. They write in it
from the admin, on any of their devices; what happens in it (their message taken, Nestor writing, each message it
sends, how far they read it) reaches every page they have open on the live stream (`GET /live`), and what Nestor
brings them by itself on the web arrives there too. Needs a `web` channel in the configuration and an account linked
to a person of the household. The thread is read from the journal; its files at
`/journal/{position}/attachments/{index}`."""

import asyncio
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from nestor.admin.api.v1.access import Member, member
from nestor.admin.api.v1.chat.schemas import (
    ChatMessageIn,
    ChatReactionIn,
    ChatSeenIn,
    ChatSentOut,
    ChatThreadOut,
    ChatUnreadOut,
    MentionOut,
)
from nestor.admin.api.v1.chat.thread import Thread, quoted
from nestor.admin.api.v1.errors import ApiError, not_found
from nestor.admin.api.v1.security import Caller
from nestor.admin.state import state
from nestor.modules.channels import Attachment, ChatChannel, InboundMessage, Sender
from nestor.modules.conversation import AssistantTurn, UserTurn
from nestor.modules.household import Person

router = APIRouter(tags=["chat"])


@dataclass(frozen=True, slots=True)
class Chatting:
    """Who writes, and where: the web, their thread on it, their person and their account."""

    caller: Caller
    web: ChatChannel
    thread: Thread
    person: Person
    account: str


def chatting(request: Request, writer: Annotated[Member, Depends(member)]) -> Chatting:
    """404 without a web channel, 403 for a caller who is no one of the household."""
    nestor = state(request).nestor
    web = nestor.chat
    if web is None:
        raise ApiError(404, "chat_off")
    person = nestor.household.person(writer.person)
    return Chatting(writer.caller, web, Thread(web.thread(person.id)), person, writer.account)


Chat = Annotated[Chatting, Depends(chatting)]


@router.get("/chat")
async def get_chat(
    request: Request,
    chat: Chat,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ChatThreadOut:
    """The caller's thread, a page at a time from the newest: its messages before position `before`, oldest first;
    how far it was read and what Nestor wrote since."""
    nestor, thread = state(request).nestor, chat.thread
    (entries, earlier), seen = await asyncio.gather(
        thread.page(nestor.journal.log, before=before, limit=limit), nestor.read_marks.seen(chat.account)
    )
    reactions = await thread.reactions(nestor.journal.log, entries)
    return ChatThreadOut(
        messages=thread.messages(entries, chat.caller.phrasebook, nestor.config.persona.name, reactions=reactions),
        before=earlier,
        unread=await thread.unread(nestor.journal.log, seen),
    )


@router.get("/chat/unread")
async def get_chat_unread(request: Request, chat: Chat) -> ChatUnreadOut:
    """The thread's session, how far the caller read it and what Nestor wrote there since: what the sidebar counts."""
    nestor = state(request).nestor
    return await chat.thread.unread(nestor.journal.log, await nestor.read_marks.seen(chat.account))


@router.post("/chat/seen")
async def mark_chat_seen(request: Request, chat: Chat, body: ChatSeenIn) -> ChatUnreadOut:
    """The page showed the thread up to `position`; never moves back. The account's other pages hear it (`read`)."""
    nestor = state(request).nestor
    seen = await nestor.read_marks.mark(chat.account, body.position)
    chat.web.seen(chat.person.id, seen)
    return await chat.thread.unread(nestor.journal.log, seen)


@router.get("/chat/mentions")
async def list_chat_mentions(request: Request, chat: Chat) -> list[MentionOut]:
    """What the caller's messages can name with `@handle`: the household's people, the home's rooms, the executors,
    the connected accounts they may use. Any channel reads the same handles in a message's text."""
    return [MentionOut.of(m) for m in state(request).nestor.agent.mentions.available(chat.person)]


@router.post("/chat/messages", status_code=202)
async def post_chat_message(request: Request, chat: Chat, body: ChatMessageIn) -> ChatSentOut:
    """Write in the thread, under the id the page gave the message: taken at once, answered in the background, what
    happens told on the live stream. Sent again under the same id, it is taken once. A message that comes while an
    answer is being written is taken all the same. `reply_to`: the message of the thread it answers, which Nestor
    reads with it; 404 when the thread has none there."""
    nestor = state(request).nestor
    if chat.web.taken(body.id) or await chat.thread.holds(nestor.journal.log, body.id):
        return ChatSentOut(id=body.id)
    answered = await _message(request, chat, body.reply_to) if body.reply_to is not None else None
    message = InboundMessage(
        address=chat.thread.address,
        sender=Sender(chat.account, chat.person.name, chat.person.id),
        text=body.text.strip(),
        attachments=tuple(
            Attachment(kind=f.kind, data=f.data, media_type=f.media_type, name=f.name) for f in body.files
        ),
        replies_to=quoted(answered) if answered else None,
        id=body.id,
    )
    chat.web.say(message)
    return ChatSentOut(id=body.id)


@router.post("/chat/stop", status_code=204)
async def stop_chat_answer(chat: Chat) -> None:
    """Stop the answer being written: what was written so far stays, marked as stopped."""
    await chat.web.stop(chat.person.id)


@router.put("/chat/messages/{position}/reaction", status_code=204)
async def react_in_chat(request: Request, chat: Chat, position: int, body: ChatReactionIn) -> None:
    """React to the message of the thread at `position` (the caller's or Nestor's) with an emoji, in place of the
    caller's reaction to it if they had one. Every page of the thread hears it (`reaction`); Nestor is told in its next
    turn, and does not answer it."""
    message = await _message(request, chat, position)
    await chat.web.react(chat.person.id, message.id, body.emoji)


@router.delete("/chat/messages/{position}/reaction", status_code=204)
async def unreact_in_chat(request: Request, chat: Chat, position: int) -> None:
    """Take the caller's reaction to the message of the thread at `position` away."""
    message = await _message(request, chat, position)
    await chat.web.react(chat.person.id, message.id, None)


async def _message(request: Request, chat: Chatting, position: int) -> UserTurn | AssistantTurn:
    """The thread's message at `position`; 404 when there is none."""
    found = await chat.thread.message(state(request).nestor.journal.log, position)
    if found is None:
        raise not_found("chat_message_unknown")
    return found
