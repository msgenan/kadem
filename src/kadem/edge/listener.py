"""Temporary listener peer: `python -m kadem.edge.listener` (stands in for the center until #8).

Connects to the relay as peer `112`, decodes tier-1 audio of every incoming call and writes it to
`recordings/<call_id>.wav` when the call hangs up, so the caller path can be checked by ear.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

import numpy as np
import soundfile as sf

from kadem.codecs.opus import SAMPLE_RATE, OpusDecoder
from kadem.edge import relay_client as rc


def save_wav(path: Path, pcm: bytes) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.frombuffer(pcm, dtype=np.int16), SAMPLE_RATE, subtype="PCM_16")
    return len(pcm) / 2 / SAMPLE_RATE


async def listen(url: str, peer: str, link: str, out_dir: Path) -> None:
    client = await rc.RelayClient.connect(url, peer, link)
    print(f"listening as {peer!r} on link {link!r} at {rc.peer_endpoint(url)}", flush=True)
    calls: dict[str, tuple[OpusDecoder, bytearray]] = {}
    async for msg in client.messages():
        kind, call_id = msg.get("type"), str(msg.get("call_id"))
        if kind == "call_incoming":
            calls[call_id] = (OpusDecoder(), bytearray())
            print(f"call {call_id} from {msg.get('caller')} tier={msg.get('tier')}", flush=True)
        elif kind == "frame" and call_id in calls and msg.get("kind") == "audio":
            decoder, pcm = calls[call_id]
            if msg.get("tier") == 1:
                pcm += decoder.decode_frame(rc.frame_payload(msg))
        elif kind == "hangup" and call_id in calls:
            _, pcm = calls.pop(call_id)
            path = out_dir / f"{call_id}.wav"
            print(f"call {call_id} ended: {save_wav(path, bytes(pcm)):.1f} s -> {path}", flush=True)
    print("relay closed", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m kadem.edge.listener", description=__doc__)
    parser.add_argument("--peer", default="112")
    parser.add_argument("--link", default="main")
    parser.add_argument("--out", type=Path, default=Path("recordings"))
    args = parser.parse_args()
    asyncio.run(listen(rc.relay_url(), args.peer, args.link, args.out))


if __name__ == "__main__":
    main()
