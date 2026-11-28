"""Tier 1 codec: Opus over PyAV (contract sections 2 and 3).

Audio is PCM s16le, mono, 24 kHz, 20 ms packets (480 samples). Opus runs at 6 kbps (`BITRATE`,
the floor that admission reserves, the default everywhere) or, in a gateway started with an
optional wide rate, e.g. 12 kbps (`WIDE_BITRATE`, contract 8.4). One contract frame payload is
3 packets (60 ms), each prefixed by its length as one unsigned byte. The decoder reads the rate
from each packet, so it needs no setting.
"""

from __future__ import annotations

import av
import numpy as np

SAMPLE_RATE = 24_000
PACKET_SAMPLES = 480  # 20 ms
PACKET_BYTES_PCM = PACKET_SAMPLES * 2
PACKETS_PER_FRAME = 3
BITRATE = 6_000  # tier-1 floor (contract 3)
WIDE_BITRATE = 12_000  # the usual optional wide rate (gateway, contract 8.4; off by default)


def pack_frame(packets: list[bytes]) -> bytes:
    """Pack Opus packets into one contract frame payload: u8 length + packet, repeated."""
    out = bytearray()
    for packet in packets:
        if len(packet) > 255:
            raise ValueError(f"opus packet too long for a u8 prefix: {len(packet)}")
        out.append(len(packet))
        out += packet
    return bytes(out)


def unpack_frame(payload: bytes) -> list[bytes]:
    """Inverse of `pack_frame`."""
    packets: list[bytes] = []
    pos = 0
    while pos < len(payload):
        size = payload[pos]
        pos += 1
        if pos + size > len(payload):
            raise ValueError("truncated opus frame payload")
        packets.append(payload[pos : pos + size])
        pos += size
    return packets


class OpusEncoder:
    """Buffers PCM of any length and emits completed 20 ms Opus packets.

    The rate is fixed for the encoder's life (libopus via PyAV ignores a change after opening);
    a new rate takes a new encoder.
    """

    def __init__(self, bitrate: int = BITRATE) -> None:
        self.bitrate = bitrate
        ctx = av.CodecContext.create("libopus", "w")
        ctx.sample_rate = SAMPLE_RATE
        ctx.layout = "mono"
        ctx.format = "s16"
        ctx.bit_rate = bitrate
        ctx.options = {"application": "voip", "frame_duration": "20"}
        ctx.open()
        self._ctx = ctx
        self._buf = bytearray()
        self._pts = 0
        self._pending: list[bytes] = []

    def encode(self, pcm: bytes) -> list[bytes]:
        """Feed PCM s16le mono 24 kHz; return the packets completed by this call."""
        self._buf += pcm
        packets: list[bytes] = []
        while len(self._buf) >= PACKET_BYTES_PCM:
            chunk = np.frombuffer(bytes(self._buf[:PACKET_BYTES_PCM]), dtype=np.int16)
            del self._buf[:PACKET_BYTES_PCM]
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = SAMPLE_RATE
            frame.pts = self._pts
            self._pts += PACKET_SAMPLES
            packets.extend(bytes(p) for p in self._ctx.encode(frame))
        return packets

    def encode_frames(self, pcm: bytes) -> list[bytes]:
        """Like `encode`, but groups packets into contract frame payloads (3 packets each).

        Packets that do not yet fill a frame are held back until the next call.
        """
        self._pending.extend(self.encode(pcm))
        frames: list[bytes] = []
        while len(self._pending) >= PACKETS_PER_FRAME:
            frames.append(pack_frame(self._pending[:PACKETS_PER_FRAME]))
            del self._pending[:PACKETS_PER_FRAME]
        return frames


class OpusDecoder:
    """Decodes one Opus packet (or one contract frame) to PCM s16le mono 24 kHz."""

    def __init__(self) -> None:
        ctx = av.CodecContext.create("libopus", "r")
        ctx.sample_rate = SAMPLE_RATE
        ctx.layout = "mono"
        ctx.open()
        self._ctx = ctx
        # PyAV's libopus decoder always outputs 48 kHz, so resample back to 24 kHz here. The
        # resampler is stateful: its filter delay (~16 samples) makes the first packet slightly
        # short, so per-packet output is 480 samples only on average.
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)

    def decode(self, packet: bytes) -> bytes:
        out = bytearray()
        for frame in self._ctx.decode(av.Packet(packet)):
            for res in self._resampler.resample(frame):
                out += res.to_ndarray().astype(np.int16).tobytes()
        return bytes(out)

    def decode_frame(self, payload: bytes) -> bytes:
        return b"".join(self.decode(p) for p in unpack_frame(payload))
