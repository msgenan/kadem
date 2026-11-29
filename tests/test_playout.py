from collections.abc import Callable

import numpy as np
import pytest

from kadem.gateway.leg import FRAME_BYTES
from kadem.gateway.playout import COMFORT_DB, Frame, Playout, Reorder, comfort_db_from_env


def audio(seq: int) -> Frame:
    return Frame(seq=seq, kind="audio", tier=1, t_send_ms=seq * 60, payload=b"")


def text(seq: int) -> Frame:
    return Frame(seq=seq, kind="utterance", tier=1, t_send_ms=seq * 60, payload=b"")


def seqs(frames: list[Frame]) -> list[int]:
    return [f.seq for f in frames]


def tone(seconds: float, value: int = 1000) -> bytes:
    return np.full(round(seconds * 8000), value, dtype="<i2").tobytes()


# --- Reorder ---------------------------------------------------------------------------------


def test_in_order_frames_pass_straight_through() -> None:
    r = Reorder()
    assert [seqs(r.push(audio(s), 0.0)) for s in (5, 6, 7)] == [[5], [6], [7]]
    assert r.lost == r.late == 0


def test_reordered_frames_come_out_in_seq_order() -> None:
    r = Reorder(wait_s=0.08)
    assert seqs(r.push(audio(1), 0.0)) == [1]
    assert seqs(r.push(audio(3), 0.01)) == []  # waits for 2
    assert seqs(r.push(audio(4), 0.02)) == []
    assert seqs(r.push(audio(2), 0.03)) == [2, 3, 4]
    assert r.lost == 0


def test_gap_is_skipped_after_the_wait_and_the_late_frame_dropped() -> None:
    r = Reorder(wait_s=0.08)
    r.push(audio(1), 0.0)
    assert seqs(r.push(audio(3), 0.0)) == []
    assert seqs(r.pop(0.05)) == []
    assert seqs(r.pop(0.08)) == [3]
    assert r.lost == 1
    assert r.push(audio(2), 0.1) == []  # too late: the decoders have moved past it
    assert r.push(audio(3), 0.1) == []  # duplicate
    assert r.late == 2


def test_depth_is_bounded() -> None:
    r = Reorder(wait_s=10.0, max_frames=3)
    r.push(audio(0), 0.0)
    for s in (2, 3, 4):
        assert r.push(audio(s), 0.0) == []
    assert seqs(r.push(audio(5), 0.0)) == [2, 3, 4, 5]  # held more than 3: give up on 1
    assert r.lost == 1


def test_text_frames_never_wait_and_audio_does_not_wait_for_them() -> None:
    r = Reorder(wait_s=0.08)
    r.push(audio(1), 0.0)
    assert seqs(r.push(text(3), 0.0)) == [3]  # out of order, released at once
    assert seqs(r.push(audio(2), 0.0)) == [2]
    assert seqs(r.push(audio(4), 0.0)) == [4]  # 3 was text, already through
    assert seqs(r.push(text(0), 0.0)) == [0]  # text is never late
    assert r.lost == r.late == 0


# --- Playout ---------------------------------------------------------------------------------


def test_underrun_plays_silence_of_one_frame() -> None:
    p = Playout(comfort_db=None)
    assert p.pull(0.0) == (bytes(FRAME_BYTES), False)


def _noise(p: Playout, n: int = 250) -> np.ndarray:
    return np.frombuffer(b"".join(p.pull(0.0)[0] for _ in range(n)), "<i2").astype(float)


def _band_db(x: np.ndarray, lo: float, hi: float) -> float:
    """Power of `x` between `lo` and `hi` Hz (8 kHz rate), in dB relative to full scale."""
    spec = np.abs(np.fft.rfft(x)) ** 2 / len(x) ** 2 * 2
    f = np.fft.rfftfreq(len(x), 1 / 8000)
    return float(10 * np.log10(spec[(f >= lo) & (f < hi)].sum() / 32768**2))


def test_comfort_noise_is_soft_but_not_silent() -> None:
    x = _noise(Playout(seed=1))  # default COMFORT_DB = -70
    rms_db = 20 * np.log10(np.sqrt(np.mean(x**2)) / 32768)
    assert -73 < rms_db < -67


def test_comfort_noise_treble_is_cut() -> None:
    """2-4 kHz carries at least 10 dB less than the old flat -62 dBFS white noise (#195)."""
    p = Playout(seed=1)
    old = np.random.default_rng(1).normal(0.0, 10 ** (-62 / 20) * 32768, 250 * FRAME_BYTES // 2)
    x = _noise(p)
    assert _band_db(x, 2000, 4000) <= _band_db(old, 2000, 4000) - 10
    assert _band_db(x, 2000, 4000) <= _band_db(x, 0, 1000) - 6  # slopes down like a real line


def test_comfort_level_from_env() -> None:
    assert comfort_db_from_env({}) == COMFORT_DB == -70.0
    assert comfort_db_from_env({"KADEM_COMFORT_DB": "-62"}) == -62.0
    assert comfort_db_from_env({"KADEM_COMFORT_DB": " OFF "}) is None
    with pytest.raises(ValueError, match="KADEM_COMFORT_DB"):
        comfort_db_from_env({"KADEM_COMFORT_DB": "loud"})
    for bad in ("nan", "inf", "-inf", "6"):
        with pytest.raises(ValueError, match="KADEM_COMFORT_DB"):
            comfort_db_from_env({"KADEM_COMFORT_DB": bad})


def test_prebuffer_then_steady_frames_in_order() -> None:
    p = Playout(prebuffer_s=0.1, comfort_db=None)
    pcm = np.arange(480, dtype="<i2").tobytes()  # 60 ms
    p.add(pcm, 0.0)
    assert p.pull(0.05)[0] == bytes(FRAME_BYTES)  # still prebuffering
    out = [p.pull(0.1 + i * 0.02)[0] for i in range(3)]
    assert all(len(f) == FRAME_BYTES for f in out)
    assert b"".join(out) == pcm
    assert p.pull(0.2)[0] == bytes(FRAME_BYTES) and p.underruns == 1
    p.add(pcm, 0.2)  # next talk spurt prebuffers again
    assert p.pull(0.22)[0] == bytes(FRAME_BYTES)
    assert p.pull(0.31)[0] == pcm[:FRAME_BYTES]


def test_partial_last_frame_is_padded() -> None:
    p = Playout(prebuffer_s=0.0, comfort_db=None)
    p.add(tone(0.03), 0.0)
    assert p.pull(0.0)[0] == tone(0.02)
    assert p.pull(0.02)[0] == tone(0.01) + bytes(160)
    assert not p.playing


def test_audio_depth_is_bounded_from_the_front() -> None:
    p = Playout(prebuffer_s=0.0, max_audio_s=0.2, comfort_db=None)
    p.add(tone(0.5, 1), 0.0)
    p.add(tone(0.1, 2), 0.0)
    assert p.queued_s == 0.2
    assert p.dropped_bytes == round(0.4 * 8000) * 2
    assert p.pull(0.0)[0] == tone(0.02, 1)  # the newest 200 ms stay: 100 ms of each
    for _ in range(4):
        p.pull(0.0)
    assert p.pull(0.0)[0] == tone(0.02, 2)


def test_audio_after_queued_speech_waits_whole_and_does_not_cut_it() -> None:
    p = Playout(prebuffer_s=0.0, max_audio_s=0.2, max_s=30.0, comfort_db=None)
    p.add(tone(5.0, 1000), 0.0, speech=True)
    p.pull(0.0)  # TTS is playing
    for _ in range(20):  # 400 ms of tier 2 audio arrives while it plays (#206: none is dropped)
        p.add(tone(0.02, 2000), 0.0)
    assert p.queued_s == pytest.approx(5.38)
    assert p.dropped_bytes == 0
    for _ in range(249):
        assert p.pull(0.0) == (tone(0.02, 1000), True)
    for _ in range(20):
        assert p.pull(0.0) == (tone(0.02, 2000), False)


def run_line(p: Playout, ticks: int, frame: Callable[[int], bytes], every: int = 1) -> list[bytes]:
    """`ticks` of 20 ms: `frame(tick)` arrives every `every` ticks, one frame is pulled per tick."""
    out = []
    for tick in range(ticks):
        if tick % every == 0:
            p.add(frame(tick), tick * 0.02)
        out.append(p.pull(tick * 0.02)[0])
    return out


def test_audio_backlog_behind_speech_is_kept_then_drains_in_tier2_pauses() -> None:
    # #206: a 2 s read-out plays while the far side's tier 2 audio arrives in 320 ms Mimi frames;
    # its sender's VAD sends nothing in pauses.
    p = Playout(prebuffer_s=0.0, max_audio_s=0.8, max_s=30.0, comfort_db=None)
    p.add(tone(2.0, 1000), 0.0, speech=True)
    run_line(p, 250, lambda _: tone(0.32, 2000), every=16)  # 5 s of real time
    assert p.dropped_bytes == 0  # the backlog is not dropped when the read-out ends
    assert p.queued_s > 1.5  # it plays about 2 s late until the far side pauses
    while p.playing:  # the far side pauses: the queue drains
        p.pull(0.0)
    p.add(tone(1.0, 3000), 0.0)  # the bound is back to 0.8 s
    assert p.dropped_bytes == round(0.2 * 8000) * 2


def test_audio_backlog_behind_speech_drains_in_tier1_pauses() -> None:
    # Tier 1 sends a 20 ms frame through pauses too: 1 s of speech, then 1 s of quiet, repeated.
    p = Playout(prebuffer_s=0.0, max_audio_s=0.8, max_s=30.0, comfort_db=None)
    p.add(tone(3.0, 1000), 0.0, speech=True)
    out = run_line(p, 600, lambda t: tone(0.02, 2000 if t % 100 < 50 else 1))  # 12 s
    assert p.dropped_bytes == 0
    assert p.queued_s <= 0.8  # back under the bound: the pauses took the 3 s of delay
    assert out.count(tone(0.02, 2000)) + p.queued_s / 0.02 >= 300  # no speech frame was skipped
    assert p.skipped_bytes > 0


def test_audio_backlog_behind_speech_is_capped() -> None:
    # #206: at most `MAX_BACKLOG_S` (2.5 s) of backlog; audio past it and the 0.8 s bound goes,
    # oldest first, as before. Here 5.12 s of tier 2 audio queues behind a 1 s read-out.
    p = Playout(prebuffer_s=0.0, max_audio_s=0.8, max_s=30.0, comfort_db=None)
    p.add(tone(1.0, 1000), 0.0, speech=True)
    for i in range(16):
        p.add(tone(0.32, 2000 + i), 0.0)
    assert p.dropped_bytes == 0  # nothing is cut while the read-out is queued
    for _ in range(50):
        assert p.pull(0.0)[1] is True
    p.add(tone(0.32, 2016), 0.0)  # the next frame after the read-out: the bound applies
    assert p.queued_s == pytest.approx(0.8 + 2.5)
    assert p.dropped_bytes == round((5.12 + 0.32 - 3.3) * 8000) * 2
    assert p.pull(0.0) == (tone(0.02, 2006), False)  # frames 0-5 and part of 6 went


def test_audio_backlog_under_the_cap_is_not_dropped() -> None:
    p = Playout(prebuffer_s=0.0, max_audio_s=0.8, max_s=30.0, comfort_db=None)
    p.add(tone(1.0, 1000), 0.0, speech=True)
    for _ in range(10):  # 3.2 s behind the read-out: 0.8 + 2.4 s, just under the cap
        p.add(tone(0.32, 2000), 0.0)
    for _ in range(50):
        p.pull(0.0)
    p.add(tone(0.02, 2000), 0.0)
    assert p.dropped_bytes == 0
    assert p.queued_s == pytest.approx(3.22)


def test_quiet_audio_is_not_skipped_without_a_backlog() -> None:
    p = Playout(prebuffer_s=0.0, max_audio_s=0.8, comfort_db=None)
    out = run_line(p, 100, lambda _: tone(0.02, 0))
    assert p.skipped_bytes == 0
    assert out.count(tone(0.02, 0)) == 100


def test_audio_behind_held_speech_is_kept_and_plays_after_it() -> None:
    # #206 with #201: the read-out waits while the near side speaks; the far side's audio behind it
    p = Playout(prebuffer_s=0.0, max_audio_s=0.8, max_s=30.0, comfort_db=None)
    p.add(tone(1.0, 1000), 0.0, speech=True)
    for tick in range(150):  # 3 s held, tier 2 audio arriving in 320 ms frames
        if tick % 16 == 0:
            p.add(tone(0.32, 2000), tick * 0.02)
        assert p.pull(tick * 0.02, hold_speech=True)[1] is False
    assert p.dropped_bytes == 0
    for _ in range(50):
        assert p.pull(3.0)[1] is True
    assert p.pull(3.0) == (tone(0.02, 2000), False)


def test_audio_bound_trims_a_half_played_chunk() -> None:
    p = Playout(prebuffer_s=0.0, max_audio_s=0.2, comfort_db=None)
    p.add(tone(0.1, 1), 0.0)
    p.pull(0.0)  # 20 ms of the first chunk played, 80 ms left
    p.add(tone(0.2, 3), 0.0)  # audio is now 0.28 s: the oldest 80 ms go
    assert p.queued_s == pytest.approx(0.2)
    assert p.dropped_bytes == round(0.08 * 8000) * 2
    for _ in range(10):
        assert p.pull(0.0) == (tone(0.02, 3), False)
    assert p.queued_s == 0.0


def test_speech_is_marked_and_bounded_by_max_s_only() -> None:
    p = Playout(prebuffer_s=0.0, max_audio_s=0.2, max_s=5.0, comfort_db=None)
    p.add(tone(2.0), 0.0, speech=True)
    assert p.queued_s == 2.0
    assert p.pull(0.0) == (tone(0.02), True)
    p.clear()
    p.add(tone(0.02), 0.0)
    assert p.pull(0.0) == (tone(0.02), False)


# --- #144 defaults ---------------------------------------------------------------------------


def test_speech_waits_while_held_then_plays_whole() -> None:  # #201
    p = Playout(prebuffer_s=0.0, comfort_db=None)
    p.add(tone(0.1, 500), 0.0, speech=True)
    for i in range(5):  # the near side speaks: the far side's TTS does not start
        assert p.pull(0.02 * i, hold_speech=True) == (bytes(FRAME_BYTES), False)
    assert p.queued_s == pytest.approx(0.1) and p.underruns == 0
    out = [p.pull(0.1 + 0.02 * i) for i in range(5)]
    assert all(speech for _, speech in out)
    assert np.all(np.frombuffer(b"".join(pcm for pcm, _ in out), "<i2") == 500)


def test_started_speech_is_not_paused_by_a_hold() -> None:  # #201
    p = Playout(prebuffer_s=0.0, comfort_db=None)
    p.add(tone(0.1, 500), 0.0, speech=True)
    assert p.pull(0.0)[1]
    assert all(p.pull(0.02 * i, hold_speech=True)[1] for i in range(1, 5))
    assert p.queued_s == 0


def test_audio_before_held_speech_plays_and_stops_at_its_start() -> None:  # #201
    p = Playout(prebuffer_s=0.0, comfort_db=None)
    p.add(tone(0.03, 1000), 0.0)
    p.add(tone(0.1, 500), 0.0, speech=True)
    a, sa = p.pull(0.0, hold_speech=True)
    b, sb = p.pull(0.02, hold_speech=True)
    assert not sa and not sb and p.underruns == 0
    assert np.all(np.frombuffer(a, "<i2") == 1000)
    assert np.all(np.frombuffer(b, "<i2")[:80] == 1000) and not np.any(np.frombuffer(b, "<i2")[80:])
    assert p.queued_s == pytest.approx(0.1)
    assert p.pull(0.04) == (tone(0.02, 500), True)


def test_held_speech_plays_after_max_hold() -> None:  # #201: a stuck near side does not mute it
    p = Playout(prebuffer_s=0.0, comfort_db=None, max_hold_s=0.09)
    p.add(tone(0.1, 500), 0.0, speech=True)
    assert [p.pull(0.02 * i, hold_speech=True)[1] for i in range(8)] == [False] * 5 + [True] * 3


def test_default_reorder_recovers_a_swap_inside_40ms_and_skips_a_gap_after_it() -> None:
    r = Reorder()  # REORDER_S = 40 ms (#144)
    r.push(audio(1), 0.0)
    assert seqs(r.push(audio(3), 0.0)) == []
    assert seqs(r.push(audio(2), 0.039)) == [2, 3]  # overtaken, still in time
    assert r.lost == 0
    assert seqs(r.push(audio(5), 0.1)) == []
    assert seqs(r.pop(0.139)) == []
    assert seqs(r.pop(0.14)) == [5]  # 4 never came: skipped after 40 ms
    assert r.lost == 1


def test_default_prebuffer_absorbs_tier1_jitter_below_60ms() -> None:
    """60 ms Opus frames, every other one 50 ms late, played at 20 ms: no gap inside the spurt.

    A 40 ms prebuffer (or less) runs dry on the first late frame.
    """
    p = Playout(comfort_db=None)  # PREBUFFER_S = 60 ms (#144)
    n = 50
    pcm = [tone(0.06, value=i + 1) for i in range(n)]
    arrivals = [(i * 0.06 + 0.05 * (i % 2), i) for i in range(n)]
    out: list[bytes] = []
    t, k = 0.0, 0
    while t < n * 0.06 + 0.2:
        while k < n and arrivals[k][0] <= t:
            p.add(pcm[arrivals[k][1]], arrivals[k][0])
            k += 1
        out.append(p.pull(t)[0])
        t = round(t + 0.02, 6)
    played = [f for f in out if f != bytes(FRAME_BYTES)]
    assert b"".join(played) == b"".join(pcm)  # every frame, in order
    assert p.underruns == 1  # only the end of the spurt


# --- Tier 1 queue target (k1 jitter, 29 Nov) --------------------------------------------------


def _tier1_line(p: Playout, seconds: float, frame: Callable[[int], bytes]) -> list[bytes]:
    """Tier 1 on a steady link: a 60 ms Opus frame (`frame(i)`) every 60 ms, one pull per 20 ms."""
    out = []
    for tick in range(round(seconds / 0.02)):
        if tick % 3 == 0:
            p.add(frame(tick // 3), tick * 0.02, steady=True)
        out.append(p.pull(tick * 0.02)[0])
    return out


def test_tier1_queue_left_deep_drains_to_the_target_in_pauses() -> None:
    # The queue a step back to tier 1 leaves (0.76 s, #209's dry runs) stayed to the end of the
    # call: tier 1 sends through pauses, so it never runs dry. Speech 1 s / quiet 1 s after it.
    p = Playout(comfort_db=None)
    p.add(tone(0.6, 3000), 0.0)  # + the frames that arrive in the prebuffer: ~0.76 s queued
    speech = tone(0.06, 2000)
    out = _tier1_line(p, 12.0, lambda i: speech if i % 34 < 17 else tone(0.06, 1))
    assert p.queued_s <= p.target_s + 0.06 + 1e-9  # down from 0.76 s: ~0.56 s less delay
    assert p.dropped_bytes == 0
    heard = sum(f == tone(0.02, 2000) for f in out) + p.queued_s / 0.02
    assert heard >= 0.06 / 0.02 * sum(i % 34 < 17 for i in range(200)) - 1  # no speech skipped
    assert p.underruns == 0


def test_tier1_queue_is_kept_while_speech_goes_on() -> None:
    p = Playout(comfort_db=None)
    p.add(tone(0.76, 3000), 0.0)
    _tier1_line(p, 6.0, lambda i: tone(0.06, 2000))  # no pause: nothing may be skipped
    assert p.skipped_bytes == 0
    assert p.queued_s >= 0.7


def test_tier2_audio_is_not_drained_to_the_target() -> None:
    # Not `steady`: tier 2's VAD-gated 0.32 s frames keep #206's rule (only a backlog drains).
    p = Playout(prebuffer_s=0.0, comfort_db=None)
    p.add(tone(0.76, 3000), 0.0)
    run_line(p, 300, lambda t: tone(0.32, 1), every=16)
    assert p.skipped_bytes == 0


def test_default_prebuffer_absorbs_wifi_jitter_up_to_110ms() -> None:
    """60 ms Opus frames, one in five 110 ms late (the Mac's Wi-Fi to the server, p99 ~110 ms).

    The old 60 ms prebuffer runs dry on each late frame; the default 140 ms does not.
    """

    def gaps(p: Playout) -> int:
        n = 60
        pcm = [tone(0.06, value=i + 1) for i in range(n)]
        arrivals, last = [], 0.0  # TCP: a late frame holds the ones behind it
        for i in range(n):
            last = max(last, i * 0.06 + (0.11 if i % 5 == 2 else 0.0))
            arrivals.append((last, i))
        t, k = 0.0, 0
        while t < n * 0.06 + 0.4:
            while k < n and arrivals[k][0] <= t + 1e-9:
                p.add(pcm[arrivals[k][1]], arrivals[k][0], steady=True)
                k += 1
            p.pull(t)
            t = round(t + 0.02, 6)
        return p.underruns - 1  # the end of the stream is one

    assert gaps(Playout(comfort_db=None)) == 0
    assert gaps(Playout(prebuffer_s=0.06, comfort_db=None)) > 0


def test_tier1_line_noise_above_the_quiet_floor_is_never_skipped() -> None:
    # A real line whose noise floor sits above QUIET_DB (-35 dBFS vs -45): no frame counts as a
    # pause, so nothing drains. The queue keeps main's depth: no gain, but no loss and no underrun.
    p = Playout(comfort_db=None)
    p.add(tone(0.6, 3000), 0.0)
    floor = tone(0.06, round(10 ** (-35 / 20) * 32768))
    _tier1_line(p, 6.0, lambda i: tone(0.06, 2000) if i % 34 < 17 else floor)
    assert p.skipped_bytes == 0
    assert p.dropped_bytes == 0
    assert p.underruns == 0
    assert p.queued_s >= 0.6


def test_tier1_short_gaps_inside_speech_are_never_skipped() -> None:
    # 60 ms gaps between words (3 quiet 20 ms frames, under QUIET_KEEP) stay even in a deep queue.
    p = Playout(comfort_db=None)
    p.add(tone(0.6, 3000), 0.0)
    _tier1_line(p, 6.0, lambda i: tone(0.06, 2000) if i % 3 else tone(0.06, 1))
    assert p.skipped_bytes == 0
    assert p.queued_s >= 0.6
