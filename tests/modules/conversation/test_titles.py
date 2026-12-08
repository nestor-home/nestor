"""Each conversation of a channel whose conversations are listed is titled once, from its first exchange; a model
that fails leaves it untitled, and lists fall back to its first words."""

from nestor.core import ProviderError
from nestor.modules.channels import Address, Exchange, Medium
from nestor.modules.conversation import AssistantTurn, ConversationTitled, ConversationTitles, UserTurn
from nestor.modules.identity import Speaker
from nestor.modules.journal import Journal
from nestor.testing.cognition.model import ScriptedModel
from nestor.testing.journal import MemoryEventLog

TELEGRAM = Address("telegram", "42")


async def exchange(journal: Journal, conversation: str, said: str, answered: str, address: Address = TELEGRAM) -> None:
    turn = Exchange(conversation_id=conversation, turn_id=f"{conversation}-{said}")
    session = address.session
    await journal.publish(
        UserTurn(
            source="test",
            session=session,
            address=address,
            text=said,
            exchange=turn,
            medium=Medium.WRITTEN,
            speaker=Speaker.unknown(),
        )
    )
    await journal.publish(AssistantTurn(source="test", session=session, address=address, text=answered, exchange=turn))


async def titled(journal: Journal, address: Address) -> ConversationTitled:
    """The title of a new exchange at `address`, a listed channel's, once written: titles are written one after the
    other, so every answer before it was looked at first."""
    written = journal.subscribe(ConversationTitled)
    await exchange(journal, "last", "Une dernière question", "Voilà.", address)
    try:
        while True:
            title = await written.next(timeout_s=2)
            if isinstance(title, ConversationTitled) and title.session == address.session:
                return title
    finally:
        written.close()


async def test_a_session_is_titled_once_from_its_first_exchange() -> None:
    journal = Journal(MemoryEventLog())
    model = ScriptedModel('"Allumer le salon."', "Autre chose")
    titles = ConversationTitles(journal, model, ["telegram"], assistant="Richie", language="French")
    async with titles:
        await exchange(journal, "c1", "Allume le salon", "C'est fait.")
        await exchange(journal, "c1", "Et la cuisine ?", "Aussi.")
        await exchange(journal, "c2", "Le lendemain", "Bonjour.")  # a later conversation of the same chat
        other = await titled(journal, Address("telegram", "43"))
    first, last = await journal.history(ConversationTitled)
    assert (first.conversation_id, first.title, first.session) == ("c1", "Allumer le salon", TELEGRAM.session)
    assert (last, last.title) == (other, "Autre chose")
    assert len(model.requests) == 2, "the next answers and conversations of the session are not titled again"
    assert "Allume le salon" in str(model.requests[0].messages[1].content)


async def test_a_model_that_fails_leaves_the_conversation_untitled_and_the_next_ones_go_on() -> None:
    def down(request: object) -> str:
        raise ProviderError("scripted", "down", transient=True)

    journal = Journal(MemoryEventLog())
    async with ConversationTitles(journal, ScriptedModel(down, "Météo de demain"), ["telegram"], assistant="Richie"):
        await exchange(journal, "c1", "Bonjour", "Bonjour !")
        next_one = await titled(journal, Address("telegram", "43"))
    assert (next_one.title, await journal.history(ConversationTitled)) == ("Météo de demain", [next_one])


async def test_the_conversations_of_a_channel_nobody_lists_cost_no_title() -> None:
    journal = Journal(MemoryEventLog())
    model = ScriptedModel("Allumer le salon")
    async with ConversationTitles(journal, model, ["web"], assistant="Richie"):
        await exchange(journal, "c1", "Allume le salon", "C'est fait.")
        listed = await titled(journal, Address("web", "chat-1"))
    assert len(model.requests) == 1 and await journal.history(ConversationTitled) == [listed]
