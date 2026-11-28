import hashlib
import zlib

import pytest

from kadem.codecs.anlam import (
    MAX_TEXT_BYTES,
    PRESET_DICT_V1,
    TEXT_DEFLATE,
    TEXT_UTF8,
    UNKNOWN,
    AnlamFields,
    Counts,
    Hazard,
    Location,
    Prosody,
    compress_text,
    decode,
    encode,
)

ANTAKYA = Location(lat_e5=3620250, lon_e5=3616130)

# About 10 s of speech (~26 words), the kind of utterance a caller under debris says.
TEN_SECONDS = (
    "Yardım edin, enkaz altındayız. Annem ve iki çocuğum mahsur kaldı, annem kanıyor. "
    "Adres Ürgen Paşa Mahallesi, Kurtuluş Caddesi, numara on dört, ikinci kat. "
    "Gaz kokusu var, lütfen çabuk gelin."
)


def test_intro_location_and_counts_only() -> None:
    fields = AnlamFields(location=ANTAKYA, counts=Counts(people=4, injured=1, trapped=3))
    payload = encode(fields)
    assert payload[:2] == bytes((1, 0b0011))
    assert len(payload) == 2 + 8 + 4
    assert decode(payload) == fields


def test_negative_coordinates() -> None:
    fields = AnlamFields(location=Location(lat_e5=-3386880, lon_e5=-7055000))
    assert decode(encode(fields)) == fields


def test_full_packet_round_trip() -> None:
    words = TEN_SECONDS.split()
    emphasis = tuple(w.startswith(("Yardım", "enkaz", "kanıyor", "Gaz")) for w in words)
    fields = AnlamFields(
        location=ANTAKYA,
        counts=Counts(people=3, injured=1, trapped=3, hazards=Hazard.GAS | Hazard.COLLAPSE),
        prosody=Prosody(rate=58, pitch=27, energy=200, emphasis=emphasis),
        text=TEN_SECONDS,
    )
    payload = encode(fields)
    assert payload[1] == 0b1111
    out = decode(payload)
    assert out == fields
    assert out.counts is not None and Hazard.GAS in out.counts.hazards


@pytest.mark.parametrize(
    "fields",
    [
        AnlamFields(),
        AnlamFields(text="Yardım edin"),
        AnlamFields(prosody=Prosody(rate=40, pitch=20, energy=90)),
        AnlamFields(counts=Counts(people=2), text="İki kişiyiz", text_codec=TEXT_UTF8),
        AnlamFields(location=ANTAKYA, text="Konum burası"),
        AnlamFields(prosody=Prosody(rate=40, pitch=20, energy=90, emphasis=(True,)), text="Acil"),
    ],
)
def test_missing_sections_round_trip(fields: AnlamFields) -> None:
    assert decode(encode(fields)) == fields


def test_text_offset_shifts_when_sections_absent() -> None:
    payload = encode(AnlamFields(text="Acil", text_codec=TEXT_UTF8))
    assert payload == bytes((1, 0b1000, TEXT_UTF8)) + b"Acil"


def test_unknown_counts_are_255() -> None:
    fields = AnlamFields(counts=Counts(people=None, injured=0, trapped=None))
    payload = encode(fields)
    assert payload[2:6] == bytes((UNKNOWN, 0, UNKNOWN, 0))
    assert decode(payload) == fields
    with pytest.raises(ValueError):
        encode(AnlamFields(counts=Counts(people=255)))


@pytest.mark.parametrize("n", [0, 1, 7, 8, 9, 16, 17, 255])
def test_emphasis_bits(n: int) -> None:
    emphasis = tuple(i % 3 == 0 for i in range(n))
    payload = encode(AnlamFields(prosody=Prosody(rate=50, pitch=24, energy=128, emphasis=emphasis)))
    assert payload[5] == n
    assert len(payload) == 2 + 4 + (n + 7) // 8
    out = decode(payload)
    assert out.prosody is not None and out.prosody.emphasis == emphasis


def test_emphasis_msb_first() -> None:
    emphasis = (True, False, False, False, False, False, False, False, False, True)
    payload = encode(AnlamFields(prosody=Prosody(rate=0, pitch=0, energy=0, emphasis=emphasis)))
    assert payload[6:] == bytes((0x80, 0x40))


def test_ten_second_utterance_fits_200_bytes() -> None:
    fields = AnlamFields(
        location=ANTAKYA,
        counts=Counts(people=3, injured=1, trapped=3, hazards=Hazard.GAS),
        prosody=Prosody(
            rate=58, pitch=27, energy=200, emphasis=(False,) * len(TEN_SECONDS.split())
        ),
        text=TEN_SECONDS,
    )
    payload = encode(fields)
    assert len(payload) <= 200
    assert decode(payload).text == TEN_SECONDS


def test_preset_dictionary_helps() -> None:
    plain = zlib.compressobj(level=9, wbits=-15)
    without = plain.compress(TEN_SECONDS.encode()) + plain.flush()
    assert len(compress_text(TEN_SECONDS)) < len(without)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"\x01",
        b"\x02\x00",  # unknown version
        b"\x01\x10",  # unknown flag
        b"\x01\x01\x00\x00",  # truncated location
        b"\x01\x04\x00\x00\x00\x09\x00",  # emphasis needs 2 bytes
        b"\x01\x02\x00\x00\x00\x00\xff",  # trailing byte
        b"\x01\x08\x07abc",  # unknown text codec
        bytes((1, 0b1000, TEXT_DEFLATE)) + b"\xff\xff",  # bad deflate
        bytes((1, 0b1000, TEXT_DEFLATE)),  # deflate codec with no data
        bytes((1, 0b1000, TEXT_UTF8)) + b"\xff\xfe",  # invalid UTF-8
    ],
)
def test_decode_rejects_bad_packets(payload: bytes) -> None:
    with pytest.raises(ValueError):
        decode(payload)


def test_preset_dictionary_is_frozen() -> None:
    digest = hashlib.sha256(PRESET_DICT_V1).hexdigest()
    assert digest == "0002532adb31442e0cd150f0188653b97e8203b52ad61370b693b395345adf5c"


@pytest.mark.parametrize("codec", [TEXT_UTF8, TEXT_DEFLATE])
def test_empty_text_round_trip(codec: int) -> None:
    fields = AnlamFields(text="", text_codec=codec)
    assert decode(encode(fields)) == fields


def test_decode_rejects_inflate_bomb() -> None:
    comp = zlib.compressobj(level=9, wbits=-15, zdict=PRESET_DICT_V1)
    bomb = comp.compress(b"\0" * 1_000_000) + comp.flush()
    with pytest.raises(ValueError):
        decode(bytes((1, 0b1000, TEXT_DEFLATE)) + bomb)


@pytest.mark.parametrize("codec", [TEXT_UTF8, TEXT_DEFLATE])
def test_text_size_limit_is_symmetric(codec: int) -> None:
    fields = AnlamFields(text="a" * MAX_TEXT_BYTES, text_codec=codec)
    assert decode(encode(fields)) == fields
    with pytest.raises(ValueError):
        encode(AnlamFields(text="a" * (MAX_TEXT_BYTES + 1), text_codec=codec))


def test_location_out_of_int32_is_value_error() -> None:
    with pytest.raises(ValueError):
        encode(AnlamFields(location=Location(lat_e5=2**31, lon_e5=0)))
