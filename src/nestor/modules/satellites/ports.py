"""What a transport adapter implements to let satellites in."""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from nestor.modules.cognition.tools import ToolProvider
from nestor.modules.journal import Journal
from nestor.modules.satellites.media import MediaRelay
from nestor.modules.satellites.service import Pairing
from nestor.modules.satellites.wake_words import WakeWords


class SatelliteHost(ABC):
    """A component that accepts satellite connections (the voice channel's WebRTC gateway, later a
    WebSocket one). The runtime hands it the pairing service, which decides who may connect, and the
    journal, where connections and observations are written, and the household's wake word, which it gives every
    device allowed `audio.capture` and tells them again when it changes. While it holds a paired device's link,
    it registers how to reach it with `Pairing.online`, so a person can ask it to identify itself."""

    @abstractmethod
    def host_satellites(self, pairing: Pairing, journal: Journal, wake_words: WakeWords) -> None:
        """Called once, before the component serves."""

    @abstractmethod
    def satellite_url(self, seen_as: str) -> str | None:
        """The base URL devices reach this host at (it goes into pairing URIs), `None` when it serves
        none. `seen_as` is the host name the household reaches Nestor by (the admin's, as the browser
        sees it): a host listening on every interface is reached by that name."""

    def media_relay(self) -> MediaRelay | None:
        """What watching and calling through its devices go through, `None` when it relays no media."""
        return None

    def tool_providers(self) -> Sequence[ToolProvider]:
        """The tools it offers the model: its linked devices' own (`device.tools`), and those of its spoken
        conversations (closing one)."""
        return ()
