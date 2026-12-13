"""A household, a journal and an agent wired with doubles: the conversation without any provider."""

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from nestor.adapters.i18n import FluentLocalizer, catalogue_dirs
from nestor.core import PersonId, utc_now
from nestor.core.i18n import Locale
from nestor.modules.channels import Address, InboundMessage, Medium, Sender, Surface
from nestor.modules.cognition.tools import Results, Tool, Toolbox, ToolProvider
from nestor.modules.conversation import (
    Agent,
    AgentSettings,
    Attachments,
    ContextProvider,
    LocalCommands,
    Mentions,
    ModelChoice,
    Persona,
    Speakers,
    WhoIsHome,
)
from nestor.modules.household import Account, Household, Person
from nestor.modules.identity import Heard
from nestor.modules.journal import BlobStore, Journal
from nestor.testing.cognition.model import Reply, ScriptedModel
from nestor.testing.journal import MemoryBlobStore, MemoryEventLog

MATHIS = Person(id=PersonId("mathis"), name="Mathis", accounts=(Account.parse("telegram:42"),))
TELEGRAM = Address("telegram", "42")
VOICE = Address("voice", "salon")

type Surfaces = Callable[[Address, Medium], Surface]


def on(channel: str | None = None, **fields: Any) -> Surfaces:
    """The test channels: `voice`, a device of the room its address names, anyone at home may use; the others bare,
    `channel` with `fields` (`sends`, `conversation_ends_after_s`…)."""

    def surface(address: Address, medium: Medium) -> Surface:
        if address.channel == "voice":
            return Surface(
                channel="voice",
                name="Reachy",
                medium=medium,
                room=address.conversation,
                shared=True,
                abilities=("speak aloud", "hear the room"),
                style="Use [laughs] sparingly.",
            )
        bare = Surface.bare(address, medium)
        return replace(bare, **fields) if address.channel == channel else bare

    return surface


def message(
    text: str,
    address: Address = TELEGRAM,
    sender: str = "42",
    medium: Medium | None = None,
    heard: Heard | None = None,
    *,
    aside: bool = False,
) -> InboundMessage:
    """A turn, said on the voice channel (a shared device: whoever is in the room) unless `medium` says otherwise,
    typed elsewhere from an account; `aside`: heard once the assistant answered."""
    shared = address.channel == "voice"
    said = Medium.SPOKEN if shared else Medium.WRITTEN
    return InboundMessage(
        address=address,
        sender=None if shared else Sender(sender),
        text=text,
        medium=medium or said,
        heard=heard,
        aside=aside,
    )


type MakeAgent = Callable[..., Agent]


@pytest.fixture
def journal() -> Journal:
    return Journal(MemoryEventLog())


@pytest.fixture
def make_agent(journal: Journal) -> MakeAgent:
    def make(
        *replies: Reply,
        model: ScriptedModel | None = None,
        models: ModelChoice | None = None,
        tools: Iterable[Tool] = (),
        providers: Iterable[ToolProvider] = (),
        context: Iterable[ContextProvider] = (),
        settings: AgentSettings | None = None,
        clock: Callable[[], datetime] = utc_now,
        surfaces: Surfaces | None = None,
        presence: WhoIsHome | None = None,
        speakers: Speakers | None = None,
        household: Household | None = None,
        attachments: Attachments | None = None,
        mentions: Mentions | None = None,
        results: Results | None = None,
        blobs: BlobStore | None = None,
        commands: LocalCommands | None = None,
    ) -> Agent:
        return Agent(
            models=models or ModelChoice.single(model or ScriptedModel(*replies)),
            persona=Persona(
                name="Richie",
                character="Tu es Richie, le robot de la maison.",
                locale=Locale("fr-FR"),
                language="French",
                timezone="Europe/Paris",
            ),
            journal=journal,
            household=household or Household([MATHIS]),
            toolbox=Toolbox(
                journal, tools, [*providers, *([speakers] if speakers else ())], results=results, blobs=blobs
            ),
            localizer=FluentLocalizer(catalogue_dirs(["nestor"])),
            surfaces=surfaces or on(),
            presence=presence,
            context=context,
            settings=settings,
            commands=commands,
            clock=clock,
            speakers=speakers,
            mentions=mentions,
            attachments=attachments or Attachments(MemoryBlobStore()),
        )

    return make
