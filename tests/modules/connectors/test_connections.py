"""Connections from the admin: OAuth with PKCE, fresh tokens, consent for writes, clean unplugging."""

import asyncio
import contextlib
import json
import time
import urllib.parse
from dataclasses import replace

import pytest

from nestor.core import ContractError, PersonId, ProviderError
from nestor.core.i18n import Message
from nestor.modules.channels import Address, Exchange
from nestor.modules.cognition.model import ToolCall
from nestor.modules.cognition.tools import Toolbox, ToolContext
from nestor.modules.connectors import (
    AuthKind,
    ClientRequired,
    ConnectedInbound,
    ConnectionChanged,
    ConnectionCreated,
    ConnectionRemoved,
    Connections,
    ConnectorTools,
    Discovery,
    Service,
    Status,
)
from nestor.modules.household import Person
from nestor.modules.identity import Speaker
from nestor.modules.initiative import Incoming
from nestor.modules.journal import Journal, LogQuery
from nestor.testing.connectors import DISCOVERED_OAUTH, FakeProvider, MemoryVault, ScriptedConnector
from nestor.testing.journal import MemoryEventLog

MATHIS = PersonId("mathis")
REDIRECT = "https://nestor.example/connections/callback"
CONTEXT = ToolContext(address=Address("telegram", "42"), speaker=Speaker.account(MATHIS))


class Setup:
    def __init__(self, *, lifetime_s: float = 3600.0) -> None:
        self.journal = Journal(MemoryEventLog())
        self.vault = MemoryVault()
        self.provider = FakeProvider(lifetime_s=lifetime_s)
        self.mail = ScriptedConnector()
        self.imap = ScriptedConnector("imap", auth=AuthKind.SECRET, account="mathilde@free.fr")
        self.remote = ScriptedConnector("remote", auth=AuthKind.DISCOVERED, account="tickets.example")
        self.connections = Connections(self.journal, self.vault, self.provider, [self.mail, self.imap, self.remote])
        self.url = ""  # the authorisation URL of the last flow completed by connect()

    async def connect(self) -> str:
        await self.connections.set_client("mailbox", "client-123", "s3cret")
        self.url = await self.connections.begin("mailbox", MATHIS, REDIRECT)
        back = self.provider.consent(self.url)
        connection = await self.connections.complete(back["state"], back["code"])
        return connection.id


async def test_the_authorization_url_carries_pkce_state_and_scopes() -> None:
    setup = Setup()
    await setup.connections.set_client("mailbox", "client-123", "s3cret")
    url = await setup.connections.begin("mailbox", MATHIS, REDIRECT)
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    other = dict(
        urllib.parse.parse_qsl(urllib.parse.urlsplit(await setup.connections.begin("mailbox", MATHIS, REDIRECT)).query)
    )

    assert url.startswith("https://provider.example/authorize?")
    assert (query["client_id"], query["redirect_uri"], query["scope"]) == ("client-123", REDIRECT, "mail.read")
    assert query["code_challenge_method"] == "S256" and query["access_type"] == "offline"
    assert len(query["state"]) >= 32
    assert (query["state"], query["code_challenge"]) != (other["state"], other["code_challenge"]), "fresh per flow"
    # the challenge matches the verifier sent with the code: FakeProvider checks it, and the flows below complete


async def test_completing_the_flow_records_the_account_and_never_logs_secrets() -> None:
    setup = Setup()
    connection_id = await setup.connect()

    connection = setup.connections.connections[connection_id]
    assert (connection.account, connection.owner, connection.status) == ("mathis@example.com", MATHIS, Status.CONNECTED)
    logged = json.dumps([e.record for e in await setup.journal.log.read(LogQuery())])
    tokens = await setup.vault.get(connection_id, "tokens")
    assert tokens and tokens["access_token"] not in logged and tokens["refresh_token"] not in logged
    assert "s3cret" not in logged
    assert len(await setup.journal.history(ConnectionCreated)) == 1


async def test_a_forged_or_replayed_callback_is_refused() -> None:
    setup = Setup()
    await setup.connect()
    with pytest.raises(ContractError, match="unknown or expired"):
        await setup.connections.complete("forged-state", "code")
    replayed = setup.provider.consent(setup.url)  # a fresh, valid code for the flow already completed
    with pytest.raises(ContractError, match="unknown or expired"):
        await setup.connections.complete(replayed["state"], replayed["code"])


async def test_an_authorisation_left_pending_over_ten_minutes_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = Setup()
    await setup.connections.set_client("mailbox", "client-123", "s3cret")
    prompt = setup.provider.consent(await setup.connections.begin("mailbox", MATHIS, REDIRECT))
    slow = setup.provider.consent(await setup.connections.begin("mailbox", MATHIS, REDIRECT))
    started, elapsed = time.monotonic(), 0.0
    monkeypatch.setattr(time, "monotonic", lambda: started + elapsed)

    elapsed = 599.0
    assert (await setup.connections.complete(prompt["state"], prompt["code"])).account == "mathis@example.com"
    elapsed = 601.0
    with pytest.raises(ContractError, match="unknown or expired"):
        await setup.connections.complete(slow["state"], slow["code"])
    assert len(setup.connections.connections) == 1


async def test_a_code_issued_for_another_flow_is_refused_and_nothing_is_kept() -> None:
    setup = Setup()
    await setup.connections.set_client("mailbox", "client-123", "s3cret")
    ours = setup.provider.consent(await setup.connections.begin("mailbox", MATHIS, REDIRECT))
    injected = setup.provider.consent(await setup.connections.begin("mailbox", MATHIS, REDIRECT))
    with pytest.raises(ProviderError, match="invalid_grant"):
        await setup.connections.complete(ours["state"], injected["code"])  # its PKCE verifier is not ours
    assert setup.connections.connections == {}


async def test_oauth_needs_the_household_client_first() -> None:
    setup = Setup()
    assert not await setup.connections.has_client("mailbox")
    with pytest.raises(ContractError, match="register an OAuth client"):
        await setup.connections.begin("mailbox", MATHIS, REDIRECT)
    with pytest.raises(ContractError, match="does not connect through OAuth"):
        await setup.connections.set_client("imap", "x", "y")
    with pytest.raises(ContractError, match="no connector 'slack'"):
        await setup.connections.begin("slack", MATHIS, REDIRECT)


async def test_an_expired_token_is_refreshed_before_use() -> None:
    setup = Setup(lifetime_s=0)
    connection_id = await setup.connect()
    tools = {t.name: t for t in ConnectorTools(setup.connections).tools()}

    assert await tools["mailbox_search"].run({"query": "colis"}, CONTEXT) == "2 mails about colis"
    assert setup.provider.refreshes == 2  # once when identifying, once for the search
    assert (await setup.vault.get(connection_id, "tokens") or {})["refresh_token"], "refresh token kept"


async def test_a_refused_refresh_asks_the_person_to_reconnect_and_hides_the_tools() -> None:
    setup = Setup()
    connection_id = await setup.connect()
    setup.provider.lifetime_s = 0
    await setup.vault.put(
        connection_id,
        "tokens",
        {**(await setup.vault.get(connection_id, "tokens") or {}), "expires_at": "2000-01-01T00:00:00+00:00"},
    )
    setup.provider.refusing = True
    search = {t.name: t for t in ConnectorTools(setup.connections).tools()}["mailbox_search"]

    with pytest.raises(ProviderError):
        await search.run({"query": "x"}, CONTEXT)
    assert setup.connections.connections[connection_id].status is Status.NEEDS_REAUTH
    assert ConnectorTools(setup.connections).tools() == []
    assert (await setup.journal.history(ConnectionChanged))[-1].reason == Message.of("connection-refresh-refused")
    assert setup.connections.connections[connection_id].status_reason == Message.of("connection-refresh-refused")


async def test_a_provider_outage_during_refresh_does_not_disconnect() -> None:
    setup = Setup()
    connection_id = await setup.connect()
    await setup.vault.put(
        connection_id,
        "tokens",
        {**(await setup.vault.get(connection_id, "tokens") or {}), "expires_at": "2000-01-01T00:00:00+00:00"},
    )
    setup.provider.unreachable = True
    with pytest.raises(ProviderError):
        await setup.connections.access(setup.connections.connections[connection_id]).token()
    assert setup.connections.connections[connection_id].status is Status.CONNECTED


async def test_writing_tools_wait_for_the_persons_consent_and_serve_their_owner_only() -> None:
    setup = Setup()
    await setup.connect()
    toolbox = Toolbox(setup.journal, providers=[ConnectorTools(setup.connections)])
    [spec] = [s for s in toolbox.specs() if s.name == "mailbox_send"]
    assert "may wait for the person's confirmation" in spec.description

    chatting = replace(CONTEXT, exchange=Exchange(conversation_id="c", turn_id="t"))  # in a live conversation
    asked = (await toolbox.call(ToolCall("c1", "mailbox_send", {"to": "maman"}), chatting)).output
    assert "cannot be confirmed from here" in asked and setup.mail.sent == [], "nothing goes without their answer"
    other = ToolContext(address=Address("telegram", "7"), speaker=Speaker.account(PersonId("mathilde")))
    refused = (await toolbox.call(ToolCall("c2", "mailbox_send", {"to": "maman"}), other, confirmed=True)).output
    assert "only mathis may use it" in refused and setup.mail.sent == []
    approved = await toolbox.call(ToolCall("c3", "mailbox_send", {"to": "maman"}), chatting, confirmed=True)
    assert approved.output == "sent" and setup.mail.sent == [{"to": "maman"}], "once they approved, it runs"


async def test_tools_can_be_disabled_per_connection_and_survive_a_restart() -> None:
    setup = Setup()
    connection_id = await setup.connect()
    await setup.connections.configure(connection_id, disabled_tools=["mailbox_send"], confirm_writes=False)

    restarted = Connections(setup.journal, setup.vault, setup.provider, [setup.mail, setup.imap])
    await restarted.start()
    assert [t.name for t in ConnectorTools(restarted).tools()] == ["mailbox_search"]
    assert restarted.connections[connection_id].confirm_writes is False


async def test_unplugging_revokes_at_the_provider_and_forgets_everything() -> None:
    setup = Setup()
    connection_id = await setup.connect()
    refresh = (await setup.vault.get(connection_id, "tokens") or {})["refresh_token"]
    await setup.connections.disconnect(connection_id)

    assert setup.provider.revoked == [refresh]
    assert await setup.vault.get(connection_id, "tokens") is None
    assert connection_id not in setup.connections.connections
    assert len(await setup.journal.history(ConnectionRemoved)) == 1
    restarted = Connections(setup.journal, setup.vault, setup.provider, [setup.mail])
    await restarted.start()
    assert restarted.connections == {}
    with pytest.raises(ContractError, match="no connection"):
        await setup.connections.disconnect(connection_id)


async def test_a_secret_based_service_connects_with_its_fields() -> None:
    setup = Setup()
    with pytest.raises(ContractError, match="missing: password"):
        await setup.connections.connect("imap", PersonId("mathilde"), {})
    with pytest.raises(ContractError, match="connected through begin"):
        await setup.connections.connect("mailbox", MATHIS, {"password": "x"})
    connection = await setup.connections.connect("imap", PersonId("mathilde"), {"password": "app-password"})
    assert connection.account == "mathilde@free.fr"
    assert await setup.vault.get(connection.id, "secrets") == {"password": "app-password"}


async def test_optional_fields_take_their_default() -> None:
    from nestor.core.i18n import Message
    from nestor.modules.connectors import ConnectorInfo, SecretField

    setup = Setup()
    setup.imap.info = ConnectorInfo(
        kind="imap",
        title=Message.of("connector-imap-title"),
        description=Message.of("connector-imap-description"),
        auth=AuthKind.SECRET,
        fields=(
            SecretField(name="password", label=Message.of("connector-imap-field-password")),
            SecretField(name="folder", label=Message.of("connector-imap-field-folder"), secret=False, default="INBOX"),
        ),
    )
    connection = await setup.connections.connect("imap", MATHIS, {"password": "x", "folder": ""})
    assert await setup.vault.get(connection.id, "secrets") == {"password": "x", "folder": "INBOX"}


async def test_inbound_items_flow_from_connections_plugged_in_while_running() -> None:
    setup = Setup()
    inbound = ConnectedInbound(setup.connections)
    assert inbound.kinds == ("mail",)
    feed = inbound.items()
    first = asyncio.ensure_future(anext(feed))
    await asyncio.sleep(0.01)
    connection_id = await setup.connect()  # plugged in from the admin, Nestor running
    await asyncio.sleep(0.01)
    setup.mail.inbox.deliver(Incoming(source="mailbox", kind="mail", title="Votre colis"))
    assert (await asyncio.wait_for(first, 1)).title == "Votre colis"

    await setup.connections.disconnect(connection_id)
    await asyncio.sleep(0.01)
    setup.mail.inbox.deliver(Incoming(source="mailbox", kind="mail", title="Après le débranchement"))
    later = asyncio.ensure_future(anext(feed))
    done, _ = await asyncio.wait({later}, timeout=0.1)
    assert not done, "an unplugged account is no longer followed"
    later.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await later
    await feed.aclose()


async def test_a_message_names_only_the_accounts_its_writer_may_use_by_their_service_or_address() -> None:
    setup = Setup()
    await setup.connect()  # Mathis's mailbox
    theirs = await setup.connections.connect("imap", PersonId("mathilde"), {"password": "app-password"})
    shared = await setup.connections.connect("imap", None, {"password": "household"})
    source = ConnectorTools(setup.connections)
    mathis, mathilde = Person(id=MATHIS, name="Mathis"), Person(id=PersonId("mathilde"), name="Mathilde")

    his = {m.id.partition(":")[0]: m for m in source.mentionable(mathis)}  # the account, before its service
    hers = {m.id.partition(":")[0]: m for m in source.mentionable(mathilde)}

    assert theirs.id not in his and shared.id in his, "not her mailbox; the household's, yes"
    assert {m.handle for m in hers.values()} == {"imap-mathilde"}, "two accounts of one service: told apart"
    assert "mathilde@free.fr" in (*hers[shared.id].aliases, hers[shared.id].label)
    mailbox = next(m for account, m in his.items() if account != shared.id)
    assert "use its tools" in source.instruction(mailbox) and "their own" in source.instruction(mailbox)


async def test_two_accounts_of_one_service_are_named_by_the_least_that_tells_them_apart() -> None:
    setup = Setup()
    for address in ("mathis@free.fr", "mathis@gmail.com", "lea@free.fr"):
        setup.imap.account = address
        await setup.connections.connect("imap", MATHIS, {"password": "app-password"})
    named = {m.label: m.handle for m in ConnectorTools(setup.connections).mentionable(Person(id=MATHIS, name="Mathis"))}
    assert named == {
        "mathis@free.fr": "imap-mathis-free",
        "mathis@gmail.com": "imap-mathis-gmail",
        "lea@free.fr": "imap-lea",
    }


async def test_an_account_is_named_by_the_services_its_connector_declares_each_with_its_own_tools() -> None:
    setup = Setup()
    setup.mail.info = replace(
        setup.mail.info,
        services=(
            Service(name="inbox", brand="gmail", tools=frozenset({"mailbox_search"})),
            Service(name="outbox", tools=frozenset({"mailbox_send"})),
        ),
    )
    await setup.connect()
    source = ConnectorTools(setup.connections)

    named = {m.handle: m for m in source.mentionable(Person(id=MATHIS, name="Mathis"))}

    assert set(named) == {"inbox", "outbox"}
    assert named["inbox"].brand == "gmail" and named["outbox"].brand == setup.mail.info.brand
    assert "(mailbox_search)" in source.instruction(named["inbox"]), "the service's tools, not the account's"


def test_a_service_is_named_as_people_write_it_and_serves_tools() -> None:
    with pytest.raises(ContractError, match="lowercase words"):
        Service(name="Google Mail", tools=frozenset({"x"}))
    with pytest.raises(ContractError, match="serves no tool"):
        Service(name="mail", tools=frozenset())


# -- services authorised by discovery (remote MCP servers) ---------------------------------------------------------


async def consent_to(setup: Setup, begun: object) -> str:
    assert isinstance(begun, str), "the service asked for consent"
    back = setup.provider.consent(begun)
    return (await setup.connections.complete(back["state"], back["code"])).id


async def test_a_discovered_service_is_authorised_at_its_own_server_with_the_client_it_registered() -> None:
    setup = Setup(lifetime_s=0)
    begun = await setup.connections.discover("remote", MATHIS, REDIRECT, {"server": "https://server.example/mcp"})
    sent = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(str(begun)).query))
    assert str(begun).startswith("https://auth.server.example/authorize?")
    assert (sent["client_id"], sent["resource"], sent["scope"]) == (
        "registered-for-nestor",
        "https://server.example/mcp",
        "tickets",
    )
    assert setup.remote.discovered == [
        ({"server": "https://server.example/mcp", "client_id": "", "client_secret": ""}, REDIRECT)
    ]
    connection_id = await consent_to(setup, begun)

    restarted = Connections(setup.journal, setup.vault, setup.provider, [setup.remote])
    await restarted.start()
    connection = restarted.connections[connection_id]
    assert (connection.account, connection.auth) == ("tickets.example", AuthKind.OAUTH2)
    await restarted.access(connection).token()  # expired at once: refreshed where it was issued
    assert setup.provider.used[-1] == ("https://auth.server.example/token", "registered-for-nestor")
    assert (await restarted.access(connection).secrets())["server"] == "https://server.example/mcp"


@pytest.mark.parametrize(
    ("names_itself", "iss", "accepted"),
    [
        (True, "https://auth.server.example/", True),
        (True, None, False),  # it said it names itself: an answer without its name is not its own
        (True, "https://evil.example", False),
        (False, None, True),
        (False, "https://evil.example", False),  # named by another server: never its code
    ],
)
async def test_only_the_server_the_person_was_sent_to_may_send_them_back(
    names_itself: bool, iss: str | None, accepted: bool
) -> None:
    """RFC 9207: the code of another authorization server is never exchanged here."""
    setup = Setup()
    spec = replace(DISCOVERED_OAUTH, issuer="https://auth.server.example", names_itself=names_itself)
    setup.remote.found = Discovery(oauth=spec, client={"client_id": "registered-for-nestor"})
    begun = await setup.connections.discover("remote", MATHIS, REDIRECT, {"server": "https://server.example/mcp"})
    back = setup.provider.consent(str(begun))
    if accepted:
        await setup.connections.complete(back["state"], back["code"], iss)
        assert setup.provider.used, "the code was exchanged"
    else:
        with pytest.raises(ContractError, match="start again"):
            await setup.connections.complete(back["state"], back["code"], iss)
        assert setup.provider.used == [] and setup.connections.connections == {}


async def test_a_discovered_service_that_needs_no_consent_is_connected_at_once() -> None:
    setup = Setup()
    setup.remote.found = Discovery()
    connection = await setup.connections.discover("remote", None, REDIRECT, {"server": "http://localhost:8000/mcp"})
    assert not isinstance(connection, str)
    assert (connection.account, connection.owner, connection.auth) == ("tickets.example", None, AuthKind.SECRET)
    assert setup.provider.used == []
    with pytest.raises(ContractError, match="missing: server"):
        await setup.connections.discover("remote", None, REDIRECT, {})
    with pytest.raises(ContractError, match="not authorised by discovery"):
        await setup.connections.discover("mailbox", None, REDIRECT, {})


async def test_without_a_client_registered_on_the_spot_the_one_typed_is_used() -> None:
    setup = Setup()
    setup.remote.found = Discovery(oauth=DISCOVERED_OAUTH)
    with pytest.raises(ClientRequired):
        await setup.connections.discover("remote", MATHIS, REDIRECT, {"server": "https://server.example/mcp"})
    typed = {"server": "https://server.example/mcp", "client_id": "my-app", "client_secret": "s3cret"}
    await consent_to(setup, await setup.connections.discover("remote", MATHIS, REDIRECT, typed))
    assert setup.provider.used == [("https://auth.server.example/token", "my-app")]


async def test_a_token_refused_before_it_expires_is_renewed_and_without_a_way_to_renew_reconnection_is_asked() -> None:
    setup = Setup()
    connection_id = await setup.connect()
    access = setup.connections.access(setup.connections.connections[connection_id])
    first = await access.token()
    assert await access.token() == first, "a valid token is reused"
    renewed = await access.token(refused=first)
    assert renewed != first and setup.provider.refreshes == 1
    assert await access.token(refused=first) == renewed, "renewed already: not refreshed again"
    assert setup.provider.refreshes == 1

    await setup.vault.put(connection_id, "tokens", {"access_token": "at", "refresh_token": "", "expires_at": ""})
    with pytest.raises(ProviderError):
        await access.token(refused="at")
    assert setup.connections.connections[connection_id].status is Status.NEEDS_REAUTH


@pytest.mark.parametrize("refused", [False, True])
async def test_calls_needing_a_fresh_token_at_once_refresh_it_once(refused: bool) -> None:
    setup = Setup()
    setup.provider = FakeProvider(rotating=True)  # a refresh token serves once
    setup.connections = Connections(setup.journal, setup.vault, setup.provider, [setup.mail])
    connection_id = await setup.connect()
    access = setup.connections.access(setup.connections.connections[connection_id])
    old = await access.token()
    if not refused:  # expired, for every call at once
        stored = await setup.vault.get(connection_id, "tokens") or {}
        await setup.vault.put(connection_id, "tokens", {**stored, "expires_at": "2000-01-01T00:00:00+00:00"})
    tokens = await asyncio.gather(*(access.token(refused=old if refused else None) for _ in range(3)))
    assert len(set(tokens)) == 1 and old not in tokens
    assert setup.provider.refreshes == 1
    assert setup.connections.connections[connection_id].status is Status.CONNECTED


async def test_unplugging_tells_the_connector_to_let_go() -> None:
    setup = Setup()
    setup.remote.found = Discovery()
    connection = await setup.connections.discover("remote", None, REDIRECT, {"server": "http://localhost:8000/mcp"})
    assert not isinstance(connection, str)
    await setup.connections.disconnect(connection.id)
    assert setup.remote.released == [connection.id]


async def test_two_accounts_of_one_service_offer_their_tools_under_names_of_their_own() -> None:
    setup = Setup()
    mine = await setup.connections.connect("imap", MATHIS, {"password": "a"})
    hers = await setup.connections.connect("imap", PersonId("mathilde"), {"password": "b"})
    source = ConnectorTools(setup.connections)
    toolbox = Toolbox(setup.journal, providers=[source])  # one name, one tool: the toolbox refuses two alike

    names = [s.name for s in toolbox.specs()]
    assert len(names) == len(set(names)) and "imap_search" in names and "imap_search_2" in names
    second = next(t for t in source.tools() if t.name == "imap_search_2")
    assert second.owner == "mathilde" and second.spec.description.startswith(f"[{hers.account}]")
    hers_named = next(m for m in source.mentionable(Person(id=PersonId("mathilde"), name="Mathilde")))
    assert "imap_search_2" in source.instruction(hers_named) and mine.id != hers.id
