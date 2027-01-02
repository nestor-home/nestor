"""How written sentences end, in any language: whether words end on a question, and whether they go past a sentence."""

import re

_CLOSING = " \t\n\u00a0\"'\u00bb\u201d\u2019)]"  # what may close a sentence after its last mark
_QUESTION_MARKS = ("?", "\uff1f", "\u061f", "\u037e")  # Latin, full-width, Arabic, Greek
# a sentence's last mark with words after it: a space between them, but for the full-width marks
_GOES_ON = re.compile(r"[.!?\u2026\u061f\u037e][\"'\u00bb\u201d\u2019)\]]*\s+\S|[\u3002\uff01\uff1f]\s*\S|\n\s*\S")


def asks(text: str) -> bool:
    """Whether `text` ends with a question, whatever closes it (quotes, brackets)."""
    return text.rstrip(_CLOSING).endswith(_QUESTION_MARKS)


def past_a_sentence(text: str) -> bool:
    """Whether `text` holds more than one sentence, as far as its marks tell (an abbreviation ends one too)."""
    return _GOES_ON.search(text.strip()) is not None
