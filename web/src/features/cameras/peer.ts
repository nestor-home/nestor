/**
 * A session through a satellite, from the browser: one WebRTC connection to Nestor, which relays the device. The
 * browser receives the device's video when it may watch, and for a call sends its microphone and hears the room.
 * It gathers with the ICE servers Nestor gives it just before (a relay when there is one, with credentials of its
 * own), and the offer leaves once every candidate is gathered (Nestor does not trickle them). A connection that is
 * not up within the time Nestor gives with its servers has no path to Nestor from this network: it ends as `unreachable`.
 */
import { api, type MediaIce, type MediaPurpose, type MediaSession } from "@/api";
import { openMicrophoneStream } from "@/lib/audio/microphone";

/** How long candidates may take to gather before the offer leaves with those found. */
const GATHERING_MS = 3_000;

/** Why a session ended on its own: after it was up, or because it never came up. */
export type Ending = "ended" | "unreachable";

/** This browser has no WebRTC. */
export class Unsupported extends Error {
  constructor() {
    super("no WebRTC in this browser");
    this.name = "Unsupported";
  }
}

export interface Live {
  session: MediaSession;
  /** What the device sends: its video, its sound, or both. */
  stream: MediaStream;
  /** Silences one's own microphone (a call), or lets it be heard again. */
  mute(muted: boolean): void;
  /** Ends it, here and on Nestor; `leaving` when the page closes. */
  close(leaving?: boolean): void;
}

/** The servers Nestor gives, as the browser takes them: a STUN server has no credentials. */
function iceServers({ servers }: MediaIce): RTCIceServer[] {
  return servers.map(({ urls, username, credential }) => ({
    urls,
    username: username ?? undefined,
    credential: credential ?? undefined,
  }));
}

function gathered(peer: RTCPeerConnection): Promise<void> {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      peer.removeEventListener("icegatheringstatechange", check);
      resolve();
    };
    const check = () => {
      if (peer.iceGatheringState === "complete") done();
    };
    const timer = setTimeout(done, GATHERING_MS);
    peer.addEventListener("icegatheringstatechange", check);
  });
}

/**
 * Watches `device` (`view`) or calls through it (`call`, with its video when `video`). `onEnd` hears the connection
 * end on its own: `ended` once it was up (the device left, Nestor ended it), `unreachable` when it never came up.
 */
export async function connect(
  device: string,
  purpose: MediaPurpose,
  { video, onEnd }: { video: boolean; onEnd: (ending: Ending) => void },
): Promise<Live> {
  if (typeof RTCPeerConnection === "undefined") throw new Unsupported();
  const servers = api.mediaIce(); // asked while the microphone opens
  servers.catch(() => undefined); // awaited below, or dropped with the microphone's refusal
  // a call cancels the echo: the room hears itself otherwise
  const mic =
    purpose === "call"
      ? await openMicrophoneStream({ echoCancellation: true, noiseSuppression: true, autoGainControl: true })
      : null;
  const stopMic = () => {
    for (const track of mic?.getTracks() ?? []) track.stop();
  };
  let ice: MediaIce;
  let peer: RTCPeerConnection;
  try {
    ice = await servers;
    peer = new RTCPeerConnection({ iceServers: iceServers(ice) });
  } catch (error) {
    stopMic();
    throw error;
  }
  let deadline: ReturnType<typeof setTimeout> | undefined;
  const release = () => {
    clearTimeout(deadline);
    peer.close();
    stopMic();
  };
  const stream = new MediaStream();
  peer.addEventListener("track", (event) => stream.addTrack(event.track));
  if (video) peer.addTransceiver("video", { direction: "recvonly" });
  for (const track of mic?.getAudioTracks() ?? []) {
    peer.addTransceiver(track, { direction: "sendrecv", streams: [mic as MediaStream] });
  }
  let session: MediaSession;
  try {
    await peer.setLocalDescription(await peer.createOffer());
    await gathered(peer);
    session = await api.openMediaSession(device, purpose, peer.localDescription?.sdp ?? "");
  } catch (error) {
    release();
    throw error;
  }
  let open = true;
  const close = (leaving = false) => {
    if (!open) return;
    open = false;
    release();
    void api.closeMediaSession(session.session_id, leaving).catch(() => undefined); // it ends at its limit anyway
  };
  let up = false;
  const end = (ending: Ending) => {
    if (!open) return;
    close();
    onEnd(ending);
  };
  peer.addEventListener("connectionstatechange", () => {
    if (peer.connectionState === "connected") {
      up = true;
      clearTimeout(deadline);
    } else if (peer.connectionState === "failed" || peer.connectionState === "closed") {
      end(up ? "ended" : "unreachable");
    }
  });
  deadline = setTimeout(() => end("unreachable"), ice.establish_s * 1000);
  try {
    await peer.setRemoteDescription({ type: session.type as RTCSdpType, sdp: session.sdp });
  } catch (error) {
    close();
    throw error;
  }
  return {
    session,
    stream,
    mute: (muted) => {
      for (const track of mic?.getAudioTracks() ?? []) track.enabled = !muted;
    },
    close,
  };
}
