"""The journal through the API: items already said in French, pages, facets, privacy between members,
and the live stream (Server-Sent Events) with its scopes, heartbeats and resumption."""

import asyncio
from pathlib import Path

import pytest

from nestor.admin.presentation import EventDescriber
from nestor.core import PersonId, new_id
from nestor.core.i18n import Message
from nestor.modules.accounts import Role
from nestor.modules.channels import Address, Exchange, Medium
from nestor.modules.conversation import About, AssistantTurn, Source, UserTurn
from nestor.modules.identity import Speaker
from nestor.modules.initiative import DeliveryConsidered
from nestor.modules.memory import MemoryRecorded, MemoryRetired, Retirement
from nestor.modules.satellites import PROTOCOL
from nestor.testing.satellites import SOFTWARE, pair_by_code

from ....harness import EventStream, Harness

MATHIS_CHAT, MATHILDE_CHAT = Address("telegram", "7"), Address("telegram", "42")


def turn(address: Address, text: str, person: str | None) -> UserTurn:
    return UserTurn(
        medium=Medium.WRITTEN,
        exchange=Exchange(conversation_id="c1", turn_id=new_id()),
        source="agent",
        session=address.session,
        address=address,
        text=text,
        speaker=Speaker.account(PersonId(person)) if person else Speaker.unknown(),
    )


def answer(address: Address, text: str) -> AssistantTurn:
    return AssistantTurn(source="agent", session=address.session, address=address, text=text)


async def conversations(admin: Harness) -> None:
    for event in (
        turn(MATHIS_CHAT, "Quelle heure est-il ?", "mathis"),
        answer(MATHIS_CHAT, "Il est midi."),
        turn(MATHILDE_CHAT, "Rappelle-moi le dentiste", "mathilde"),
        answer(MATHILDE_CHAT, "C'est noté."),
        MemoryRecorded(source="memory", memory_id="m1", text="Mathilde a peur des araignées", place="people/mathilde"),
    ):
        await admin.nestor.journal.publish(event)


async def test_items_are_said_in_french_with_the_reason_of_a_decision(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.nestor.journal.publish(
            DeliveryConsidered(
                source="courier",
                about=About(Source.ALERT, "a1"),
                reason=Message.of("delivery-in-room", person="Mathis", room="salon"),
                spoken=Address("voice", "salon"),
                person=PersonId("mathis"),
            )
        )
        (item,) = (await (await admin.api()).get("/api/v1/journal", kinds="delivery")).json()["items"]
        assert item["text"] == "Message pour Mathis : alerte a1"
        assert item["message"]["id"] == "journal-delivery-considered" and item["message"]["args"]["id"] == "a1"
        assert item["reason"] == {
            "message": {"id": "delivery-in-room", "args": {"person": "Mathis", "room": "salon"}},
            "text": "Mathis est dans la pièce « salon »",
        }
        assert item["tone"] == "decision" and item["links"]["delivery"] == "alert:a1" and item["links"]["alert"] == "a1"
        assert item["detail_text"] == "Prévu : à voix haute sur voice:salon" and item["detail"] == ""
        assert item["kind"] == "delivery"
        assert item["people"] == [{"id": "mathis", "name": "Mathis"}] and item["channels"] == ["voice"]


async def test_a_memory_s_place_and_tie_are_said_as_a_person_reads_them(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        for event in (
            MemoryRecorded(
                source="memory", memory_id="m1", text="Mathilde a peur des araignées", place="people/mathilde"
            ),
            MemoryRecorded(source="memory", memory_id="m2", text="Le couvreur vient jeudi", place="projects/toit-nord"),
            MemoryRecorded(source="memory", memory_id="m3", text="La chaudière est au garage", place="home"),
            MemoryRetired(
                source="memory",
                memory_id="m4",
                text="Mathilde veut un vélo",
                place="people/mathilde",
                reason=Retirement.ENDED,
                tied_to="task:t1",
            ),
        ):
            await admin.nestor.journal.publish(event)
        items = (await (await admin.api()).get("/api/v1/journal", kinds="memory")).json()["items"]
        assert {i["text"] for i in items} == {
            "Souvenir enregistré dans Mathilde",
            "Souvenir enregistré dans toit nord",
            "Souvenir enregistré dans la maison",
            "Souvenir retiré : sa tâche est terminée",
        }


async def test_sign_ins_are_in_the_journal_without_secrets(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        api = await admin.api()
        stranger = await admin.api(None)
        await stranger.sign_in("mathis", "not the password")
        await stranger.sign_in("hunter2-in-the-login-field", "x")  # a password typed in the wrong field
        page = await api.get("/api/v1/journal", kinds="account")
        summaries = [i["text"] for i in page.json()["items"]]
        assert summaries[1:4] == [
            "Connexion refusée au compte mathis : mot de passe incorrect",
            "Connexion de mathis",
            "Compte mathis créé (propriétaire)",
        ]
        assert "not the password" not in page.text and "hunter2" not in page.text


async def test_pages_go_back_in_time_without_gaps_or_repeats(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        for n in range(7):
            await admin.nestor.journal.publish(turn(MATHIS_CHAT, f"message {n}", "mathis"))
            await admin.nestor.journal.publish(
                MemoryRecorded(source="memory", memory_id=f"m{n}", text=f"souvenir {n}", place="household")
            )
        api = await admin.api()
        seen, before = [], None
        while True:
            page = (
                await api.get(
                    "/api/v1/journal", kinds="conversation", limit=3, **({"before": before} if before else {})
                )
            ).json()
            seen += [i["detail"] for i in page["items"]]
            before = page["next_before"]
            assert before is None or before == page["items"][-1]["position"], "the cursor is the last item shown"
            if before is None:
                break
        assert seen == [f"message {n}" for n in reversed(range(7))]
        assert (await api.get("/api/v1/journal", before=1)).json() == {"items": [], "next_before": None}


async def test_a_member_reads_their_own_conversations_not_another_members(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        await conversations(admin)
        items = (await (await admin.api("mathilde")).get("/api/v1/journal")).json()["items"]
        details = {i["detail"] for i in items}
        assert {"Rappelle-moi le dentiste", "C'est noté.", "Mathilde a peur des araignées"} <= details
        assert "Quelle heure est-il ?" not in details and "Il est midi." not in details
        assert "Connexion de mathis" not in {i["text"] for i in items}
        everything = (await (await admin.api()).get("/api/v1/journal")).json()["items"]
        assert "Il est midi." in {i["detail"] for i in everything}


async def test_the_live_stream_sends_new_entries_with_their_position(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        api = await admin.api()
        async with EventStream(api) as stream:
            assert await stream.frame() == "retry: 3000"
            started, hello = await stream.next("hello")
            assert hello == {"type": "hello", "stream": None, "resumed": False, "position": int(started or -1)}
            await admin.nestor.journal.publish(turn(MATHIS_CHAT, "Bonjour", "mathis"))
            position, item = await stream.event()
            assert stream.status == 200 and item["text"] == "Mathis a dit" and item["detail"] == "Bonjour"
            assert int(position) == item["position"] > hello["position"]


async def test_the_live_stream_respects_the_readers_scopes(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        await admin.account("mathilde", Role.MEMBER, "mathilde")
        async with EventStream(await admin.api("mathilde")) as stream:
            await stream.frame()
            await conversations(admin)
            received = [(await stream.event())[1]["detail"] for _ in range(3)]
            assert received == ["Rappelle-moi le dentiste", "C'est noté.", "Mathilde a peur des araignées"]


async def test_the_live_stream_resumes_after_the_last_event_it_sent(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        api = await admin.api()
        async with EventStream(api) as stream:
            await stream.frame()
            await admin.nestor.journal.publish(turn(MATHIS_CHAT, "un", "mathis"))
            last, _ = await stream.event()
        await admin.nestor.journal.publish(turn(MATHIS_CHAT, "deux", "mathis"))  # while disconnected
        await admin.nestor.journal.publish(turn(MATHIS_CHAT, "trois", "mathis"))
        async with EventStream(api, Last_Event_ID=last) as stream:
            _, hello = await stream.next("hello")
            assert hello["resumed"], "nothing logged since was missed"
            assert [(await stream.event())[1]["detail"] for _ in range(2)] == ["deux", "trois"]
        async with EventStream(api, f"/api/v1/live?after={last}") as stream:
            await stream.frame()
            assert (await stream.event())[1]["detail"] == "deux"


async def test_the_live_stream_beats_while_idle_and_ends_with_its_session(tmp_path: Path) -> None:
    async with Harness(tmp_path, heartbeat_s=0.02) as admin:
        api = await admin.api()
        async with EventStream(api) as stream:
            await stream.next("hello")
            assert (await stream.activity())["state"] == "idle", "what the agent does comes first"
            assert await stream.frame() == ": heartbeat"
            assert admin.owner
            admin.app.state.admin.sessions.revoke(admin.owner.id)
            await asyncio.wait_for(stream.ended.wait(), 1)


async def test_the_live_stream_ends_when_the_server_stops(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin, EventStream(await admin.api()) as stream:
        await stream.frame()
        admin.app.state.admin.closing.set()
        await asyncio.wait_for(stream.ended.wait(), 1)


async def test_the_live_stream_refuses_who_may_not_read(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        async with EventStream(await admin.api(None)) as stream:
            await asyncio.wait_for(stream.ended.wait(), 1)
        assert stream.status == 401


async def test_items_carry_the_ids_that_link_them_into_threads(tmp_path: Path) -> None:
    from nestor.modules.cognition.tools import ToolCalled, ToolCompleted
    from nestor.modules.satellites import Device, Manifest

    async with Harness(tmp_path) as admin:
        journal = admin.nestor.journal
        said = turn(MATHIS_CHAT, "Allume la lumière", "mathis")
        await journal.publish(said)
        await journal.publish(
            ToolCalled(
                source="toolbox", session=said.session, address=MATHIS_CHAT, call_id="c1", name="light", arguments={}
            )
        )
        await journal.publish(
            ToolCompleted(source="toolbox", call_id="c1", name="light", output="ok", ok=True, duration_s=0.1)
        )
        await admin.nestor.pairing.request(Manifest(Device("mic-bureau", "esp32", "bureau"), software=SOFTWARE))
        items = {i["type"]: i for i in (await (await admin.api()).get("/api/v1/journal")).json()["items"]}
        user, called = items["conversation.turn.user"], items["agent.tool.called"]
        completed, pairing = items["agent.tool.completed"], items["satellite.pairing.requested"]
        assert user["links"]["session"] == "telegram:7" and user["kind"] == "conversation" and user["id"] == said.id
        assert (
            called["links"]["call"] == completed["links"]["call"] == "c1" and called["links"]["session"] == "telegram:7"
        )
        assert completed["links"]["session"] is None and completed["kind"] == "tool"
        assert called["tool"] == completed["tool"] == "light" and completed["outcome"] == {
            "ok": True,
            "duration_s": 0.1,
        }
        assert completed["cause"] == called["position"]
        assert (
            pairing["links"]["satellite"] == "mic-bureau"
            and pairing["kind"] == "satellite"
            and pairing["room"] == "bureau"
        )
        assert user["links"]["task"] is None and user["links"]["satellite"] is None


async def test_the_important_events_are_told_in_the_readers_language(tmp_path: Path) -> None:
    from nestor.core import Capability
    from nestor.modules.cognition import TurnStatus
    from nestor.modules.cognition.delegation import TaskCreated, TurnEnded, TurnStarted
    from nestor.modules.cognition.tools import ToolCalled, ToolCompleted
    from nestor.modules.connectors import ConnectionChanged, Status
    from nestor.modules.conversation import AnswerCut, AnswerFailed
    from nestor.modules.home import PresenceChanged
    from nestor.modules.initiative import (
        AlertCreated,
        AlertEnd,
        AlertEnded,
        AlertRang,
        AlertSorted,
        Delivered,
        DeliveryFailed,
        RingCause,
        Undelivered,
    )
    from nestor.modules.memory import MemoryCorrected
    from nestor.modules.satellites import (
        AudioEnd,
        DeclaredCapability,
        Device,
        LinkEnd,
        Manifest,
        PersonDetected,
        SatelliteAnswersSet,
        SatelliteAudioConnected,
        SatelliteAudioDisconnected,
        SatelliteConnected,
        SatelliteDisconnected,
        SatelliteSlept,
        SatelliteWoke,
        Sleep,
        Wake,
    )

    mathis = PersonId("mathis")
    async with Harness(tmp_path) as admin:
        pairing = admin.nestor.pairing
        reachy = Manifest(
            Device("reachy-salon", "reachy-mini", "salon"),
            tuple(DeclaredCapability(Capability(c)) for c in ("audio.capture", "audio.playback")),
            software=SOFTWARE,
        )
        await pair_by_code(pairing, reachy, by=mathis, withheld=[Capability("video.capture")])
        await pairing.revoke("reachy-salon", by=mathis)
        for event in (
            AssistantTurn(source="agent", address=MATHIS_CHAT, text="Je surveille.", interrupted=True),
            AnswerFailed(
                source="agent",
                address=MATHIS_CHAT,
                reason="HTTP 529: Overloaded",
                exchange=Exchange(conversation_id="c1", turn_id="t0"),
            ),
            AnswerCut(source="agent", answer="t1", heard="Je surv"),
            ToolCalled(source="toolbox", address=MATHIS_CHAT, call_id="c1", name="create_alert", arguments={}),
            ToolCompleted(source="toolbox", call_id="c1", name="create_alert", output="ok", ok=True, duration_s=0.2),
            ToolCompleted(source="toolbox", call_id="c2", name="mailbox_send", output="no", ok=False, duration_s=1),
            AlertSorted(
                source="keeper",
                item_id="i",
                item_title="Colis livré",
                item_source="c1",
                asked=("w1", "w2"),
                matched=("w1",),
            ),
            AlertSorted(source="keeper", item_id="j", item_title="Newsletter", item_source="c1", asked=("w1",)),
            AlertSorted(
                source="keeper",
                item_id="k",
                item_title="Facture",
                item_source="c1",
                asked=("w1",),
                unsorted=True,
            ),
            AlertRang(
                source="keeper",
                alert_id="w1",
                ring_id="r1",
                cause=RingCause.MATCH,
                item_id="i",
                item_title="Colis livré",
                item_source="c1",
            ),
            AlertRang(
                source="keeper",
                alert_id="w4",
                ring_id="r2",
                cause=RingCause.EVENT,
                item_id="h",
                item_title="Cycle terminé",
                item_kind="dishwasher",
                item_source="webhook",
            ),
            AlertEnded(source="alert-book", alert_id="w1", reason=AlertEnd.RANG),
            Delivered(source="courier", address=MATHIS_CHAT, about=About(Source.ALERT, "w1"), person=mathis),
            DeliveryFailed(
                source="courier", about=About(Source.ALERT, "w2"), reason=Undelivered.NOWHERE, tried=(), person=mathis
            ),
            MemoryCorrected(source="memory", memory_id="m1", text="Le chat s'appelle Biscotte"),
            PresenceChanged(source="presence", person=mathis, home=True, room="salon"),
            PresenceChanged(source="presence", person=mathis, home=False),
            PresenceChanged(source="presence", person=mathis, home=True),
            PresenceChanged(source="presence", person=PersonId("ghost"), home=None),
            TaskCreated(
                source="tasks",
                task_id="t1",
                title="Analyse du dépôt",
                executor="hermes",
                origin=MATHIS_CHAT,
                turn_id="u1",
                instruction="Analyse le dépôt",
            ),
            TurnStarted(source="tasks", task_id="t1", turn_id="u2", instruction="Analyse"),
            TurnEnded(
                source="tasks", task_id="t1", turn_id="u2", status=TurnStatus.FAILED, error="quota", duration_s=12
            ),
            AlertCreated(
                source="alert-book",
                alert_id="w3",
                title="Colis",
                instruction="Préviens Mathis",
                condition="le colis",
                kinds=("mail",),
            ),
            AlertCreated(source="alert-book", alert_id="s1", title="Plantes", instruction="Arrose", times=("08:00",)),
            ConnectionChanged(
                source="connections",
                connection_id="c1",
                status=Status.NEEDS_REAUTH,
                reason=Message.of("connection-refresh-refused"),
            ),
            SatelliteConnected(
                source="voice",
                device_id="reachy-salon",
                room="salon",
                model="reachy-mini",
                capabilities=(),
                software=SOFTWARE,
                protocol=PROTOCOL,
            ),
            SatelliteDisconnected(source="voice", device_id="reachy-salon", room="salon", reason=LinkEnd.LEFT),
            SatelliteAudioConnected(source="voice", device_id="reachy-salon", room="salon"),
            SatelliteWoke(
                source="voice", device_id="reachy-salon", room="salon", by=Wake.WORD, word="hey jarvis", score=0.82
            ),
            SatelliteSlept(source="voice", device_id="reachy-salon", room="salon", reason=Sleep.NO_SPEECH, turn=False),
            SatelliteWoke(source="voice", device_id="reachy-salon", room="salon", by=Wake.LISTEN),
            SatelliteSlept(source="voice", device_id="reachy-salon", room="salon", reason=Sleep.CANCELLED, turn=True),
            SatelliteAudioDisconnected(source="voice", device_id="reachy-salon", room="salon", reason=AudioEnd.CLOSED),
            SatelliteAnswersSet(source="admin", device_id="reachy-salon", awaits=False),
            PersonDetected(source="voice", device_id="reachy-salon", room="salon", count=2, confidence=0.87),
            PersonDetected(source="voice", device_id="reachy-salon", room="salon", count=1, confidence=0.5),
            turn(MATHIS_CHAT, "bla " * 400, "mathis"),
        ):
            await admin.nestor.journal.publish(event)
        found = (await (await admin.api()).get("/api/v1/journal", limit=200)).json()["items"]
        told = [m for i in found for m in (i["message"], i["detail_message"]) if m is not None]
        for message_id, args in (
            ("journal-assistant-interrupted", {}),
            ("journal-answer-failed", {}),
            ("journal-answer-cut", {}),
            ("journal-detail-heard", {"heard": "Je surv"}),
            ("journal-tool-called", {"tool": "create_alert"}),
            ("journal-tool-completed", {"tool": "create_alert", "seconds": 0.2}),
            ("journal-tool-failed", {"tool": "mailbox_send"}),
            ("journal-alert-sorted", {"item": "Colis livré", "matched": 1, "asked": 2, "unsorted": "no"}),
            ("journal-alert-sorted", {"item": "Newsletter", "matched": 0, "asked": 1, "unsorted": "no"}),
            ("journal-alert-sorted", {"item": "Facture", "unsorted": "yes"}),
            ("journal-alert-rang", {"alert": "w1", "item": "Colis livré", "cause": "match"}),
            ("journal-alert-rang", {"alert": "w4", "kind": "dishwasher", "cause": "event"}),
            ("journal-alert-ended", {"alert": "w1", "reason": "rang"}),
            ("journal-delivered", {"subject": "alert", "id": "w1"}),
            ("journal-delivery-failed", {"subject": "alert", "id": "w2"}),
            ("journal-detail-tried", {"count": 0}),
            ("journal-memory-corrected", {}),
            ("journal-presence-changed", {"person": "Mathis", "where": "room", "room": "salon"}),
            ("journal-presence-changed", {"person": "Mathis", "where": "away"}),
            ("journal-presence-changed", {"person": "Mathis", "where": "home"}),
            ("journal-presence-changed", {"person": "ghost", "where": "unknown"}),
            ("journal-task-created", {"task": "t1", "executor": "hermes", "title": "Analyse du dépôt"}),
            ("journal-task-turn-started", {"task": "t1"}),
            ("journal-task-turn-ended", {"task": "t1", "status": "failed", "seconds": 12.0}),
            ("journal-alert-created", {"trigger": "events", "kinds": "mail", "title": "Colis"}),
            ("journal-alert-created", {"trigger": "times", "title": "Plantes"}),
            ("journal-connection-changed", {"connection": "c1", "status": "needs_reauth"}),
            (
                "journal-satellite-pairing-requested",
                {"device": "reachy-salon", "model": "reachy-mini", "room": "salon"},
            ),
            ("journal-detail-declares", {"count": 2}),
            ("journal-satellite-paired", {"device": "reachy-salon", "proof": "device_code"}),
            ("journal-detail-withheld", {"count": 1, "capabilities": "caméra"}),
            ("journal-satellite-revoked", {"device": "reachy-salon"}),
            ("journal-satellite-connected", {"device": "reachy-salon"}),
            ("journal-satellite-disconnected", {"device": "reachy-salon", "reason": "left"}),
            ("journal-satellite-audio-connected", {"device": "reachy-salon"}),
            ("journal-satellite-woke", {"device": "reachy-salon", "by": "word"}),
            ("journal-satellite-slept", {"device": "reachy-salon", "reason": "no_speech", "turn": "no"}),
            ("journal-satellite-woke", {"device": "reachy-salon", "by": "listen"}),
            ("journal-satellite-audio-disconnected", {"device": "reachy-salon"}),
            ("journal-satellite-answers", {"device": "reachy-salon", "awaits": "no"}),
            ("journal-person-detected", {"count": 2, "device": "reachy-salon"}),
            ("journal-detail-confidence", {"confidence": 0.87}),
        ):
            assert any(m["id"] == message_id and args.items() <= m["args"].items() for m in told), (message_id, args)
        said = "\n".join(f"{i['text']}\n{i['detail_text']}" for i in found)
        for sentence in (  # what Fluent formats: plurals, decimals, percentages, a long text cut short
            "« Newsletter » vérifié pour 1 alerte : aucune ne correspond",
            "Tâche t1 ouverte avec hermes : Analyse du dépôt\nAnalyse le dépôt",  # its first instruction with it
            "Tâche t1 : nouvelle consigne\nAnalyse",  # what it was asked, beside the line
            "Alerte sur mail : Colis\nle colis\nPréviens Mathis",
            "Alerte régulière programmée : Plantes\nArrose",
            "L'alerte w4 a sonné : l'événement dishwasher est arrivé (« Cycle terminé »)",
            "Alerte w1 terminée : elle a sonné",
            "Outil create_alert terminé en 0,2 s",
            "2 personnes vues par reachy-salon",
            "1 personne vue par reachy-salon",
            "Confiance : 87\N{NO-BREAK SPACE}%",
            "Satellite reachy-salon déconnecté (salon) : il a fermé sa liaison",
            "reachy-salon a entendu son mot de réveil (salon)\n« hey jarvis », confiance 82\N{NO-BREAK SPACE}%",
            "reachy-salon n'écoute plus (salon) : rien n'a été dit à l'assistant",
            "reachy-salon n'écoute plus (salon) : coupé sur l'appareil",
            "bla bla…",
        ):
            assert sentence in said, sentence
        interrupted = next(i for i in found if i["detail"] == "Je surveille.")
        assert interrupted["message"]["id"] == "journal-assistant-interrupted"
        assert {i["room"] for i in found if i["kind"] == "observation"} == {"salon"}


async def test_going_back_to_the_households_language_is_told_and_never_breaks_the_journal(tmp_path: Path) -> None:
    async with Harness(tmp_path) as admin:
        api = await admin.api()
        await api.put("/api/v1/me/locale", {"locale": "en"})
        await api.put("/api/v1/me/locale", {"locale": None})
        page = await api.get("/api/v1/journal", kinds="account")
        assert page.status_code == 200, page.text
        reset, chosen = page.json()["items"][:2]
        assert reset["text"] == "Compte mathis : langue du foyer"
        assert reset["message"] == {
            "id": "journal-account-locale-changed",
            "args": {"login": "mathis", "role": "owner", "locale": "", "chosen": "no"},
        }
        assert chosen["text"] == "Compte mathis : langue en"
        facets = await api.get("/api/v1/journal/facets")
        assert facets.status_code == 200 and facets.json()["total"] >= 4


async def test_an_entry_that_cannot_be_described_shows_its_type_and_the_rest_still_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: EventDescriber, event: UserTurn) -> None:
        raise RuntimeError("a bug in one describer")

    monkeypatch.setattr(EventDescriber, "_user_turn", broken)
    async with Harness(tmp_path) as admin:
        await conversations(admin)
        api = await admin.api()
        page = await api.get("/api/v1/journal", kinds="conversation")
        assert page.status_code == 200, page.text
        items = page.json()["items"]
        said = [i for i in items if i["type"] == UserTurn.event_type]
        assert {i["text"] for i in said} == {"conversation.turn.user"}
        assert all(i["kind"] == "conversation" and i["tone"] == "warning" for i in said)
        assert "Il est midi." in {i["detail"] for i in items}, "the entries around it read as usual"
        assert (await api.get("/api/v1/journal/facets")).status_code == 200
