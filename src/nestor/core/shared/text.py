"""Text cut to fit where people read it, sizes and durations as they read them, and the words that tell what a text
is about, and words compared as spelt."""

import re
import unicodedata

_WORD = re.compile(r"[a-z0-9]+")
_STEM = 5  # words compared on their first letters: "notified" finds "notifications"
_COMMON = frozenset(  # words of any question
    re.findall(
        r"\w+",
        "the and for you your can could would with what how does into from that this are not use has have its any",
    )
)


def folded(text: str) -> str:
    """`text` whatever its case and accents: "Été" → "ete"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def shorten(text: str, limit: int) -> str:
    """`text` on one line, cut to `limit` characters with an ellipsis when it is longer."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def byte_size(size: int) -> str:
    """A file's size as people read it: `830 bytes`, `47 KB`, `2.4 MB`."""
    if size < 1024:
        return f"{size} bytes"
    return f"{size / 1024:.0f} KB" if size < 1024 * 1024 else f"{size / 1024 / 1024:.1f} MB"


def duration(seconds: float) -> str:
    """How long something lasted, as people read it: `40 s`, `12 min`, `1.5 h`."""
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes = seconds / 60
    return f"{minutes:.0f} min" if minutes < 60 else f"{minutes / 60:.1f} h"


def stems(text: str) -> set[str]:
    """The words of `text` that tell what it is about, on their first letters, to compare two texts by the words they
    share: short and common words left out."""
    return {w[:_STEM] for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in _COMMON}
