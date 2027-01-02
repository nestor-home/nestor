"""Delivers the messages the agent was asked to pass on, once, even across restarts, and tells whoever
asked when one could not reach its person."""

import asyncio
import contextlib

from nestor.core import Component
from nestor.modules.conversation import About, Notification, Source
from nestor.modules.household import Household, Person
from nestor.modules.initiative.delivery.courier import Courier
from nestor.modules.initiative.messaging.book import MessageBook
from nestor.modules.initiative.messaging.events import MessageRequested
from nestor.modules.journal import Subscription


class Messenger(Component):
    name = "messenger"

    def __init__(self, book: MessageBook, household: Household, courier: Courier) -> None:
        self.book, self.household, self.courier = book, household, courier
        self._subscription: Subscription | None = None
        self._worker: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._subscription = self.book.journal.subscribe(MessageRequested)
        for message in self.book.pending():
            await self.deliver(message)
        self._worker = asyncio.create_task(self._listen(self._subscription), name="messenger")

    async def close(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        if self._worker is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None

    async def deliver(self, message: MessageRequested) -> None:
        person = self.household.person(message.to)
        sender = self.household.person(message.requested_by) if message.requested_by else None
        sent = await self.courier.deliver(
            person,
            Notification(
                self._instruction(message, person, sender),
                About(Source.MESSAGE, message.message_id),
                must_tell=True,
                acts=False,  # told only: whoever decided acts in their own conversation
            ),
            unprompted=sender is None or sender.id != person.id,  # passed on; what they asked for themselves answers
            # the conversation it was asked in is a way back only to whoever asked: never someone else's
            origin=message.origin if sender is not None and sender.id == person.id else None,
            written=message.in_writing,
            to=self.courier.reach.on(person, message.channel) if message.channel else None,
        )
        if sent is not None:
            await self.book.delivered(message.message_id, sent.address)
            return
        await self.book.undelivered(message.message_id)
        if sender is not None and sender.id != person.id:
            await self.courier.deliver(
                sender,
                Notification(
                    f"You could not reach {person.name} to pass this on: {message.text}\n"
                    "Tell them that the message did not get through.",
                    About(Source.MESSAGE, message.message_id, "undelivered"),
                    must_tell=True,
                ),
                unprompted=False,
                origin=message.origin,
            )

    def _instruction(self, message: MessageRequested, person: Person, sender: Person | None) -> str:
        """What to tell, from whom; passed on for someone else, what they say back about it goes back to them."""
        if sender is not None and sender.id != person.id:
            return (
                f"{sender.name} asked you to pass this on to {person.name}: {message.text}\n"
                f"Tell it, nothing else. What {person.name} says back about it, you pass on to {sender.name} with "
                "message_person, in their own words."
            )
        if sender is None and message.origin is not None:  # someone at home nobody knows, on a shared device
            place = message.origin.conversation
            return f"Someone at home, in {place}, asked you to pass this on to {person.name}: {message.text}"
        return f"What to tell {person.name}: {message.text}"

    async def _listen(self, subscription: Subscription) -> None:
        async for event in subscription:
            if isinstance(event, MessageRequested):
                await self.deliver(event)
