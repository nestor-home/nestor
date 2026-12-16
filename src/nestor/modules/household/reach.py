"""Where Nestor writes to someone of the household: their `reach` when it is set, else their thread on the web, in the
admin, once they have an account to read it with. Someone with neither has nowhere to be written to."""

from collections.abc import Callable

from nestor.core import PersonId
from nestor.modules.channels import Address
from nestor.modules.household.types import Person


class Reach:
    """`thread`: the address of someone's thread on the web (`ChatChannel.thread`), `None` without a web channel;
    `signed_up`: whether someone has an account to read it with, asked each time (accounts are created later, by
    invitation)."""

    def __init__(self, *, thread: Callable[[PersonId], Address] | None, signed_up: Callable[[PersonId], bool]) -> None:
        self._thread, self._signed_up = thread, signed_up

    def thread(self, person: Person) -> Address | None:
        """Their thread on the web, when they can read it."""
        return self._thread(person.id) if self._thread is not None and self._signed_up(person.id) else None

    def written(self, person: Person) -> Address | None:
        """Where to write to them when they are not in the conversation."""
        return person.reach or self.thread(person)

    def on(self, person: Person, channel: str) -> Address | None:
        """Where to write to them on `channel`: their account there, or their thread on the web."""
        return next((a for a in self.addresses(person) if a.channel == channel), None)

    def addresses(self, person: Person) -> tuple[Address, ...]:
        """Every place they read Nestor in writing: their thread on the web, their accounts, their `reach`."""
        found = [self.thread(person), *(Address(a.channel, a.sender) for a in person.accounts), person.reach]
        return tuple(dict.fromkeys(a for a in found if a is not None))

    def channels(self, person: Person) -> tuple[str, ...]:
        """The channels they read Nestor on in writing, sorted."""
        return tuple(sorted({a.channel for a in self.addresses(person)}))
