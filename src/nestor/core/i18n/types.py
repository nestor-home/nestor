"""Locales and messages."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import NewType

from nestor.core.exceptions import ContractError

Locale = NewType("Locale", str)  # BCP 47: "fr-FR", "en"

type Argument = str | int | float


@dataclass(frozen=True, slots=True)
class Message:
    """Something to tell a person, by id, with its arguments; rendered by a `Localizer`.

    Ids are kebab-case and namespaced by what owns them (`delivery-in-room`, `channel-apology`);
    arguments are plain values so messages can travel in events and over the API. `None` is not one:
    Fluent cannot format it, so a message that may lack a value says so with an argument of its own
    (`chosen = "no"`) and selects its wording on it; a `Message` refuses any other value at once.
    """

    id: str
    args: Mapping[str, Argument] = field(default_factory=dict)

    def __post_init__(self) -> None:
        wrong = sorted(k for k, v in self.args.items() if not isinstance(v, str | int | float))
        if wrong:
            raise ContractError(f"message {self.id!r}: {', '.join(wrong)} must be text or a number")

    @classmethod
    def of(cls, id: str, /, **args: Argument) -> "Message":
        return cls(id, args)


def language_of(locale: Locale | str) -> str:
    """The language of a locale, without its region: `fr` for `fr-FR`."""
    return str(locale).replace("_", "-").split("-")[0].lower()


def among(code: str | None, languages: Iterable[Locale]) -> Locale | None:
    """The one of `languages` that `code` names (`fr`, `fr-FR` and `fr_CA` all name `fr-FR`, as `negotiate` finds it),
    `None` when it names none of them or is none."""
    return (negotiate(code, languages, _NONE) or None) if code else None


_NONE = Locale("")  # what `among` asks `negotiate` for when nothing matches


def negotiate(wanted: Locale | str, available: Iterable[Locale], default: Locale) -> Locale:
    """The best available locale for `wanted`: exact, then same language, then `default`
    (BCP 47 lookup, RFC 4647 §3.4, without wildcards)."""
    options = list(available)
    by_tag = {o.casefold(): o for o in options}
    tag = str(wanted).replace("_", "-").casefold()
    while tag:
        if tag in by_tag:
            return by_tag[tag]
        same_language = [o for o in options if o.casefold().split("-")[0] == tag]
        if same_language:
            return same_language[0]
        tag = tag.rpartition("-")[0]
    return default
