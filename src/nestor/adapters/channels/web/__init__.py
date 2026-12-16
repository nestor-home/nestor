"""The web as a channel, `kind: web`: Nestor's own written channel, one thread per person with an account, served by the
admin. Someone without `reach` is written to there. The thread itself is the domain's (`ChatChannel`)."""

from nestor.adapters.channels.web.settings import WebSettings, build
from nestor.modules.system.selfmap import Card
from nestor.runtime.plugins import Family, Plugin

plugin = Plugin(
    Family.CHANNEL,
    "web",
    WebSettings,
    build,
    card=Card(
        summary="Each person has one thread with Nestor in the admin, with files and voice messages; Nestor writes "
        "there to whoever has no other written channel.",
        docs="channels#choose-channels",
    ),
)

__all__ = ["plugin"]
