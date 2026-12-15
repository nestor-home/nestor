"""Whether words heard aside (`InboundMessage.aside`) were said to the assistant: a small model decides from what was
heard and the assistant's last line, while the answer is being written (`agent.addressed`). The prompt and the models
it suits come from the `addressed` bench: missing a request costs more than a false alarm, so anything but a clear
"no" in time lets the answer out. Only a clear "yes" in time vouches for the words as a request, as a wake word does
(`Addressed.YES`): a sensitive action asked that way is done at once on the satellite."""

import asyncio
import logging
import re
from enum import StrEnum

from nestor.core import ProviderError
from nestor.modules.cognition.model import LanguageModel, Message, ModelRequest, Role, text_answer

log = logging.getLogger("nestor.conversation")

NO = frozenset({"no", "non"})  # a first word that keeps the assistant silent
YES = frozenset({"yes", "oui"})  # one that vouches for the words as said to it
INSTRUCTIONS = """You filter speech for {name}, a voice assistant whose microphone sits in a living room where a TV, \
a radio or other people can be heard.
You get what was just transcribed and {name}'s last line. Decide if the speaker is talking to {name}: a command, a \
question, or an answer to {name}'s last line.
Answer no for TV, radio, ads, films, people talking to each other, people talking about {name}, and hesitations.
If a request to {name} is mixed with TV speech, answer yes. The name may be misspelled. Any language.
Missing a real request is worse than a false alarm: if unsure, answer yes.
Reply with one word: yes or no."""


class Addressed(StrEnum):
    """What the check found: said to the assistant (`YES`), not (`NO`), or no clear answer in time (`UNSURE`), which
    lets the answer out without vouching for it."""

    YES = "yes"
    NO = "no"
    UNSURE = "unsure"


class AddressedCheck:
    """Asks `model` whether what was heard was said to `assistant`, waiting `wait_s` at most."""

    def __init__(self, model: LanguageModel, *, assistant: str, wait_s: float) -> None:
        self.model, self.assistant, self.wait_s = model, assistant, wait_s
        self._instructions = Message(role=Role.SYSTEM, content=INSTRUCTIONS.format(name=assistant))

    async def addressed(self, heard: str, last: str | None) -> Addressed:
        """`NO` or `YES` only when the model says so clearly in time; a failure, a delay or another answer is
        `UNSURE`."""
        said = f'"{last}"' if last else "(nothing yet)"
        asked = Message.user(f'{self.assistant}\'s last line: {said}\nJust heard: "{heard}"')
        request = ModelRequest(messages=(self._instructions, asked))
        try:
            answer = await asyncio.wait_for(text_answer(self.model, request), self.wait_s)
        except (ProviderError, TimeoutError) as error:
            log.warning("addressed check: no answer (%r), taken as said to the assistant", error)
            return Addressed.UNSURE
        first = re.match(r"\W*(\w*)", answer)
        word = first[1].lower() if first else ""
        return Addressed.NO if word in NO else Addressed.YES if word in YES else Addressed.UNSURE
