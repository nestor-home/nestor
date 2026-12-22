from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from nestor.core import Capability, ContractError, Event, PersonId, utc_now
from nestor.modules.behavior import EXPRESSION
from nestor.modules.journal import Journal, LogQuery
from nestor.modules.satellites import (
    IDENTIFY,
    PROTOCOL,
    TOOLS,
    UPDATE,
    VIDEO_CAPTURE,
    AttemptLimiter,
    Device,
    DeviceUnavailable,
    EnrollmentRefused,
    LinkEnd,
    Manifest,
    MediaAccess,
    NotPending,
    Pairing,
    PairingMethod,
    PairingRefused,
    PairingStatus,
    Proof,
    SatelliteAdditionCompleted,
    SatelliteAdditionExpired,
    SatelliteConnected,
    SatelliteEnrollmentRefused,
    SatelliteIdentifyRequested,
    SatellitePaired,
    SatelliteUpdateReported,
    SatelliteUpdateRequested,
    SatelliteWakeWord,
    Software,
    TooManyAttempts,
    TooManyPending,
    UpdateState,
    UpdateStatus,
    WakeEngine,
    WakeWordReport,
    group,
)
from nestor.modules.satellites.types import DeclaredCapability
from nestor.testing.journal import MemoryEventLog
from nestor.testing.satellites import SOFTWARE, RecordingDevice, link_up, pair_by_code

REACHY = Manifest(
    Device("reachy-salon", "reachy-mini", "salon"),
    (
        DeclaredCapability(Capability("audio.capture")),
        DeclaredCapability(EXPRESSION),
        DeclaredCapability(IDENTIFY),
    ),
    (PairingMethod.SPEECH, PairingMethod.PROVISIONING),
    software=SOFTWARE,
)
SENSOR = Manifest(
    Device("capteur-entree", "esp32", "entree"), pairing_methods=(PairingMethod.PROVISIONING,), software=SOFTWARE
)
PROVISIONED = PairingMethod.PROVISIONING
MATHIS = PersonId("mathis")


class Clock:
    def __init__(self) -> None:
        self.now = utc_now()

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def journal() -> Journal:
    return Journal(MemoryEventLog())


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def pairing(journal: Journal, clock: Clock) -> Pairing:
    pairing = Pairing(journal, clock=clock)
    await pairing.start()
    return pairing


def code_of(ticket: object) -> str:
    code = getattr(ticket, "device_code", None)
    assert isinstance(code, str)
    return code


async def _paired(pairing: Pairing, manifest: Manifest = REACHY) -> str:
    ticket = await pairing.request(manifest)
    await pairing.approve(code_of(ticket), by=MATHIS)
    token = pairing.poll(ticket.id).token
    assert token is not None
    return token


async def test_a_device_approved_by_its_code_gets_a_token_once_and_connects_with_it(pairing: Pairing) -> None:
    ticket = await pairing.request(REACHY)
    assert len(code_of(ticket)) == 6 and code_of(ticket).isdigit()
    assert pairing.poll(ticket.id).status is PairingStatus.PENDING
    assert [p.device for p in pairing.pending()] == [REACHY.device]

    satellite = await pairing.approve(code_of(ticket), by=MATHIS)
    first, second = pairing.poll(ticket.id), pairing.poll(ticket.id)

    assert first.status is PairingStatus.APPROVED and first.token
    assert (second.status, second.token) == (PairingStatus.CLAIMED, None), "the token is handed out only once"
    assert pairing.authenticate("reachy-salon", first.token) == satellite
    assert (satellite.room, satellite.capabilities) == ("salon", REACHY.names)
    assert not pairing.pending()


async def test_a_wrong_code_approves_nothing(pairing: Pairing) -> None:
    ticket = await pairing.request(REACHY)
    wrong = f"{(int(code_of(ticket)) + 1) % 10**6:06d}"
    with pytest.raises(PairingRefused):
        await pairing.approve(wrong)
    assert pairing.poll(ticket.id).status is PairingStatus.PENDING
    assert not pairing.satellites()


async def test_a_code_typed_on_another_devices_request_is_refused(pairing: Pairing) -> None:
    kitchen = Manifest(Device("pi-cuisine", "raspberry-pi", "cuisine"), REACHY.capabilities, software=SOFTWARE)
    salon, cuisine = await pairing.request(REACHY), await pairing.request(kitchen)
    with pytest.raises(PairingRefused):
        await pairing.approve(code_of(cuisine), pairing_id=salon.id)
    satellite = await pairing.approve(code_of(salon), pairing_id=salon.id)
    assert satellite.id == "reachy-salon" and pairing.poll(cuisine.id).status is PairingStatus.PENDING


async def test_a_pairing_expires_after_ten_minutes(pairing: Pairing, clock: Clock) -> None:
    ticket = await pairing.request(REACHY)
    clock.now += timedelta(minutes=10)
    with pytest.raises(PairingRefused):
        await pairing.approve(code_of(ticket))
    assert pairing.poll(ticket.id).status is PairingStatus.EXPIRED
    assert pairing.poll(ticket.id).status is PairingStatus.EXPIRED, "still expired once forgotten"


async def test_an_approved_token_not_claimed_in_time_is_lost(pairing: Pairing, clock: Clock) -> None:
    ticket = await pairing.request(REACHY)
    await pairing.approve(code_of(ticket))
    clock.now += timedelta(minutes=11)
    assert (pairing.poll(ticket.id).status, pairing.poll(ticket.id).token) == (PairingStatus.EXPIRED, None)


async def test_an_unknown_pairing_reads_as_expired(pairing: Pairing) -> None:
    assert pairing.poll("not-a-pairing").status is PairingStatus.EXPIRED


async def test_a_revoked_satellite_is_refused_even_after_a_restart(pairing: Pairing, journal: Journal) -> None:
    token = await _paired(pairing)
    await pairing.revoke("reachy-salon", by=MATHIS)
    assert pairing.authenticate("reachy-salon", token) is None

    restarted = Pairing(journal)
    await restarted.start()
    assert restarted.authenticate("reachy-salon", token) is None
    with pytest.raises(ContractError):
        await restarted.revoke("reachy-salon")


async def test_paired_satellites_survive_a_restart_and_the_journal_never_holds_a_token(
    pairing: Pairing, journal: Journal
) -> None:
    token = await _paired(pairing)
    restarted = Pairing(journal)
    await restarted.start()
    assert restarted.authenticate("reachy-salon", token) is not None
    records = [entry.record for entry in await journal.log.read(LogQuery())]
    assert records and token not in str(records)


async def test_a_replaced_or_borrowed_token_is_refused(pairing: Pairing) -> None:
    old = await _paired(pairing)
    new = await _paired(pairing)  # paired again: the token is rotated
    assert pairing.authenticate("reachy-salon", old) is None
    assert pairing.authenticate("reachy-salon", new) is not None
    assert pairing.authenticate("enceinte-cuisine", new) is None, "a token only opens its own device"
    assert pairing.authenticate("reachy-salon", "nst1_guessed") is None


async def test_an_update_brings_what_it_adds_never_what_was_withheld_even_after_a_restart(journal: Journal) -> None:
    pairing = Pairing(journal)
    ticket = await pairing.request(REACHY)
    satellite = await pairing.approve(code_of(ticket), withheld=[Capability("audio.capture"), VIDEO_CAPTURE])
    assert satellite.capabilities == {EXPRESSION, IDENTIFY}, "the camera it does not have yet is withheld too"

    updated = ("audio.capture", EXPRESSION, VIDEO_CAPTURE, TOOLS)  # it no longer identifies itself
    device = Device("reachy-salon", "reachy-mini-2", "cuisine", brand="pollen-robotics")
    newer = replace(REACHY, device=device, capabilities=tuple(DeclaredCapability(Capability(c)) for c in updated))
    with link_up(pairing, RecordingDevice(), newer):
        [linked] = pairing.satellites()
    [offline] = pairing.satellites()
    await journal.publish(SatelliteConnected(source="satellites", device_id="reachy-salon", room="salon",
                                             model=device.model, brand=device.brand,
                                             capabilities=tuple(sorted(newer.names)), software=SOFTWARE,
                                             protocol=PROTOCOL))  # fmt: skip
    restarted = Pairing(journal)
    await restarted.start()
    [rebuilt] = restarted.satellites()
    assert linked.capabilities == offline.capabilities == rebuilt.capabilities == {EXPRESSION, TOOLS}
    for known in (linked, offline, rebuilt):
        assert (known.model, known.brand, known.room) == (device.model, device.brand, "salon"), "its room is ours"


async def test_asking_again_replaces_the_earlier_code(pairing: Pairing) -> None:
    first = await pairing.request(REACHY)
    second = await pairing.request(REACHY)
    with pytest.raises(PairingRefused):
        await pairing.approve(code_of(first) if code_of(first) != code_of(second) else "-")
    assert pairing.poll(first.id).status is PairingStatus.EXPIRED
    await pairing.approve(code_of(second))


async def test_too_many_waiting_devices_are_told_to_come_back_but_an_enrolled_one_still_pairs(
    journal: Journal,
) -> None:
    pairing = Pairing(journal, max_pending=1)
    started = await pairing.start_addition(PROVISIONED)
    await pairing.request(REACHY)
    with pytest.raises(TooManyPending):
        await pairing.request(Manifest(Device("other", "esp32", "salon"), software=SOFTWARE))
    ticket = await pairing.request(SENSOR, enrollment_code=started.code, method=PROVISIONED)
    assert ticket.status is PairingStatus.APPROVED


# Enrollment codes, made by a person adding a satellite.


async def test_a_device_with_an_enrollment_code_is_paired_at_once_where_the_addition_says(
    pairing: Pairing, journal: Journal
) -> None:
    started = await pairing.start_addition(
        PROVISIONED, by=MATHIS, name="Capteur de l'entrée", room="couloir", withheld=[IDENTIFY]
    )
    assert started.code is not None and len(started.code) == 8
    blinking = replace(SENSOR, capabilities=REACHY.capabilities)
    ticket = await pairing.request(blinking, enrollment_code=group(started.code).lower(), method=PROVISIONED)
    assert (ticket.status, ticket.device_code) == (PairingStatus.APPROVED, None), "no device code to present"

    state = pairing.poll(ticket.id)
    assert state.status is PairingStatus.APPROVED and state.token
    satellite = pairing.authenticate("capteur-entree", state.token)
    assert satellite is not None
    assert (satellite.room, satellite.name, satellite.capabilities) == (
        "couloir",
        "Capteur de l'entrée",
        {Capability("audio.capture"), EXPRESSION},
    )
    [paired] = await journal.history(SatellitePaired)
    assert (paired.proof, paired.method, paired.approved_by) == (Proof.ENROLLMENT_CODE, PROVISIONED, MATHIS)
    assert paired.addition_id == started.addition.id
    assert not pairing.additions(), "the addition is over"


async def test_an_enrollment_code_reads_back_whatever_the_case_dashes_and_lookalikes(pairing: Pairing) -> None:
    started = await pairing.start_addition(PROVISIONED)
    assert started.code is not None
    typed = " ".join(started.code).replace("0", "o").replace("1", "l").lower()
    assert (await pairing.request(SENSOR, enrollment_code=typed, method=PROVISIONED)).status is PairingStatus.APPROVED


async def test_an_enrollment_code_pairs_one_device_only(pairing: Pairing, journal: Journal) -> None:
    started = await pairing.start_addition(PROVISIONED)
    await pairing.request(SENSOR, enrollment_code=started.code, method=PROVISIONED)
    with pytest.raises(EnrollmentRefused) as refused:
        await pairing.request(REACHY, enrollment_code=started.code, method=PROVISIONED)
    assert refused.value.reason == "used"
    assert [s.id for s in pairing.satellites()] == ["capteur-entree"]
    [event] = await journal.history(SatelliteEnrollmentRefused)
    assert (event.device_id, event.reason, event.addition_id) == ("reachy-salon", "used", started.addition.id)


@pytest.mark.parametrize("reason", ["unknown", "expired", "cancelled"])
async def test_a_dead_enrollment_code_is_refused_and_says_why(pairing: Pairing, clock: Clock, reason: str) -> None:
    started = await pairing.start_addition(PROVISIONED, ttl_s=60)
    code = started.code if reason != "unknown" else "K7QF2M9X"
    if reason == "expired":
        clock.now += timedelta(seconds=60)
    if reason == "cancelled":
        await pairing.cancel_addition(started.addition.id, by=MATHIS)
    with pytest.raises(EnrollmentRefused) as refused:
        await pairing.request(SENSOR, enrollment_code=code, method=PROVISIONED)
    assert refused.value.reason == reason and not pairing.satellites()


async def test_an_expired_addition_is_journaled_once(pairing: Pairing, journal: Journal, clock: Clock) -> None:
    await pairing.start_addition(PairingMethod.QR, ttl_s=60)
    clock.now += timedelta(minutes=2)
    assert await pairing.expire_additions() == []
    assert await pairing.expire_additions() == []
    assert len(await journal.history(SatelliteAdditionExpired)) == 1


async def test_an_enrollment_code_comes_with_an_enrollment_method_the_device_declares(pairing: Pairing) -> None:
    started = await pairing.start_addition(PROVISIONED)
    for method in (None, PairingMethod.QR, PairingMethod.DISPLAY):
        with pytest.raises(ContractError):
            await pairing.request(SENSOR, enrollment_code=started.code, method=method)
    assert (await pairing.request(SENSOR, enrollment_code=started.code, method=PROVISIONED)).status.value == "approved"


async def test_an_addition_lasts_between_a_minute_and_a_week_and_cannot_pile_up(journal: Journal) -> None:
    pairing = Pairing(journal, max_additions=1)
    for ttl in (59, 7 * 24 * 3600 + 1):
        with pytest.raises(ContractError):
            await pairing.start_addition(PROVISIONED, ttl_s=ttl)
    with pytest.raises(ContractError):
        await pairing.start_addition(PROVISIONED, name="x" * 65)
    with pytest.raises(ContractError):
        await pairing.start_addition(PROVISIONED, room="Salon")
    await pairing.start_addition(PROVISIONED)
    with pytest.raises(PairingRefused):
        await pairing.start_addition(PROVISIONED)


async def test_additions_in_progress_survive_a_restart_and_the_journal_never_holds_a_code(
    pairing: Pairing, journal: Journal
) -> None:
    kept = await pairing.start_addition(PROVISIONED, room="cuisine")
    cancelled = await pairing.start_addition(PROVISIONED)
    await pairing.cancel_addition(cancelled.addition.id)
    restarted = Pairing(journal)
    await restarted.start()
    assert [a.id for a in restarted.additions()] == [kept.addition.id]
    ticket = await restarted.request(SENSOR, enrollment_code=kept.code, method=PROVISIONED)
    assert ticket.status is PairingStatus.APPROVED
    with pytest.raises(EnrollmentRefused):
        await restarted.request(REACHY, enrollment_code=cancelled.code, method=PROVISIONED)
    records = str([entry.record for entry in await journal.log.read(LogQuery())])
    assert kept.code is not None and kept.code not in records and str(cancelled.code) not in records


async def test_a_cancelled_or_unknown_addition_cannot_be_cancelled(pairing: Pairing) -> None:
    started = await pairing.start_addition(PROVISIONED)
    await pairing.cancel_addition(started.addition.id)
    for addition in (started.addition.id, "nope"):
        with pytest.raises(ContractError):
            await pairing.cancel_addition(addition)
    assert (await pairing.addition(started.addition.id)) is not None and await pairing.addition("nope") is None


# Two proofs racing for one pending device.


async def test_a_pending_device_can_be_handed_an_enrollment_code_and_its_device_code_is_then_refused(
    pairing: Pairing,
) -> None:
    ticket = await pairing.request(REACHY)
    started = await pairing.start_addition(PairingMethod.PROVISIONING, room="cuisine")
    state = await pairing.enroll(ticket.id, str(started.code), method=PROVISIONED)
    assert state.status is PairingStatus.APPROVED
    with pytest.raises(PairingRefused):
        await pairing.approve(code_of(ticket), pairing_id=ticket.id)
    claimed = pairing.poll(ticket.id)
    assert claimed.token and claimed.satellite is not None and claimed.satellite.room == "cuisine"


async def test_when_the_device_code_wins_the_enrollment_code_stays_usable(pairing: Pairing) -> None:
    ticket = await pairing.request(REACHY)
    started = await pairing.start_addition(PROVISIONED)
    await pairing.approve(code_of(ticket), pairing_id=ticket.id)
    with pytest.raises(NotPending):
        await pairing.enroll(ticket.id, str(started.code), method=PROVISIONED)
    assert pairing.poll(ticket.id).token, "the device keeps polling and gets its token"
    assert (await pairing.request(SENSOR, enrollment_code=started.code, method=PROVISIONED)).status.value == "approved"


async def test_an_enrollment_for_an_unknown_pairing_is_not_pending(pairing: Pairing) -> None:
    with pytest.raises(NotPending):
        await pairing.enroll("nope", "K7QF2M9X", method=PROVISIONED)


async def test_typing_a_device_code_for_an_addition_applies_it_and_completes_it(
    pairing: Pairing, journal: Journal
) -> None:
    started = await pairing.start_addition(PairingMethod.SPEECH, name="Reachy", room="bureau", by=MATHIS)
    assert started.code is None, "a device code addition makes no code"
    ticket = await pairing.request(REACHY)
    satellite = await pairing.approve(code_of(ticket), pairing_id=ticket.id, addition_id=started.addition.id)
    assert (satellite.room, satellite.name) == ("bureau", "Reachy")
    [paired] = await journal.history(SatellitePaired)
    assert (paired.proof, paired.method) == (Proof.DEVICE_CODE, PairingMethod.SPEECH)
    [completed] = await journal.history(SatelliteAdditionCompleted)
    assert completed.device_id == "reachy-salon"
    with pytest.raises(PairingRefused) as over:
        await pairing.approve(code_of(await pairing.request(REACHY)), addition_id=started.addition.id)
    assert over.value.reason == "addition_over"


async def test_what_the_addition_withholds_adds_to_what_the_approver_does(pairing: Pairing) -> None:
    started = await pairing.start_addition(PairingMethod.SPEECH, withheld=[EXPRESSION])
    ticket = await pairing.request(REACHY)
    satellite = await pairing.approve(code_of(ticket), addition_id=started.addition.id, withheld=[IDENTIFY])
    assert satellite.capabilities == {Capability("audio.capture")}


async def test_a_device_code_approval_refuses_an_enrollment_method(pairing: Pairing) -> None:
    ticket = await pairing.request(REACHY)
    with pytest.raises(ContractError):
        await pairing.approve(code_of(ticket), method=PairingMethod.QR)
    enrolled = await pairing.start_addition(PairingMethod.QR)
    with pytest.raises(ContractError):
        await pairing.approve(code_of(ticket), addition_id=enrolled.addition.id)


# Rate limits.


async def test_wrong_codes_from_one_address_are_limited_then_forgiven(journal: Journal, clock: Clock) -> None:
    pairing = Pairing(journal, clock=clock, limiter=AttemptLimiter(per_source=2, overall=10, window_s=60))
    started = await pairing.start_addition(PROVISIONED)
    for _ in range(2):
        with pytest.raises(EnrollmentRefused):
            await pairing.request(SENSOR, enrollment_code="ZZZZZZZZ", method=PROVISIONED, source="10.0.0.9")
    with pytest.raises(TooManyAttempts) as limited:
        await pairing.request(SENSOR, enrollment_code=started.code, method=PROVISIONED, source="10.0.0.9")
    assert 1 <= limited.value.retry_after_s <= 60, "even the right code waits: the limit reveals nothing"
    other = await pairing.request(REACHY, enrollment_code=started.code, method=PROVISIONED, source="10.0.0.7")
    assert other.status is PairingStatus.APPROVED, "another address is not limited"
    clock.now += timedelta(seconds=61)
    with pytest.raises(EnrollmentRefused):
        await pairing.request(SENSOR, enrollment_code="ZZZZZZZZ", method=PROVISIONED, source="10.0.0.9")


async def test_wrong_codes_from_everywhere_are_limited_overall(journal: Journal) -> None:
    pairing = Pairing(journal, limiter=AttemptLimiter(per_source=5, overall=3))
    for i in range(3):
        with pytest.raises(EnrollmentRefused):
            await pairing.request(SENSOR, enrollment_code="ZZZZZZZZ", method=PROVISIONED, source=f"10.0.0.{i}")
    with pytest.raises(TooManyAttempts):
        await pairing.enroll("any", "ZZZZZZZZ", method=PROVISIONED, source="10.0.0.99")


# Identify.


async def test_a_pending_device_hears_identify_once_at_its_next_poll(pairing: Pairing, journal: Journal) -> None:
    ticket = await pairing.request(REACHY)
    await pairing.identify_pending(ticket.id, by=MATHIS)
    assert pairing.poll(ticket.id).identify is True
    assert pairing.poll(ticket.id).identify is False
    [asked] = await journal.history(SatelliteIdentifyRequested)
    assert (asked.device_id, asked.pairing_id, asked.requested_by) == ("reachy-salon", ticket.id, MATHIS)


async def test_identify_is_refused_to_a_device_that_cannot_or_does_not_wait(pairing: Pairing) -> None:
    quiet = await pairing.request(Manifest(Device("micro", "esp32", "salon"), software=SOFTWARE))
    with pytest.raises(DeviceUnavailable) as unsupported:
        await pairing.identify_pending(quiet.id)
    with pytest.raises(DeviceUnavailable) as unknown:
        await pairing.identify_pending("nope")
    assert (unsupported.value.reason, unknown.value.reason) == ("unsupported", "unknown")


async def test_a_paired_device_is_asked_to_identify_through_its_link_while_connected(pairing: Pairing) -> None:
    await _paired(pairing)
    with pytest.raises(DeviceUnavailable) as offline:
        await pairing.identify("reachy-salon")
    assert offline.value.reason == "offline"
    device = RecordingDevice()
    with link_up(pairing, device, REACHY):
        await pairing.identify("reachy-salon", by=MATHIS)
    assert device.identified == 1
    with pytest.raises(DeviceUnavailable):
        await pairing.identify("reachy-salon")


async def test_revoking_ends_a_device_s_link_even_one_coming_up_as_it_is_revoked(pairing: Pairing) -> None:
    known = pairing.authenticate("reachy-salon", await _paired(pairing))
    assert known is not None
    linked, reconnecting = RecordingDevice(), RecordingDevice()
    with link_up(pairing, linked, REACHY):
        await pairing.revoke("reachy-salon")
        assert linked.revoked is LinkEnd.REVOKED
    with pairing.online(known, reconnecting, REACHY):  # its token was checked before the revoke
        assert reconnecting.revoked is LinkEnd.REVOKED


async def test_pairing_a_linked_device_again_ends_the_link_the_replaced_pairing_allowed(pairing: Pairing) -> None:
    await _paired(pairing)
    linked = RecordingDevice()
    with link_up(pairing, linked, REACHY):
        await pair_by_code(pairing, REACHY, withheld=[IDENTIFY])
        assert linked.revoked is LinkEnd.PAIRED_AGAIN


async def test_a_link_authenticated_before_its_device_was_paired_again_never_stands_for_it(pairing: Pairing) -> None:
    earlier = pairing.authenticate("reachy-salon", await _paired(pairing))
    assert earlier is not None
    await pair_by_code(pairing, REACHY, withheld=[IDENTIFY])
    stale, current = RecordingDevice(), RecordingDevice()
    with link_up(pairing, current, REACHY):
        with pairing.online(earlier, stale, replace(REACHY, software=Software("nestor-reachy", "0.0.1"))):
            assert stale.revoked is LinkEnd.PAIRED_AGAIN
            [satellite] = pairing.satellites()
            assert satellite.software == REACHY.software, "what it says is not taken for the device's"
        await pairing.revoke("reachy-salon")
        assert current.revoked is LinkEnd.REVOKED, "the link of the current pairing is still the one reached"


@pytest.mark.parametrize("setting", ["access", "answers"])
async def test_a_setting_saved_as_a_device_links_or_is_revoked_undoes_neither(
    pairing: Pairing, journal: Journal, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    async def save() -> None:
        if setting == "access":
            await pairing.set_access("reachy-salon", MediaAccess(camera=False))
        else:
            await pairing.set_answers("reachy-salon", False)

    await _paired(pairing)
    updated = replace(REACHY, capabilities=(*REACHY.capabilities, DeclaredCapability(TOOLS)))
    publish = journal.publish

    async def as_it_links(event: Event) -> None:
        with link_up(pairing, RecordingDevice(), updated):
            await publish(event)

    monkeypatch.setattr(journal, "publish", as_it_links)
    await save()
    [satellite] = pairing.satellites()
    assert satellite.capabilities == updated.names
    assert (satellite.access.camera, satellite.awaits_answers) == (setting != "access", setting != "answers")

    async def as_it_is_revoked(event: Event) -> None:
        monkeypatch.setattr(journal, "publish", publish)
        await pairing.revoke("reachy-salon")
        await publish(event)

    monkeypatch.setattr(journal, "publish", as_it_is_revoked)
    with pytest.raises(KeyError):
        await save()
    assert pairing.satellites() == []


async def test_identify_is_refused_to_a_satellite_not_allowed_it_or_unknown(pairing: Pairing) -> None:
    ticket = await pairing.request(REACHY)
    await pairing.approve(code_of(ticket), withheld=[IDENTIFY])
    with link_up(pairing, RecordingDevice(), REACHY), pytest.raises(DeviceUnavailable) as unsupported:
        await pairing.identify("reachy-salon")
    with pytest.raises(DeviceUnavailable) as unknown:
        await pairing.identify("nope")
    assert (unsupported.value.reason, unknown.value.reason) == ("unsupported", "unknown")


# Software and updates.

UPDATABLE = Manifest(
    Device("enceinte-salon", "raspberry-pi-4", "salon"),
    (DeclaredCapability(UPDATE),),
    software=Software("nestor-satellite", "0.5.0"),
)


async def test_the_software_a_device_connects_with_becomes_the_one_known_and_survives_a_restart(
    journal: Journal,
) -> None:
    pairing = Pairing(journal)
    await _paired(pairing, UPDATABLE)
    newer = Manifest(UPDATABLE.device, UPDATABLE.capabilities, software=Software("nestor-satellite", "0.6.0"))
    assert pairing.last_seen("enceinte-salon") is None
    with link_up(pairing, RecordingDevice(), newer):
        [satellite] = pairing.satellites()
        assert satellite.software.version == "0.6.0"
        assert pairing.last_seen("enceinte-salon") is not None
    connected = SatelliteConnected(source="satellites", device_id="enceinte-salon", room="salon",
                                   model="raspberry-pi-4", capabilities=(UPDATE,),
                                   software=Software("nestor-satellite", "0.6.1"), protocol=PROTOCOL)  # fmt: skip
    await journal.publish(connected)

    restarted = Pairing(journal)
    await restarted.start()
    [satellite] = restarted.satellites()
    assert satellite.software == Software("nestor-satellite", "0.6.1")
    assert restarted.last_seen("enceinte-salon") == connected.at


async def test_a_device_is_asked_to_install_only_the_newer_version_it_reported(
    pairing: Pairing, journal: Journal
) -> None:
    await _paired(pairing, UPDATABLE)
    device = RecordingDevice()
    with link_up(pairing, device, UPDATABLE):
        with pytest.raises(DeviceUnavailable) as silent:
            await pairing.update("enceinte-salon")
        await pairing.reported("enceinte-salon", UpdateStatus(UpdateState.CURRENT))
        with pytest.raises(DeviceUnavailable) as current:
            await pairing.update("enceinte-salon")
        await pairing.reported("enceinte-salon", UpdateStatus(UpdateState.INSTALLING, "0.6.0"))
        with pytest.raises(DeviceUnavailable) as installing:
            await pairing.update("enceinte-salon")
        assert {silent.value.reason, current.value.reason, installing.value.reason} == {"current"}

        await pairing.reported("enceinte-salon", UpdateStatus(UpdateState.AVAILABLE, "0.6.0"))
        assert await pairing.update("enceinte-salon", by=MATHIS) == "0.6.0"
    assert device.updates == ["0.6.0"]
    [asked] = await journal.history(SatelliteUpdateRequested)
    assert (asked.device_id, asked.running, asked.target, asked.requested_by) == (
        "enceinte-salon",
        "0.5.0",
        "0.6.0",
        MATHIS,
    )


async def test_an_update_is_refused_to_a_device_unknown_offline_or_not_allowed_it(pairing: Pairing) -> None:
    await _paired(pairing)  # REACHY: no device.update
    with pytest.raises(DeviceUnavailable) as unknown:
        await pairing.update("nope")
    with pytest.raises(DeviceUnavailable) as unsupported:
        await pairing.update("reachy-salon")
    await _paired(pairing, UPDATABLE)
    with pytest.raises(DeviceUnavailable) as offline:
        await pairing.update("enceinte-salon")
    assert (unknown.value.reason, unsupported.value.reason, offline.value.reason) == (
        "unknown",
        "unsupported",
        "offline",
    )


async def test_what_an_online_device_reports_is_kept_while_linked_and_journaled_when_it_changes(
    pairing: Pairing, journal: Journal
) -> None:
    await _paired(pairing, UPDATABLE)
    available = UpdateStatus(UpdateState.AVAILABLE, "0.6.0", "https://x.org/0.6.0")
    await pairing.reported("enceinte-salon", available)
    assert pairing.update_status("enceinte-salon") is None, "not while offline"
    with link_up(pairing, RecordingDevice(), UPDATABLE):
        await pairing.reported("enceinte-salon", available)
        await pairing.reported("enceinte-salon", available)
        assert pairing.update_status("enceinte-salon") == available
        await pairing.reported("enceinte-salon", UpdateStatus(UpdateState.INSTALLING, "0.6.0"))
    assert pairing.update_status("enceinte-salon") is None, "forgotten with the link"
    reported = await journal.history(SatelliteUpdateReported)
    assert [(e.state, e.target) for e in reported if isinstance(e, SatelliteUpdateReported)] == [
        (UpdateState.AVAILABLE, "0.6.0"),
        (UpdateState.INSTALLING, "0.6.0"),
    ]


async def test_how_a_device_listens_for_the_wake_word_is_journaled_when_it_changes_and_forgotten_once_revoked(
    pairing: Pairing, journal: Journal
) -> None:
    await _paired(pairing)
    keywords = WakeWordReport(word="Richie", engine=WakeEngine.KEYWORDS)
    refused = WakeWordReport(word="Richie", engine=WakeEngine.KEYWORDS, error="no engine for the format livekit-v2")
    await pairing.reported("reachy-salon", keywords)
    assert pairing.wake_report("reachy-salon") is None, "not while offline"
    with link_up(pairing, RecordingDevice(), REACHY):
        await pairing.reported("reachy-salon", keywords)
        await pairing.reported("reachy-salon", keywords)  # after a reconnection: nothing new
        await pairing.reported("reachy-salon", refused)
    assert pairing.wake_report("reachy-salon") == refused, "kept once the link is down"
    journaled = await journal.history(SatelliteWakeWord)
    assert [(e.device_id, e.room, e.error) for e in journaled] == [
        ("reachy-salon", "salon", None),
        ("reachy-salon", "salon", "no engine for the format livekit-v2"),
    ]

    restarted = Pairing(journal)
    await restarted.start()
    assert restarted.wake_report("reachy-salon") == refused
    await restarted.revoke("reachy-salon")
    assert restarted.wake_report("reachy-salon") is None
    again = Pairing(journal)
    await again.start()
    assert again.wake_report("reachy-salon") is None
