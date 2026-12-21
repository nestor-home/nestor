"""A person's thread with Nestor on the web: one per person, read backwards by pages; each message, theirs and
Nestor's, heard whole on every page they have open as it is logged, Nestor seen writing in between with the tools it
begins to use, and the files sent; what Nestor wrote to them on the web, and not elsewhere; and how far they read it,
on every device."""

import asyncio
import base64
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from nestor.admin.api.v1.chat.schemas import FILE_LIMIT, ChatFileIn
from nestor.core import PersonId, SessionId
from nestor.modules.accounts import Role
from nestor.modules.channels import Address, Exchange, Medium
from nestor.modules.cognition.model import ModelRequest, ToolCall, ToolSpec
from nestor.modules.cognition.tools import Made, Risk, Tool, ToolContext
from nestor.modules.conversation import About, AssistantTurn, NotificationTurn, Source, UserTurn
from nestor.modules.identity import Speaker
from nestor.testing.channels import DEVIS, SONG

from ....harness import Api, EventStream, Harness

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
THREAD = ("message", "reaction", "read", "typing")  # what a page hears of its thread


async def heard(stream: EventStream, said: str) -> list[dict[str, Any]]:
    """What the page hears of the thread until `said` is answered (Nestor wrote, or its page heard it logged, and Nestor
    is done), and what Nestor sent is logged."""
    events: list[dict[str, Any]] = []
    while not (
        (said in sent_by_them(events) or any(e["type"] == "typing" and e["typing"] for e in events))
        and writing(events) is False
    ):
        events.append((await stream.next(*THREAD, timeout_s=5))[1])
    while True:  # what it sent comes from the journal: soon after, or already there
        try:
            events.append((await stream.next(*THREAD, timeout_s=0.3))[1])
        except TimeoutError:
            return events


def writing(events: list[dict[str, Any]]) -> bool | None:
    """Whether Nestor writes, as the page last heard; `None` before it heard."""
    return next((e["typing"] for e in reversed(events) if e["type"] == "typing"), None)


def sent_by_nestor(events: list[dict[str, Any]]) -> list[str]:
    return [e["message"]["text"] for e in events if e["type"] == "message" and e["message"]["role"] != "person"]


def sent_by_them(events: list[dict[str, Any]]) -> list[str]:
    """The ids of the person's messages the page heard."""
    return [e["message"]["id"] for e in events if e["type"] == "message" and e["message"]["role"] == "person"]


async def send(api: Api, text: str = "", **body: Any) -> str:
    """Write in the thread; the id the message is logged under."""
    sent = {"id": uuid4().hex, "text": text, **body}
    response = await api.post("/api/v1/chat/messages", sent)
    assert (response.status_code, response.content) == (202, b""), response.text
    return sent["id"]


async def unread(api: Api) -> dict[str, Any]:
    """How far the thread was read and what Nestor wrote since, as a page that opens hears it."""
    async with EventStream(api) as page:
        return (await page.next("read"))[1]


async def say(api: Api, text: str = "", **body: Any) -> list[dict[str, Any]]:
    """Write in the thread, and what a page of the person hears of it until it is answered."""
    async with EventStream(api) as stream:
        await stream.next("hello")
        return await heard(stream, await send(api, text, **body))


async def test_nestor_is_seen_writing_then_each_message_comes_whole_without_its_tools(tmp_path: Path) -> None:
    replies = (
        ToolCall("c1", "lights", {"room": "salon"}),
        ToolCall("c2", "read_page", {"url": "https://www.example.org/menu", "public": True}),
        ToolCall("c3", "read_page", {"url": "http://192.168.1.10/admin"}),
        "C'est allumé.",
    )
    async with Harness(tmp_path, chat=True, replies=replies) as admin:
        api = await admin.api()
        events = await say(api, "Allume le salon")
        thread = (await api.get("/api/v1/chat")).json()

    sent, answer = thread["messages"]
    kinds = [e["type"] for e in events]
    assert kinds[:2] == ["read", "typing"] and not events[1]["typing"], "how the thread stands, first"
    assert [(e["typing"], e["tool"], e["site"]) for e in events if e["type"] == "typing"][1:] == [
        (True, None, None),
        (True, "lights", None),
        (True, "read_page", "example.org"),
        (True, "read_page", None),
        (False, None, None),
    ], "writing, with the site a tool says it reads and nothing it does not say, then done"
    assert [e["message"] for e in events if e["type"] == "message"] == [sent, answer], "whole, as the thread reads them"
    assert not any("text" in e for e in events), "nothing of the answer before it is sent"
    assert [(m["role"], m["text"]) for m in thread["messages"]] == [
        ("person", "Allume le salon"),
        ("assistant", "C'est allumé."),
    ], "the tools it used are not part of the thread"
    assert (thread["seen"], thread["before"]) == (0, None)


async def test_an_answer_no_model_could_write_stays_failed_in_the_chat(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, down=True) as admin:
        api = await admin.api()
        events = await say(api, "Allume le salon")
        thread = (await api.get("/api/v1/chat")).json()

    assert [e["message"]["role"] for e in events if e["type"] == "message"] == ["person", "failed"]
    assert [(m["role"], m["text"]) for m in thread["messages"]] == [
        ("person", "Allume le salon"),
        ("failed", "Richie n'a pas pu répondre : aucun modèle n'a répondu"),
    ]


async def test_every_page_of_the_person_hears_their_thread_and_nobody_elses_does(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Bonjour Mathis.",)) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        mathis, mathilde = await admin.api(), await admin.api("mathilde")
        async with EventStream(mathis) as mac, EventStream(mathis) as phone, EventStream(mathilde) as hers:
            hellos = [(await page.next("hello"))[1] for page in (mac, phone, hers)]
            said = await send(mathis, "Bonjour")
            on_mac, on_phone = await heard(mac, said), await heard(phone, said)
            await admin.nestor.journal.publish(turn_of(Address("web", "mathilde"), "Pour Mathilde."))
            theirs = [(await hers.next(*THREAD))[1] for _ in range(3)]

    assert len({h["stream"] for h in hellos}) == 3, "each page its own"
    assert [e for e in on_mac if e["type"] != "read"] == [e for e in on_phone if e["type"] != "read"]
    assert sent_by_nestor(on_phone) == ["Bonjour Mathis."]
    assert [e["type"] for e in theirs] == ["read", "typing", "message"], "her own thread, as it stands, then hers"
    assert theirs[2]["message"]["text"] == "Pour Mathilde.", "nothing of his"


async def test_a_page_that_opens_while_nestor_writes_hears_it_at_once(tmp_path: Path) -> None:
    words = " ".join(f"mot{i}" for i in range(40))
    async with Harness(tmp_path, chat=True, replies=(words,), word_delay_s=0.01) as admin:
        api = await admin.api()
        async with EventStream(api) as first:
            await first.next("hello")
            said = await send(api, "Compte")
            await first.next("typing")
            async with EventStream(api) as late:
                _, hello = await late.next("hello")
                events = await heard(late, said)

    assert not hello["resumed"]
    assert [(e["type"], e.get("typing")) for e in events][:2] == [("read", None), ("typing", True)], (
        "as it stands, first"
    )
    assert sent_by_nestor(events) == [words]


async def test_a_message_sent_again_under_its_id_is_logged_and_answered_once(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Une fois.", "Deux fois.")) as admin:
        api = await admin.api()
        body = {"id": uuid4().hex, "text": "Bonjour"}
        async with EventStream(api) as page:
            await page.next("hello")
            first, again = [await api.post("/api/v1/chat/messages", body) for _ in range(2)]
            await heard(page, body["id"])
        later = await api.post("/api/v1/chat/messages", body)  # once logged
        before_a_restart = UserTurn(
            id=uuid4().hex,
            source="chat",
            session=SessionId("web:mathis"),
            address=Address("web", "mathis"),
            text="Avant",
            medium=Medium.WRITTEN,
            speaker=Speaker.account(PersonId("mathis")),
            exchange=Exchange(conversation_id="c1", turn_id="t0"),
        )
        await admin.nestor.journal.publish(before_a_restart)
        async with EventStream(api) as page:
            await page.next("typing")
            logged = await api.post("/api/v1/chat/messages", {"id": before_a_restart.id, "text": "Avant"})
            with pytest.raises(TimeoutError):
                await page.next("message", timeout_s=0.3)
        thread = (await api.get("/api/v1/chat")).json()

    assert [r.status_code for r in (first, again, later, logged)] == [202, 202, 202, 202]
    assert [(m["role"], m["text"]) for m in thread["messages"]] == [
        ("person", "Bonjour"),
        ("assistant", "Une fois."),
        ("person", "Avant"),
    ], "logged once, whether it was before the server started or since"


async def test_a_message_that_comes_while_nestor_writes_takes_over(tmp_path: Path) -> None:
    long = " ".join(f"mot{i}" for i in range(100))
    async with Harness(tmp_path, chat=True, replies=(long, "Libre."), word_delay_s=0.01) as admin:
        api = await admin.api()
        async with EventStream(api) as page:
            await page.next("hello")
            first = await send(api, "Raconte")
            await asyncio.sleep(0.2)  # being written
            second = await send(api, "Et alors ?")
            events = await heard(page, second)

    assert sent_by_them(events) == [first, second], "taken, not refused"
    assert sent_by_nestor(events) == ["Libre."], "what was being written is abandoned"


async def test_stopping_abandons_what_was_being_written(tmp_path: Path) -> None:
    long = " ".join(f"mot{i}" for i in range(200))
    async with Harness(tmp_path, chat=True, replies=(long,), word_delay_s=0.01) as admin:
        api = await admin.api()
        async with EventStream(api) as page:
            await page.next("hello")
            said = await send(api, "Raconte")
            await asyncio.sleep(0.2)
            assert (await api.post("/api/v1/chat/stop")).status_code == 204
            events = await heard(page, said)

    assert writing(events) is False
    assert long not in sent_by_nestor(events), "nothing of it shows whole"


async def test_reading_the_thread_on_one_device_is_heard_on_the_others(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Un.",)) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        api = await admin.api()
        await say(api, "Premier")
        last = (await api.get("/api/v1/chat")).json()["messages"][-1]["position"]
        async with EventStream(api) as phone, EventStream(await admin.api("mathilde")) as hers:
            _, before = await phone.next("read")
            await hers.next("read")
            await api.post("/api/v1/chat/seen", {"position": last})
            _, after = await phone.next("read")
            with pytest.raises(TimeoutError):
                await hers.next("read", timeout_s=0.2)

    assert (before["unread"], after) == (1, {"type": "read", "seen": last, "unread": 0})


def turn_of(address: Address, text: str) -> AssistantTurn:
    return AssistantTurn(
        source="courier",
        session=address.session,
        address=address,
        text=text,
        exchange=Exchange(conversation_id="c9", turn_id="n9"),
    )


async def test_the_thread_is_read_backwards_by_pages_never_splitting_a_turn(tmp_path: Path) -> None:
    replies = [x for n in range(4) for x in (ToolCall(f"c{n}", "lights", {"room": "salon"}), f"Fait {n}.")]
    async with Harness(tmp_path, chat=True, replies=tuple(replies)) as admin:
        api = await admin.api()
        for n in range(4):
            await say(api, f"Demande {n}")
        pages, before = [], None
        while True:
            page = (await api.get("/api/v1/chat", limit=3, **({"before": before} if before else {}))).json()
            pages.append([m["text"] for m in page["messages"]])
            if (before := page["before"]) is None:
                break

    assert pages[0][-1] == "Fait 3." and [t for p in reversed(pages) for t in p] == [
        t for n in range(4) for t in (f"Demande {n}", f"Fait {n}.")
    ], "every message once, the newest page first"
    assert all(p[0].startswith("Demande") for p in pages), "each page opens with a turn"
    assert len(pages) > 1, "a page holds about as many as asked, however many more it reads"


async def test_a_person_reads_and_writes_only_their_own_thread(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Pour Mathis.",)) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        await admin.account("robot", Role.ADMIN)
        await say(await admin.api(), "Secret")
        mathilde = await admin.api("mathilde")
        hers = (await mathilde.get("/api/v1/chat")).json()
        nobody = await (await admin.api("robot")).get("/api/v1/chat")

    assert (hers["seen"], hers["messages"]) == (0, [])
    assert (nobody.status_code, nobody.json()["error"]["code"]) == (403, "chat_needs_person")


async def test_without_a_web_channel_the_chat_is_off(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        response = await (await admin.api()).get("/api/v1/chat")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "chat_off")


async def test_a_photo_is_kept_with_the_message_and_served_from_the_journal(tmp_path: Path) -> None:
    photo = {"kind": "image", "media_type": "image/png", "name": "salon.png", "data": base64.b64encode(PNG).decode()}
    async with Harness(tmp_path, chat=True, replies=("Joli salon.",)) as admin:
        api = await admin.api()
        await say(api, files=[photo])
        (sent, _) = (await api.get("/api/v1/chat")).json()["messages"]
        (file,) = sent["files"]
        served = await api.get(f"/api/v1/journal/{file['position']}/attachments/{file['index']}")

    assert (sent["text"], file["kind"], file["name"], file["size"]) == ("", "image", "salon.png", len(PNG))
    assert served.content == PNG


async def test_a_document_and_an_audio_file_made_for_an_answer_are_served_with_it(tmp_path: Path) -> None:
    async def correct(arguments: Mapping[str, object], context: ToolContext) -> Made:
        return Made({"made": "the quote and the song, sent with your answer"}, (DEVIS, SONG))

    replies = (ToolCall("c1", "correct_quote", {}), "Voici le devis corrigé.")
    async with Harness(tmp_path, chat=True, replies=replies) as admin:
        admin.home.tools.given += (
            Tool(spec=ToolSpec("correct_quote", "Corrects the quote."), run=correct, risk=Risk.READ),
        )
        api = await admin.api()
        events = await say(api, "Corrige le devis")
        answer = (await api.get("/api/v1/chat")).json()["messages"][-1]
        served = [await api.get(f"/api/v1/journal/{f['position']}/attachments/{f['index']}") for f in answer["files"]]

    assert answer["text"] == "Voici le devis corrigé."
    assert [(f["name"], f["kind"], f["media_type"]) for f in answer["files"]] == [
        ("devis.pdf", "file", "application/pdf"),
        ("chanson.mp3", "audio", "audio/mpeg"),
    ], "by the names the tool gave them"
    assert [r.content for r in served] == [DEVIS.data, SONG.data]
    live = [e["message"] for e in events if e["type"] == "message" and e["message"]["id"] == answer["id"]]
    assert live == [answer], "the pages hear the answer once, with its files"


async def test_a_message_says_something_in_a_file_the_server_can_read(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True) as admin:
        api = await admin.api()
        empty = await api.post("/api/v1/chat/messages", {"id": uuid4().hex, "text": "  "})
        garbled = await api.post(
            "/api/v1/chat/messages",
            {"id": uuid4().hex, "files": [{"kind": "file", "media_type": "text/plain", "data": "not base64!"}]},
        )
        unnamed = await api.post("/api/v1/chat/messages", {"text": "Bonjour"})
        misnamed = await api.post("/api/v1/chat/messages", {"id": "../../journal", "text": "Bonjour"})
        backwards = await api.get("/api/v1/chat", before=0)
        too_far = await api.post("/api/v1/chat/seen", {"position": -1})
    assert {r.status_code for r in (empty, garbled, unnamed, misnamed, backwards, too_far)} == {422}


async def test_a_message_names_people_rooms_executors_and_its_writers_accounts(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("C'est parti.",)) as admin:
        api = await admin.api()
        offered = {(m["kind"], m["handle"]) for m in (await api.get("/api/v1/chat/mentions")).json()}
        await say(api, f"Avec @{next(iter(admin.nestor.tasks.executors))}, éteins le @Salon")
        (sent, _) = (await api.get("/api/v1/chat")).json()["messages"]

    assert {("person", "mathis"), ("person", "mathilde"), ("room", "salon"), ("room", "cuisine")} <= offered
    assert ("executor", next(iter(admin.nestor.tasks.executors))) in offered
    assert [(m["kind"], m["label"]) for m in sent["mentions"]][1] == ("room", "Salon"), "as written, loosely"


async def test_nobody_else_reads_a_chat_through_the_journal_or_its_files(tmp_path: Path) -> None:
    photo = {"kind": "image", "media_type": "image/png", "data": base64.b64encode(PNG).decode()}
    async with Harness(tmp_path, chat=True, replies=("Vu.",)) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        mathis = await admin.api()
        await say(mathis, "Mon secret", files=[photo])
        thread = (await mathis.get("/api/v1/chat")).json()
        (sent, _), session = thread["messages"], "web:mathis"
        mathilde = await admin.api("mathilde")
        journal = (await mathilde.get("/api/v1/journal", session=session)).json()["items"]
        file = await mathilde.get(f"/api/v1/journal/{sent['position']}/attachments/0")
        stop = await mathilde.post("/api/v1/chat/stop")
        anonymous = await (await admin.api(None)).get("/api/v1/chat")
    assert journal == [] and file.status_code == 404
    assert stop.status_code == 204, "her own thread, which answers nothing"
    assert anonymous.status_code == 401


async def test_what_nestor_brings_them_by_itself_reads_as_its_messages_and_what_rang_elsewhere_stays_there(
    tmp_path: Path,
) -> None:
    """A task's result came to Mathis on the web: it reads as any of Nestor's messages, unread. The one that went to
    another channel he reads rang there, and stays there."""
    elsewhere = Address("memory", "user")  # one of his accounts, on another channel
    async with Harness(tmp_path, chat=True, replies=("Bonjour.",)) as admin:
        api = await admin.api()
        await say(api, "Bonjour")
        web = Address("web", "mathis")
        for address, turn, text in ((web, "n1", "Ton analyse est finie."), (elsewhere, "n2", "Sur l'autre canal.")):
            for event in (
                NotificationTurn(
                    source="courier",
                    session=address.session,
                    address=address,
                    text="Report: tout est vert",
                    about=About(Source.TASK, "t1", "completed"),
                    exchange=Exchange(conversation_id="c9", turn_id=turn),
                    person=PersonId("mathis"),
                ),
                AssistantTurn(
                    source="courier",
                    session=address.session,
                    address=address,
                    text=text,
                    exchange=Exchange(conversation_id="c9", turn_id=turn),
                ),
            ):
                await admin.nestor.journal.publish(event)
        thread = (await api.get("/api/v1/chat")).json()
        read = await unread(api)

    assert [(m["role"], m["text"]) for m in thread["messages"]][2:] == [("assistant", "Ton analyse est finie.")]
    assert read["unread"] == 2, "the answer and the message it brought by itself"


async def test_how_far_a_thread_was_read_never_moves_back_and_unread_counts_what_came_after(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Un.", "Deux.")) as admin:
        api = await admin.api()
        await say(api, "Premier")
        first = await unread(api)
        await say(api, "Second")
        before = await unread(api)
        last = (await api.get("/api/v1/chat")).json()["messages"][-1]["position"]
        async with EventStream(api) as page:
            await page.next("read")
            marked = await api.post("/api/v1/chat/seen", {"position": last})
            _, read = await page.next("read")
            await api.post("/api/v1/chat/seen", {"position": 1})
            _, back = await page.next("read")
        seen = (await api.get("/api/v1/chat")).json()["seen"]
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        hers = await unread(await admin.api("mathilde"))

    assert (first["seen"], first["unread"]) == (0, 1)
    assert (before["seen"], before["unread"]) == (0, 2)
    assert marked.status_code == 204
    assert read == back == {"type": "read", "seen": last, "unread": 0}, "an older position never moves it back"
    assert seen == last
    assert (hers["seen"], hers["unread"]) == (0, 0), "each reads their own"


def test_a_file_is_measured_as_sent_not_as_its_base64() -> None:
    def sent(size: int) -> ChatFileIn:
        data = base64.b64encode(b"x" * size).decode()
        return ChatFileIn.model_validate({"kind": "file", "media_type": "text/plain", "data": data})

    assert len(sent(FILE_LIMIT).data) == FILE_LIMIT, "20 MB of file, 27 MB of base64"
    with pytest.raises(ValidationError):
        sent(FILE_LIMIT + 1)


async def test_a_reaction_shows_under_its_message_everywhere_and_nestor_hears_of_it_without_answering(
    tmp_path: Path,
) -> None:
    asked: list[ModelRequest] = []

    def answer(text: str) -> Callable[[ModelRequest], str]:
        return lambda request: asked.append(request) or text

    async with Harness(tmp_path, chat=True, replies=(answer("Bonjour Mathis."), answer("Demain, soleil."))) as admin:
        api = await admin.api()
        await say(api, "Salut")
        mine, nestors = (await api.get("/api/v1/chat")).json()["messages"]
        async with EventStream(api) as phone:
            await phone.next("hello")
            loved = await api.put(f"/api/v1/chat/messages/{nestors['position']}/reaction", {"emoji": "❤️"})
            liked = await api.put(f"/api/v1/chat/messages/{nestors['position']}/reaction", {"emoji": "👍"})
            await api.put(f"/api/v1/chat/messages/{mine['position']}/reaction", {"emoji": "😂"})
            await api.delete(f"/api/v1/chat/messages/{mine['position']}/reaction")
            heard_live = [(await phone.next("reaction"))[1] for _ in range(4)]
        await asyncio.sleep(0.1)
        answered_before = len(asked)
        reacted = (await api.get("/api/v1/chat")).json()["messages"]
        await say(api, "Et demain ?")
        wrong = await api.put(f"/api/v1/chat/messages/{nestors['position']}/reaction", {"emoji": "ok"})
        elsewhere = await api.put("/api/v1/chat/messages/999999/reaction", {"emoji": "👍"})

    assert (loved.status_code, liked.status_code) == (204, 204)
    assert [(e["message"], e["by"], e["emoji"]) for e in heard_live] == [
        (nestors["id"], "person", "❤️"),
        (nestors["id"], "person", "👍"),
        (mine["id"], "person", "😂"),
        (mine["id"], "person", None),
    ], "every page hears each reaction given or taken away"
    assert [m["reactions"] for m in reacted] == [[], [{"by": "person", "emoji": "👍"}]], "one each, the last"
    assert answered_before == 1, "a reaction asks for no answer"
    told = asked[-1].messages[0].content
    assert 'Mathis: 👍 to your message "Bonjour Mathis."' in told, "told in the next turn"
    assert "❤️" not in told and "😂" not in told, "only what stands"
    assert (wrong.status_code, elsewhere.status_code) == (422, 404)


async def test_nestor_may_only_react_and_then_no_message_is_sent(tmp_path: Path) -> None:
    replies = (ToolCall("c1", "react", {"emoji": "🙏"}), "")
    async with Harness(tmp_path, chat=True, replies=replies) as admin:
        api = await admin.api()
        async with EventStream(api) as page:
            await page.next("hello")
            said = await send(api, "Merci !")
            events = await heard(page, said)
        thread = (await api.get("/api/v1/chat")).json()
        read = await unread(api)

    [reaction] = [e for e in events if e["type"] == "reaction"]
    assert (reaction["message"], reaction["by"], reaction["emoji"]) == (said, "assistant", "🙏")
    assert sent_by_nestor(events) == [], "no empty message"
    assert [(m["role"], m["text"], m["reactions"]) for m in thread["messages"]] == [
        ("person", "Merci !", [{"by": "assistant", "emoji": "🙏"}])
    ]
    assert read["unread"] == 0, "nothing to read: nothing rings"


async def test_a_message_answers_another_which_the_thread_quotes_and_nestor_reads(tmp_path: Path) -> None:
    asked: list[ModelRequest] = []

    def answer(request: ModelRequest) -> str:
        asked.append(request)
        return "Entendu."

    async with Harness(tmp_path, chat=True, replies=("On dîne à 20 h ou à 21 h ?", answer, answer)) as admin:
        api = await admin.api()
        await say(api, "Organise le dîner")
        _, question = (await api.get("/api/v1/chat")).json()["messages"]
        await say(api, "À 21 h", reply_to=question["position"])
        await say(api, "Merci")
        reply = (await api.get("/api/v1/chat")).json()["messages"][2]
        nowhere = await api.post("/api/v1/chat/messages", {"id": uuid4().hex, "text": "Oui", "reply_to": 999999})

    assert reply["reply_to"] == {"id": question["id"], "role": "assistant", "text": "On dîne à 20 h ou à 21 h ?"}
    quoted = '[In reply to your message: "On dîne à 20 h ou à 21 h ?"]\nÀ 21 h'
    assert asked[0].messages[-1].content == quoted, "with the message it answers"
    assert quoted in [m.content for m in asked[1].messages], "and so on, in the conversation"
    assert nowhere.status_code == 404


async def test_a_stream_opened_after_the_thread_was_read_says_whether_something_came_in_between(
    tmp_path: Path,
) -> None:
    """The page reads the thread, then opens its stream, which brings what is logged after it opened: a message logged
    in between is after the position the thread was read at, and not after the stream's."""
    async with Harness(tmp_path, chat=True) as admin:
        api = await admin.api()
        read = (await api.get("/api/v1/chat")).json()
        async with EventStream(api) as page:
            _, quiet = await page.next("hello")
        web = Address("web", "mathis")
        between = AssistantTurn(
            source="courier",
            session=web.session,
            address=web,
            text="Ton analyse est finie.",
            exchange=Exchange(conversation_id="c9", turn_id="n1"),
        )
        await admin.nestor.journal.publish(between)
        async with EventStream(api) as page:
            _, later = await page.next("hello")
        again = (await api.get("/api/v1/chat")).json()

    assert quiet["position"] == read["position"], "nothing came in between"
    [logged] = [m for m in again["messages"] if m["text"] == "Ton analyse est finie."]
    assert read["position"] < logged["position"] <= later["position"] == again["position"]
