"""`look`: the agent takes a picture of a room through a satellite that films there and looks at it.

Whoever speaks to a satellite may ask what it sees in their room ("what do you see in front of you", "look at what I
hold"): they are there, as the camera is. Only someone speaking there opens it that way (`ToolContext.asked`): a turn
Nestor opened by itself (an alert, a task's result) carries words nobody said in the room. Another room is for a person
who may see it, with the same rights as in the admin (`MediaSessions`): their account's role, and the device's list;
only an account vouches for who asks there (a voice or a name only personalises): asked aloud or by someone the channel
does not authenticate, the agent says to ask from their own account. Either way the camera's own rules (its switch,
quiet hours, presence) decide whether it films. Offered only to a model that sees images (`Tool.looks`), and only where
it can work (`tools_for`): in the conversation of a room a camera films, opened by someone speaking there, and to an
account that may see a room a camera films. The picture is kept as any other (`SnapshotTaken`, `SNAPSHOT_DAYS` days) and
is not sent to anyone: the model looks at it and answers.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from nestor.core import PersonId
from nestor.modules.accounts import Account
from nestor.modules.channels import Attachment, AttachmentKind
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import Made, Risk, Tool, ToolContext, ToolFailed, ToolProvider
from nestor.modules.identity import Identified
from nestor.modules.satellites.media import MediaRefused, MediaSessions, Offer, Viewer
from nestor.modules.satellites.types import VIDEO_CAPTURE, Purpose

VIEW = frozenset({Purpose.VIEW})
TIMEOUT_S = 20.0  # a device answers a picture within 10 s (`SNAPSHOT_WAIT_S`)


class Accounts(Protocol):
    def of_person(self, person: PersonId) -> Account | None:
        """The person's active account, if they have one."""
        ...


class LookTools(ToolProvider):
    name = "look"

    def __init__(self, media: MediaSessions, accounts: Accounts, *, rooms_on: frozenset[str] = frozenset()) -> None:
        """`rooms_on`: the channels whose conversations are rooms (the satellites')."""
        self._media, self._accounts, self._rooms_on = media, accounts, rooms_on

    def tools(self) -> Sequence[Tool]:
        return ()

    def tools_for(self, context: ToolContext) -> Sequence[Tool]:
        filmed = {s.room for s in self._media.devices() if VIDEO_CAPTURE in s.capabilities}
        here = {room} if (room := self._here(context)) else set()
        rooms = sorted((here | self._viewable(context)) & filmed)
        if not rooms:
            return ()
        spec = ToolSpec(
            "look",
            "Take a picture now through a camera and look at it: what is in front of the satellite you are spoken "
            "to through (what someone holds, who is there), or in another room, for a person who may see that room "
            "and asks from their own account. The picture goes to you only; describe what matters.",
            {
                "type": "object",
                "properties": {
                    "room": {
                        "type": "string",
                        "enum": rooms,
                        "description": "the room to look at; leave it out for the one you are spoken to in",
                    }
                },
            },
        )
        return (Tool(spec=spec, run=self.look, risk=Risk.READ, looks=True, timeout_s=TIMEOUT_S),)

    def _here(self, context: ToolContext) -> str | None:
        """The room of a satellite someone speaks through: they are there, as its camera is, and see it already."""
        return context.address.conversation if context.asked and context.address.channel in self._rooms_on else None

    def _viewable(self, context: ToolContext) -> set[str]:
        """The rooms the person asking from their own account may see, whether a camera films there now or not."""
        person = context.person if context.speaker.by is Identified.ACCOUNT else None
        account = self._accounts.of_person(person) if person else None
        if account is None:
            return set()
        return {o.satellite.room for o in self._media.offers(Viewer.of(account.principal())) if o.view}

    async def look(self, arguments: Mapping[str, object], context: ToolContext) -> Made:
        here = self._here(context)
        room = str(arguments.get("room") or here or "")
        if not room:
            raise ToolFailed("say which room to look at")
        viewer = Viewer(None, context.person, VIEW, VIEW) if room == here else self._viewer(context)
        cameras = [o for o in self._media.offers(viewer) if o.view and o.satellite.room == room]
        if not cameras:
            raise ToolFailed(f"{context.person or 'they'} may not see {room}, or no camera films there")
        return await self._picture(room, cameras, viewer)

    def _viewer(self, context: ToolContext) -> Viewer:
        """Who looks at a room they are not in: their account, which says what they may see."""
        person = context.person if context.speaker.by is Identified.ACCOUNT else None
        account = self._accounts.of_person(person) if person else None
        if account is None:
            raise ToolFailed("looking at another room needs to know for sure who asks: they ask from their own account")
        return Viewer.of(account.principal())

    async def _picture(self, room: str, cameras: list[Offer], viewer: Viewer) -> Made:
        filming = [o for o in cameras if o.off is None]
        if not filming:  # each of its cameras is off now, and the household says why
            raise ToolFailed(
                f"the cameras of {room} do not film now: {', '.join(sorted({str(o.off) for o in cameras}))}"
            )
        connected = [o for o in filming if o.linked is not None] or filming
        try:
            taken, jpeg = await self._media.snapshot(connected[0].satellite.id, viewer)
        except MediaRefused as refused:
            raise ToolFailed(f"no picture of {room}: {refused}") from None
        picture = Attachment(kind=AttachmentKind.IMAGE, data=jpeg, media_type="image/jpeg", name=taken.name)
        return Made({"room": room, "picture": "taken now, attached for you to look at"}, seen=(picture,))
