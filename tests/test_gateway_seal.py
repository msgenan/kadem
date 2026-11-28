import io
import logging

import pytest

from kadem.gateway import logsafe
from kadem.gateway.seal import (
    KEY_ENV,
    TAG_BYTES,
    LegSeal,
    SealError,
    master_key_from_env,
    nonce,
    pair_key,
    split_call_id,
    startup_key,
)

MASTER = bytes(range(32))
OTHER = bytes(range(1, 33))


def test_round_trip_adds_only_the_tag():
    tx, rx = LegSeal(MASTER, "a-153402-a-b"), LegSeal(MASTER, "a-153402-a-b")
    payload = b"\x01\x02anlam packet"
    sealed = tx.seal(1, payload, tier=3, kind="utterance")
    assert len(sealed) == len(payload) + TAG_BYTES
    assert payload not in sealed
    assert rx.open(1, sealed, tier=3, kind="utterance") == payload


@pytest.mark.parametrize(
    ("seq", "tier", "kind", "call_id", "master"),
    [
        (2, 3, "utterance", "a-153402-a-b", MASTER),  # wrong seq (nonce)
        (1, 2, "utterance", "a-153402-a-b", MASTER),  # tier changed
        (1, 3, "audio", "a-153402-a-b", MASTER),  # kind changed
        (1, 3, "utterance", "a-153402-b-a", MASTER),  # other direction of the pair
        (1, 3, "utterance", "a-153403-a-b", MASTER),  # other pair
        (1, 3, "utterance", "a-153402-a-b", OTHER),  # other master key
    ],
)
def test_open_fails_on_any_mismatch(seq, tier, kind, call_id, master):
    sealed = LegSeal(MASTER, "a-153402-a-b").seal(1, b"hello", tier=3, kind="utterance")
    with pytest.raises(SealError):
        LegSeal(master, call_id).open(seq, sealed, tier=tier, kind=kind)


def test_tampered_bytes_fail():
    sealed = bytearray(LegSeal(MASTER, "p-b-a").seal(5, b"hello", tier=1, kind="audio"))
    sealed[0] ^= 1
    with pytest.raises(SealError):
        LegSeal(MASTER, "p-b-a").open(5, bytes(sealed), tier=1, kind="audio")


def test_seal_refuses_a_reused_or_older_seq():
    tx = LegSeal(MASTER, "p-a-b")
    tx.seal(3, b"x", tier=1, kind="audio")
    for seq in (3, 2):
        with pytest.raises(ValueError):
            tx.seal(seq, b"y", tier=1, kind="audio")


def test_out_of_order_open_works():
    tx, rx = LegSeal(MASTER, "p-a-b"), LegSeal(MASTER, "p-a-b")
    sealed = [tx.seal(seq, bytes([seq]), tier=2, kind="audio") for seq in (1, 2, 3)]
    assert rx.open(3, sealed[2], tier=2, kind="audio") == b"\x03"
    assert rx.open(1, sealed[0], tier=2, kind="audio") == b"\x01"


def test_nonce_layout():
    assert nonce("a-b", 1) == bytes([1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1])
    assert nonce("b-a", 258)[0] == 2 and nonce("b-a", 258)[-2:] == b"\x01\x02"
    assert nonce("a-b", 7) != nonce("b-a", 7)
    with pytest.raises(ValueError):
        nonce("a-c", 1)
    with pytest.raises(ValueError):
        nonce("a-b", -1)


def test_pair_keys_differ_and_are_stable():
    assert pair_key(MASTER, "a-1") == pair_key(MASTER, "a-1")
    assert pair_key(MASTER, "a-1") != pair_key(MASTER, "a-2")
    assert pair_key(MASTER, "a-1") != pair_key(OTHER, "a-1")
    assert len(pair_key(MASTER, "a-1")) == 32


def test_split_call_id():
    assert split_call_id("a-153402-a-b") == ("a-153402", "a-b")
    assert split_call_id("a-153402-b-a") == ("a-153402", "b-a")
    for bad in ("a-153402", "a-b", "mac-1"):
        with pytest.raises(ValueError):
            split_call_id(bad)


def test_master_key_from_env():
    assert master_key_from_env({}) is None
    assert master_key_from_env({KEY_ENV: "  "}) is None
    assert master_key_from_env({KEY_ENV: MASTER.hex()}) == MASTER
    secret = "zz" * 32
    for bad in (secret, MASTER.hex()[:-2]):
        with pytest.raises(ValueError) as err:
            master_key_from_env({KEY_ENV: bad})
        assert bad not in str(err.value)


def test_mask_number_and_tag():
    assert logsafe.mask_number("+90 532 111 22 53") == "**53"
    assert logsafe.mask_number("7") == "**"
    tag = logsafe.number_tag("+90 532 111 22 53", MASTER)
    assert tag == logsafe.number_tag("905321112253", MASTER)
    assert tag != logsafe.number_tag("905321112254", MASTER)
    assert tag != logsafe.number_tag("905321112253", OTHER)
    assert len(tag) == 8


def test_describe_text_and_audio():
    assert logsafe.describe_text("yangın var") == "10 chars"
    assert logsafe.describe_audio(b"\x00" * 320) == "0.02 s"


def test_number_filter_masks_numbers_in_records(caplog):
    logger = logging.getLogger("kadem.test.logsafe")
    logger.addFilter(logsafe.NumberFilter())
    try:
        with caplog.at_level(logging.INFO, logger=logger.name):
            logger.info("call from %s on pair %s", "+90 532 111 22 53", "a-153402")
            logger.info("leg %s: tier %d", "a-153402-a-b", 2)
    finally:
        logger.filters.clear()
    assert caplog.messages == ["call from **53 on pair a-153402", "leg a-153402-a-b: tier 2"]


def test_number_filter_on_a_handler_covers_children_tracebacks_and_bad_formats():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(logsafe.NumberFilter())
    parent = logging.getLogger("kadem.test.logsafe2")
    parent.addHandler(handler)
    parent.propagate = False
    try:
        logging.getLogger("kadem.test.logsafe2.child").warning("from %s", "05321112253")
        try:
            raise ValueError("dial 05321112253 failed")
        except ValueError:
            parent.exception("leg failed")
        logging.raiseExceptions = False
        parent.warning("bad %d", "not a number")  # must not raise into the caller
    finally:
        logging.raiseExceptions = True
        parent.removeHandler(handler)
    text = stream.getvalue()
    assert "05321112253" not in text
    assert "from **53" in text and "ValueError: dial **53 failed" in text


def test_number_filter_leaves_random_suffix_pair_ids_alone():
    """Pair ids are `<name>-<HHMMSS>-<8 hex>` (#117); a suffix starting with digits is no number."""
    for call_id in ("a-153402-7f3c9a1e-a-b", "a-153402-71234567-b-a", "gw-a: a-235959-0a1b2c3d"):
        assert logsafe._mask_all(call_id) == call_id
    assert logsafe._mask_all("leg a-153402-7f3c9a1e-a-b from +90 532 111 22 53") == (
        "leg a-153402-7f3c9a1e-a-b from **53"
    )
    assert logsafe._mask_all("dial:05321112253, tel 0532-111-22-53") == "dial:**53, tel **53"


def test_install_puts_one_filter_on_each_handler():
    stream = io.StringIO()
    top = logging.getLogger("kadem.test.install")  # stands in for the root logger
    handler = logging.StreamHandler(stream)
    top.addHandler(handler)
    top.propagate = False
    try:
        logsafe.install(top)
        logsafe.install(top)  # twice is harmless
        assert sum(isinstance(f, logsafe.NumberFilter) for f in handler.filters) == 1
        logging.getLogger("kadem.test.install.sender").warning("caller %s", "05321112253")
    finally:
        top.removeHandler(handler)
    assert stream.getvalue() == "caller **53\n"


def test_startup_key_warns_once_when_unset(caplog):
    with caplog.at_level(logging.WARNING, logger="kadem.gateway.seal"):
        assert startup_key({}) is None
        assert startup_key({KEY_ENV: MASTER.hex()}) == MASTER
    assert [r.getMessage() for r in caplog.records] == [
        f"{KEY_ENV} is not set: frames cross the relay unsealed"
    ]


def test_number_filter_still_masks_numbers_glued_to_a_word_or_dash():
    """Skipping pair ids opens no gap: a number right after a letter, `_` or `-` is masked."""
    for text in ("dial-05321112253", "TR05321112253", "id_05321112253", "num-+905321112253"):
        assert "05321112253" not in logsafe._mask_all(text)
        assert logsafe._mask_all(text).endswith("**53")
