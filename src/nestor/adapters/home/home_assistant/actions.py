"""What Home Assistant's own MCP server says of an action, read to tell one that is done and needs no word.

Its tools answer in JSON. An intent's (`HassTurnOn`…): `response_type` and `data`, whose `failed` lists the targets it
could not act on. It is `action_done` unless the intent says otherwise, for one that reads too (`HassTimerStatus`),
which gives what it read in `speech_slots`; what a household's own intent answers is in `speech`. A script's and the
assistant's own: `success` and what it gave in `result`.
"""

import json

from nestor.modules.cognition.tools import ToolOutput


def acknowledged(output: ToolOutput) -> bool:
    """Whether the action did all it was asked and gave nothing to tell; anything not understood takes words."""
    try:
        said = json.loads(output) if isinstance(output, str) else output
    except ValueError:
        return False
    if not isinstance(said, dict):
        return False
    if said.get("response_type") == "action_done":
        data = said.get("data")
        tells = said.get("speech") or said.get("speech_slots")
        return isinstance(data, dict) and not data.get("failed") and not tells
    return said.get("success") is True and said.get("result", {}) in ({}, None)
