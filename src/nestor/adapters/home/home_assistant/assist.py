"""Home Assistant's own conversation agent, asked first: the actions Assist does without a language model (its intents
in every language it speaks, the devices it exposes, their aliases and areas) are done there, at once; what it does
not understand, and every question, go on to Nestor's model, whose words they need. As Home Assistant's own "prefer
handling commands locally".

Recognise first, act second, over Home Assistant's WebSocket API, both in the household's language (Home Assistant's
own may be another: a sentence is matched only against the intents of the language it is asked in, so a request in
another language goes on to the model), apart so that a request may be recognised before it is complete and acted on
once it is:

1. `conversation/agent/homeassistant/debug` matches the words without doing anything (what Assist's debug view in the
   developer tools shows): the intent, where it comes from and the entities it would act on.
2. Nothing matched: the model answers. A question (an intent that reads: `HassGetState`, `HassGetWeather`,
   `HassTimerStatus`…) is left to the model, nothing run. A match whose effect cannot be checked first (a sentence
   trigger of an automation, an intent of the installation's own, `intent_script`, which may run anything) or that
   would act on an entity the household's `sensitive` or `never_from_satellites` rules cover (or one Nestor does not
   know) is left to the model too, whose tool calls follow the toolbox's rules as for any action. Anyone in the room
   may otherwise act on the home, as through the model.
3. `conversation/process` with `agent_id` `conversation.home_assistant`, its built-in agent: `action_done` (with the
   targets that `failed`), or `error` with a code (`failed_to_handle`: it understood and failed). A `query_answer`
   from an intent the name did not tell is left to the model as a question: answering did nothing.
"""

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat

from nestor.adapters.home.home_assistant.client import (
    AuthenticationRejected,
    HomeAssistantSession,
    SessionLost,
    websocket_url,
)
from nestor.modules.conversation import Handled, LocalAnswer, LocalCommands, Passed, Recognised

logger = logging.getLogger(__name__)

AGENT = "conversation.home_assistant"  # Home Assistant's built-in agent, whatever agent Assist is set to use
MATCH = "conversation/agent/homeassistant/debug"
PROCESS = "conversation/process"
UNDERSTOOD_AND_FAILED = "failed_to_handle"
OWN_INTENTS = "Hass"  # Home Assistant's own intents (`HassTurnOn`, `HassStartTimer`): they do what their targets say
# its own intents that only read (`HassGetState`, `HassClimateGetTemperature`, `HassTimerStatus`,
# `HassShoppingListLastItems`): an answer, which takes words
QUESTIONS = re.compile(r"Get|Status$|LastItems$")

type Guarded = Callable[[str], bool]  # entity id → acting on it is sensitive or restricted, or it is unknown


class AssistSettings(BaseModel):
    """How Home Assistant's own agent is asked first: `timeout_s` for recognising and acting together. Where is the
    agent's: wherever the turn's surface shows an action done without a word, whether the request was said or typed."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    timeout_s: PositiveFloat = Field(default=3.0, json_schema_extra={"advanced": True})


class HomeAssistantCommands(LocalCommands):
    """`guarded`: whether acting on an entity is sensitive or restricted (the household's `sensitive` and
    `never_from_satellites` targets), so left to the model; true for one it does not know."""

    def __init__(self, url: str, token: str, settings: AssistSettings, guarded: Guarded) -> None:
        self._url, self._token, self._settings, self._guarded = websocket_url(url), token, settings, guarded
        self._session: HomeAssistantSession | None = None
        self._lock = asyncio.Lock()

    async def recognise(self, text: str, language: str) -> Recognised | Passed:
        clock = asyncio.get_running_loop().time
        deadline = clock() + self._settings.timeout_s  # for acting too
        async with self._lock:  # one request at a time on the session, which a failure closes
            try:
                async with asyncio.timeout_at(deadline):
                    found = await (await self._open()).ask(MATCH, sentences=[text], language=language)
            except (TimeoutError, SessionLost, AuthenticationRejected) as error:
                await self._unreachable(error)
                return Passed.UNREACHABLE
        if found is None:  # a version or a token that cannot match without acting
            return Passed.UNREACHABLE
        matched = _match(found)
        if matched is None:
            return Passed.NOT_UNDERSTOOD
        if QUESTIONS.search(intent := str(matched["intent"].get("name", ""))):
            return Passed.QUESTION
        targets = _targets(matched)
        if targets is None or any(self._guarded(entity) for entity in targets):
            return Passed.GUARDED
        done = f"{intent} {', '.join(targets)}".strip()
        return Recognised(text, language, done, within_s=max(deadline - clock(), 0.0))

    async def act(self, recognised: Recognised) -> LocalAnswer | Passed:
        asked = False  # past that, what it did is unknown, not nothing
        async with self._lock:
            try:
                async with asyncio.timeout(recognised.within_s):
                    session = await self._open()
                    asked = True
                    answer = await session.command(
                        PROCESS, text=recognised.text, language=recognised.language, agent_id=AGENT
                    )
            except (TimeoutError, SessionLost, AuthenticationRejected) as error:
                await self._unreachable(error)
                return LocalAnswer(Handled.FAILED, done=recognised.done) if asked else Passed.UNREACHABLE
        return _read(answer, done=recognised.done)

    async def aclose(self) -> None:
        await self._drop()

    async def _unreachable(self, error: Exception) -> None:
        await self._drop()  # an answer coming late is never read as another's
        logger.warning("Home Assistant's agent did not answer: %s", error or "too slow")

    async def _open(self) -> HomeAssistantSession:
        if self._session is None:
            self._session = await HomeAssistantSession.open(self._url, self._token)
        return self._session

    async def _drop(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()


def _match(found: Any) -> dict[str, Any] | None:
    """The one sentence's match, when it fully matched an intent."""
    results = found.get("results") if isinstance(found, dict) else None
    matched = results[0] if isinstance(results, list) and len(results) == 1 else None
    if not isinstance(matched, dict) or matched.get("match") is not True or not isinstance(matched.get("intent"), dict):
        return None  # nothing, a partial match, or a sentence trigger (whose actions are an automation's)
    return matched


def _targets(matched: dict[str, Any]) -> list[str] | None:
    """The entities its intent acts on, none for one that acts on no entity (a timer, the weather); `None` when what
    it does cannot be known from them: an intent of the installation's own (`intent_script`) may run anything."""
    targets = matched.get("targets") or {}
    if not str(matched["intent"].get("name", "")).startswith(OWN_INTENTS) or not isinstance(targets, dict):
        return None
    return sorted(targets)


def _read(answer: Any, *, done: str) -> LocalAnswer | Passed:
    response = answer.get("response") if isinstance(answer, dict) else None
    if not isinstance(response, dict):
        return LocalAnswer(Handled.FAILED, done=done)  # asked to act, and no word of what came of it
    speech = str(((response.get("speech") or {}).get("plain") or {}).get("speech") or "").strip()
    data = response.get("data") or {}
    match response.get("response_type"):
        case "action_done":
            return LocalAnswer(Handled.FAILED if data.get("failed") else Handled.ACTED, speech, done)
        case "query_answer":  # a question its name did not tell: answering did nothing
            return Passed.QUESTION
        case "error" if data.get("code") == UNDERSTOOD_AND_FAILED:
            return LocalAnswer(Handled.FAILED, speech, done)
        case _:
            return Passed.NOT_UNDERSTOOD
