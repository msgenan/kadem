import numpy as np

from kadem.codecs.opus import (
    BITRATE,
    PACKET_SAMPLES,
    SAMPLE_RATE,
    WIDE_BITRATE,
    OpusDecoder,
    OpusEncoder,
    TwoRateOpus,
    pack_frame,
    unpack_frame,
)


def speech_like(seconds: float = 1.0, seed: int = 0) -> bytes:
    rng = np.random.default_rng(seed)
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    voice = sum(np.sin(2 * np.pi * f * t) / k for k, f in enumerate((140, 280, 420, 700, 1200), 1))
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 3.5 * t)
    sig = 6000 * envelope * voice + 300 * rng.standard_normal(t.size)
    return np.clip(sig, -32768, 32767).astype(np.int16).tobytes()


def test_round_trip_length_and_bitrate() -> None:
    pcm = speech_like()
    enc, dec = OpusEncoder(), OpusDecoder()
    frames = enc.encode_frames(pcm)
    assert len(frames) == 16  # 50 packets -> 16 full frames of 3
    out = b"".join(dec.decode_frame(f) for f in frames)
    assert abs(len(out) - len(frames) * 3 * PACKET_SAMPLES * 2) <= PACKET_SAMPLES * 2
    payload_bytes = sum(len(f) for f in frames)
    kbps = payload_bytes * 8 / (len(frames) * 0.06) / 1000
    assert 4 <= kbps <= 8, kbps


def test_wide_rate_and_one_decoder_for_both_rates() -> None:
    # Contract 8.4: the gateway sends 16 kbps, then 6 kbps; the far side keeps its one decoder,
    # which reads the rate from each packet.
    pcm = speech_like()
    wide, floor = OpusEncoder(WIDE_BITRATE), OpusEncoder(BITRATE)
    assert (wide.bitrate, floor.bitrate) == (16_000, 6_000)
    a, b = wide.encode_frames(pcm), floor.encode_frames(pcm)
    kbps = sum(len(f) for f in a) * 8 / (len(a) * 0.06) / 1000
    assert 13 <= kbps <= 18, kbps
    assert sum(map(len, a)) > 2 * sum(map(len, b))
    dec = OpusDecoder()
    out = [dec.decode_frame(f) for f in a + b]
    expected = 3 * PACKET_SAMPLES * 2
    assert all(abs(len(x) - expected) <= PACKET_SAMPLES * 2 for x in out)


def test_decoded_audio_correlates_with_input() -> None:
    pcm = speech_like()
    enc, dec = OpusEncoder(), OpusDecoder()
    out = b"".join(dec.decode(p) for p in enc.encode(pcm))
    assert abs(len(out) - len(pcm)) <= PACKET_SAMPLES * 2
    a = np.frombuffer(pcm[: len(out)], dtype=np.int16).astype(float)
    b = np.frombuffer(out, dtype=np.int16).astype(float)
    n = min(a.size, b.size)
    # Opus has ~6.5 ms lookahead delay, so search small lags for the best alignment.
    best = max(np.corrcoef(a[: n - 400], b[lag : n - 400 + lag])[0, 1] for lag in range(0, 400, 4))
    assert best > 0.5, best


def test_pack_unpack_round_trip() -> None:
    packets = [b"\x01\x02\x03", b"", bytes(range(200))]
    assert unpack_frame(pack_frame(packets)) == packets


def test_buffering_across_odd_chunks() -> None:
    pcm = speech_like()
    whole = OpusEncoder().encode(pcm)
    enc = OpusEncoder()
    step = 333 * 2
    chunked: list[bytes] = []
    for i in range(0, len(pcm), step):
        chunked += enc.encode(pcm[i : i + step])
    assert len(chunked) == len(whole) == len(pcm) // (PACKET_SAMPLES * 2)
    assert chunked == whole


def test_every_rate_is_locked_to_the_phone_band() -> None:
    # #170: unlocked, 12 kbps codes wideband and 16 kbps SWB/CELT, a band the phone leg lacks.
    # TOC configs 0-3 are SILK narrowband (RFC 6716, 3.1).
    pcm = speech_like(2.0)
    for bps in (BITRATE, 12_000, 16_000):
        packets = OpusEncoder(bps).encode(pcm)
        assert packets and all(p[0] >> 3 < 4 for p in packets), bps


def test_two_rates_stay_warm_and_switch_at_any_frame() -> None:
    # #170: the floor encoder sees the same audio as the wide one, frame for frame, so a switch
    # inside speech gives exactly the floor stream from there on (no fresh encoder, no seam).
    pcm = speech_like(1.2)
    two, floor = TwoRateOpus(WIDE_BITRATE), OpusEncoder(BITRATE)
    assert two.bitrate == WIDE_BITRATE == 16_000
    half = 13_000 * 2  # not on a frame boundary (2880 bytes): a partial frame is pending
    a = two.encode_frames(pcm[:half])
    two.wide = False
    b = two.encode_frames(pcm[half:])
    ref = floor.encode_frames(pcm[:half]) + floor.encode_frames(pcm[half:])
    assert b == ref[len(a) :] and two.bitrate == BITRATE
    assert sum(map(len, a)) > 2 * sum(map(len, ref[: len(a)]))
