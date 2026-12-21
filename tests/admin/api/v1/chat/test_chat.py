"""A person's thread with Nestor on the web: one per person, read backwards by pages, the answer read as it is
written, with the tools Nestor begins to use on the way, and the files sent; what Nestor wrote to them on the web, and
not elsewhere; and how far they read it."""

import asyncio
import base64
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from nestor.admin.api.v1.chat.schemas import FILE_LIMIT, ChatFileIn
from nestor.core import PersonId
from nestor.modules.accounts import Role
from nestor.modules.channels import Address, Exchange
from nestor.modules.cognition.model import ToolCall, ToolSpec
from nestor.modules.cognition.tools import Made, Risk, Tool, ToolContext
from nestor.modules.conversation import About, AssistantTurn, NotificationTurn, Source
from nestor.testing.channels import DEVIS, SONG

from ....harness import Api, Harness

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines()]


def written(stream: list[dict[str, Any]]) -> str:
    return "".join(part.get("text", "") for part in stream if part["type"] == "text")


async def say(api: Api, text: str = "", **body: Any) -> list[dict[str, Any]]:
    response = await api.post("/api/v1/chat/messages", {"text": text, **body})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return lines(response.text)


async def test_an_answer_streams_what_nestor_is_at_then_stays_in_the_chat_without_its_tools(tmp_path: Path) -> None:
    replies = (
        ToolCall("c1", "lights", {"room": "salon"}),
        ToolCall("c2", "read_page", {"url": "https://www.example.org/menu", "public": True}),
        ToolCall("c3", "read_page", {"url": "http://192.168.1.10/admin"}),
        "C'est allumé.",
    )
    async with Harness(tmp_path, chat=True, replies=replies) as admin:
        api = await admin.api()
        stream = await say(api, "Allume le salon")
        thread = (await api.get("/api/v1/chat")).json()

    assert [p["type"] for p in stream][-1] == "done"
    assert [p for p in stream if p["type"] == "working"] == [
        {"type": "working", "tool": "lights"},
        {"type": "working", "tool": "read_page", "site": "example.org"},
        {"type": "working", "tool": "read_page"},
    ], "the site a tool says it reads, and nothing it does not say"
    assert [p["type"] for p in stream].index("working") < [p["type"] for p in stream].index("text")
    assert written(stream) == "C'est allumé."
    assert [(m["role"], m["text"]) for m in thread["messages"]] == [
        ("person", "Allume le salon"),
        ("assistant", "C'est allumé."),
    ], "the tools it used are not part of the thread"
    sent, answer = thread["messages"]
    assert stream[0] == {"type": "said", "id": sent["id"]}, "the page knows its message in the thread at once"
    assert [p for p in stream if p["type"] == "end"] == [{"type": "end", "last": True, "id": answer["id"]}]
    assert (thread["unread"]["session"], thread["answering"], thread["before"]) == ("web:mathis", False, None)


async def test_an_answer_no_model_could_write_fails_on_the_page_and_stays_failed_in_the_chat(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, down=True) as admin:
        api = await admin.api()
        stream = await say(api, "Allume le salon")
        thread = (await api.get("/api/v1/chat")).json()

    assert [p["type"] for p in stream] == ["said", "failed", "done"]
    assert [(m["role"], m["text"]) for m in thread["messages"]] == [
        ("person", "Allume le salon"),
        ("failed", "Richie n'a pas pu répondre : aucun modèle n'a répondu"),
    ]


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

    assert (hers["unread"]["session"], hers["messages"], hers["unread"]["unread"]) == ("web:mathilde", [], 0)
    assert (nobody.status_code, nobody.json()["error"]["code"]) == (403, "chat_needs_person")


async def test_without_a_web_channel_the_chat_is_off(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        response = await (await admin.api()).get("/api/v1/chat")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "chat_off")


async def test_stopping_abandons_the_message_being_written_and_frees_the_chat(tmp_path: Path) -> None:
    """An answer is given whole: what was being written when stopped was never seen, and is dropped."""
    long = " ".join(f"mot{i}" for i in range(200))
    async with Harness(tmp_path, chat=True, replies=(long, "Libre."), word_delay_s=0.01) as admin:
        api = await admin.api()
        answering = asyncio.create_task(say(api, "Raconte"))
        while not (await api.get("/api/v1/chat")).json()["answering"]:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)
        busy = await api.post("/api/v1/chat/messages", {"text": "Et alors ?"})
        assert (await api.post("/api/v1/chat/stop")).status_code == 204
        stream = await answering
        stopped = (await api.get("/api/v1/chat")).json()["messages"][-1]
        again = await say(api, "Et alors ?")

    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "chat_busy")
    assert stream[-1] == {"type": "done"}
    assert written(stream) == "", "nothing of it was sent"
    assert (stopped["role"], stopped["text"]) == ("person", "Raconte"), "nor kept as said"
    assert written(again) == "Libre."


async def test_a_page_that_comes_back_follows_the_answer_from_its_start(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Un deux trois quatre",), word_delay_s=0.02) as admin:
        api = await admin.api()
        first = asyncio.create_task(say(api, "Compte"))
        while not (await api.get("/api/v1/chat")).json()["answering"]:
            await asyncio.sleep(0.01)
        followed = await api.get("/api/v1/chat/answer")
        await first
        after = await api.get("/api/v1/chat/answer")

    assert written(lines(followed.text)) == "Un deux trois quatre"
    assert after.status_code == 204, "nothing is being written any more"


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
        await say(api, "Corrige le devis")
        answer = (await api.get("/api/v1/chat")).json()["messages"][-1]
        served = [await api.get(f"/api/v1/journal/{f['position']}/attachments/{f['index']}") for f in answer["files"]]

    assert answer["text"] == "Voici le devis corrigé."
    assert [(f["name"], f["kind"], f["media_type"]) for f in answer["files"]] == [
        ("devis.pdf", "file", "application/pdf"),
        ("chanson.mp3", "audio", "audio/mpeg"),
    ], "by the names the tool gave them"
    assert [r.content for r in served] == [DEVIS.data, SONG.data]


async def test_a_message_says_something_in_a_file_the_server_can_read(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True) as admin:
        api = await admin.api()
        empty = await api.post("/api/v1/chat/messages", {"text": "  "})
        garbled = await api.post(
            "/api/v1/chat/messages",
            {"files": [{"kind": "file", "media_type": "text/plain", "data": "not base64!"}]},
        )
        backwards = await api.get("/api/v1/chat", before=0)
        too_far = await api.post("/api/v1/chat/seen", {"position": -1})
    assert empty.status_code == garbled.status_code == backwards.status_code == too_far.status_code == 422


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
        (sent, _), session = thread["messages"], thread["unread"]["session"]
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

    assert [(m["role"], m["text"]) for m in thread["messages"]][2:] == [("assistant", "Ton analyse est finie.")]
    assert thread["unread"]["unread"] == 2, "the answer and the message it brought by itself"


async def test_how_far_a_thread_was_read_never_moves_back_and_unread_counts_what_came_after(tmp_path: Path) -> None:
    async with Harness(tmp_path, chat=True, replies=("Un.", "Deux.")) as admin:
        api = await admin.api()
        await say(api, "Premier")
        first = (await api.get("/api/v1/chat")).json()
        await say(api, "Second")
        before = (await api.get("/api/v1/chat/unread")).json()
        last = (await api.get("/api/v1/chat")).json()["messages"][-1]["position"]
        read = (await api.post("/api/v1/chat/seen", {"position": last})).json()
        back = (await api.post("/api/v1/chat/seen", {"position": 1})).json()
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        hers = (await (await admin.api("mathilde")).get("/api/v1/chat/unread")).json()

    assert first["unread"] == {"session": "web:mathis", "seen": 0, "unread": 1}
    assert before == {"session": "web:mathis", "seen": 0, "unread": 2}
    assert read == back == {"session": "web:mathis", "seen": last, "unread": 0}, "an older position never moves it back"
    assert hers == {"session": "web:mathilde", "seen": 0, "unread": 0}, "each reads their own"


def test_a_file_is_measured_as_sent_not_as_its_base64() -> None:
    def sent(size: int) -> ChatFileIn:
        data = base64.b64encode(b"x" * size).decode()
        return ChatFileIn.model_validate({"kind": "file", "media_type": "text/plain", "data": data})

    assert len(sent(FILE_LIMIT).data) == FILE_LIMIT, "20 MB of file, 27 MB of base64"
    with pytest.raises(ValidationError):
        sent(FILE_LIMIT + 1)
