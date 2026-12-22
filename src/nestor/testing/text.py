"""How the doubles compare text: lower-cased words without accents."""

from nestor.core import folded


def folded_words(text: str) -> list[str]:
    """The words of `text`, lower-cased and without accents, in order: "Végétarienne." → ["vegetarienne"]."""
    return "".join(c if c.isalnum() else " " for c in folded(text)).split()
