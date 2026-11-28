"""Tier 3 payload: the AnlamPacket layout (contract section 5).

Binary, big-endian. Sections appear in this order and only if their flag is set: location, counts,
prosody, text. This module is the only place that knows the layout; everyone else calls
`encode()` and `decode()`.

Counts use `None` for "unknown" (255 on the wire). Emphasis bits are packed most significant bit
first: word 0 is bit 7 of the first emphasis byte.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from enum import IntFlag

VERSION = 1

FLAG_LOCATION = 0x01
FLAG_COUNTS = 0x02
FLAG_PROSODY = 0x04
FLAG_TEXT = 0x08

UNKNOWN = 255

TEXT_UTF8 = 0
TEXT_DEFLATE = 1

MAX_TEXT_BYTES = 4096  # decode guard against inflate bombs; a real utterance is far below this


class Hazard(IntFlag):
    NONE = 0
    FIRE = 1
    GAS = 2
    WATER = 4
    ELECTRICITY = 8
    COLLAPSE = 16  # ongoing collapse


# v1 Turkish preset dictionary for text_codec 1. Frozen: changing a single byte breaks every decoder
# in the field, so a new dictionary means a new text_codec value. Deflate finds matches by distance,
# so the most frequent words sit at the end (shortest back-references).
PRESET_DICT_V1 = (
    "Hatay Antakya İskenderun Kahramanmaraş Adıyaman Malatya Gaziantep Osmaniye Diyarbakır "
    "Şanlıurfa "
    "Elbistan İstanbul Ankara İzmir Bursa Kocaeli Sakarya Düzce Van Elazığ Bingöl Erzincan "
    "polis itfaiye jandarma AFAD UMKE kurtarma ekibi vinç iş makinesi çadır battaniye ilaç insülin "
    "astım kalp şeker hastası hamile sargı tansiyon ateş kusma bayıldı "
    "Atatürk Cumhuriyet İnönü Fevzi Çakmak İstiklal Gazi Mustafa Kemal bulvarı meydanı köyü ilçesi "
    "blok site sitesi daire bodrum katı zemin katta giriş ikinci üçüncü dördüncü beşinci karşısı "
    "yanı "
    "arkası caminin okulun hastanenin önünde "
    "sıfır bir iki üç dört beş altı yedi sekiz dokuz on yirmi otuz kırk elli yüz "
    "Birinci kat İkinci kat Üçüncü kat numara No Numara "
    "artçı sarsıntı deprem oldu bina çöktü yıkıldı hasarlı çatlak duvar merdiven tavan kolon "
    "gaz kokusu alıyoruz yangın çıktı duman su basıyor boru patladı elektrik kablo kıvılcım "
    "nefes alamıyor kanıyor kan kaybı bacağı kolu kırık bilinci kapalı yanıt vermiyor "
    "baygın sıkıştı ayağı sıkışmış kımıldayamıyor ölü hayatını kaybetti "
    "annem babam kardeşim eşim oğlum kızım dedem ninem komşu komşumuz çocuk çocuklar bebek yaşlı "
    "engelli kadın erkek kişi kişiyiz kişi var aile ailem "
    "sesimizi duyan var mı ses geliyor sesleri geliyor duyuyoruz bağırıyor vuruyoruz "
    "telefonun şarjı bitiyor şarjım az internet çekmiyor "
    "Mahallesi mahallesi Caddesi caddesi Sokak sokak Sokağı sokağı Apartmanı apartmanı "
    "adres adresimiz konum konumumuz burası "
    "lütfen çabuk acele edin hemen gelin yardım edin Yardım edin acil Acil ambulans "
    "enkaz altında Enkaz altındayız enkaz altındayız göçük altında mahsur kaldı mahsur kaldık "
    "yaralı var Yaralı var yaralılar var ağır yaralı içeride dışarıda burada evde "
    "var yok değil ve de ile da bu şu o biz siz onlar ben sen mi mı "
).encode()


@dataclass(frozen=True)
class Location:
    lat_e5: int  # degrees × 100 000
    lon_e5: int


@dataclass(frozen=True)
class Counts:
    people: int | None = None
    injured: int | None = None
    trapped: int | None = None  # under debris
    hazards: Hazard = Hazard.NONE


@dataclass(frozen=True)
class Prosody:
    rate: int  # syllables per second × 10
    pitch: int  # mean pitch, semitones above 40 Hz
    energy: int  # 0-255
    emphasis: tuple[bool, ...] = ()  # one entry per word; its length is n_words


@dataclass(frozen=True)
class AnlamFields:
    location: Location | None = None
    counts: Counts | None = None
    prosody: Prosody | None = None
    text: str | None = None
    text_codec: int = field(default=TEXT_DEFLATE)


def compress_text(text: str) -> bytes:
    """text_codec 1: raw deflate primed with the v1 preset dictionary."""
    comp = zlib.compressobj(level=9, wbits=-15, memLevel=9, zdict=PRESET_DICT_V1)
    return comp.compress(text.encode()) + comp.flush()


def decompress_text(data: bytes) -> str:
    decomp = zlib.decompressobj(wbits=-15, zdict=PRESET_DICT_V1)
    try:
        raw = decomp.decompress(data, MAX_TEXT_BYTES)
    except zlib.error as exc:
        raise ValueError(f"bad deflate text: {exc}") from exc
    if not decomp.eof:
        raise ValueError("deflate text truncated or longer than MAX_TEXT_BYTES")
    if decomp.unused_data:
        raise ValueError("trailing bytes after deflate text")
    return raw.decode()


def _u8(name: str, value: int) -> int:
    if not 0 <= value <= 255:
        raise ValueError(f"{name} out of u8 range: {value}")
    return value


def _count(name: str, value: int | None) -> int:
    if value is None:
        return UNKNOWN
    if not 0 <= value <= 254:
        raise ValueError(f"{name} must be 0-254 or None (unknown): {value}")
    return value


def _pack_bits(bits: tuple[bool, ...]) -> bytes:
    out = bytearray((len(bits) + 7) // 8)
    for i, bit in enumerate(bits):
        if bit:
            out[i // 8] |= 0x80 >> (i % 8)
    return bytes(out)


def _unpack_bits(data: bytes, n: int) -> tuple[bool, ...]:
    return tuple(bool(data[i // 8] & (0x80 >> (i % 8))) for i in range(n))


def encode(fields: AnlamFields) -> bytes:
    flags = 0
    body = bytearray()
    if (loc := fields.location) is not None:
        flags |= FLAG_LOCATION
        try:
            body += struct.pack(">ii", loc.lat_e5, loc.lon_e5)
        except struct.error as exc:
            raise ValueError(f"location out of int32 range: {loc}") from exc
    if (c := fields.counts) is not None:
        flags |= FLAG_COUNTS
        body += bytes(
            (
                _count("people", c.people),
                _count("injured", c.injured),
                _count("trapped", c.trapped),
                _u8("hazards", int(c.hazards)),
            )
        )
    if (p := fields.prosody) is not None:
        flags |= FLAG_PROSODY
        n_words = _u8("n_words", len(p.emphasis))
        body += bytes(
            (_u8("rate", p.rate), _u8("pitch", p.pitch), _u8("energy", p.energy), n_words)
        )
        body += _pack_bits(p.emphasis)
    if fields.text is not None:
        flags |= FLAG_TEXT
        raw = fields.text.encode()
        if len(raw) > MAX_TEXT_BYTES:
            raise ValueError(f"text longer than MAX_TEXT_BYTES: {len(raw)}")
        if fields.text_codec == TEXT_UTF8:
            data = raw
        elif fields.text_codec == TEXT_DEFLATE:
            data = compress_text(fields.text)
        else:
            raise ValueError(f"unknown text_codec: {fields.text_codec}")
        body.append(fields.text_codec)
        body += data
    return bytes((VERSION, flags)) + bytes(body)


def decode(payload: bytes) -> AnlamFields:
    if len(payload) < 2:
        raise ValueError("anlam packet shorter than its header")
    version, flags = payload[0], payload[1]
    if version != VERSION:
        raise ValueError(f"unsupported anlam packet version: {version}")
    if flags & ~(FLAG_LOCATION | FLAG_COUNTS | FLAG_PROSODY | FLAG_TEXT):
        raise ValueError(f"unknown anlam flags: {flags:#04x}")
    pos = 2

    def take(n: int) -> bytes:
        nonlocal pos
        if pos + n > len(payload):
            raise ValueError("truncated anlam packet")
        chunk = payload[pos : pos + n]
        pos += n
        return chunk

    location = counts = prosody = None
    text: str | None = None
    text_codec = TEXT_DEFLATE
    if flags & FLAG_LOCATION:
        lat, lon = struct.unpack(">ii", take(8))
        location = Location(lat, lon)
    if flags & FLAG_COUNTS:
        people, injured, trapped, hazards = take(4)
        counts = Counts(
            people=None if people == UNKNOWN else people,
            injured=None if injured == UNKNOWN else injured,
            trapped=None if trapped == UNKNOWN else trapped,
            hazards=Hazard(hazards),
        )
    if flags & FLAG_PROSODY:
        rate, pitch, energy, n_words = take(4)
        emphasis = _unpack_bits(take((n_words + 7) // 8), n_words)
        prosody = Prosody(rate=rate, pitch=pitch, energy=energy, emphasis=emphasis)
    if flags & FLAG_TEXT:
        text_codec = take(1)[0]
        data = payload[pos:]
        pos = len(payload)
        if text_codec == TEXT_UTF8:
            text = data.decode()
        elif text_codec == TEXT_DEFLATE:
            text = decompress_text(data)
        else:
            raise ValueError(f"unknown text_codec: {text_codec}")
    if pos != len(payload):
        raise ValueError("trailing bytes after anlam packet")
    return AnlamFields(
        location=location, counts=counts, prosody=prosody, text=text, text_codec=text_codec
    )
