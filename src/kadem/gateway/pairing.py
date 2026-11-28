"""Pairing: which phone leg goes with which relay legs (contract 8.3). Pure: events in, actions out.

A gateway serves one local extension with one route:
- `call` (gateway A): a phone that reaches the extension starts a pair at once; the gateway dials
  the far gateway (`Dial`) and plays the reverse leg into the phone when it arrives (`Listen`).
- `meet` (gateway B): a phone that reaches the extension waits (up to `WAIT_PHONE_S`); an incoming
  leg whose `dial` is this extension waits for a phone (up to `WAIT_LEG_S`). When both are there
  the gateway plays the incoming leg into the phone and dials the reverse leg (`Answer`).

Either side ending ends the pair (`End`): the gateway hangs up its outbound leg, its phone and,
if it is still up, the inbound leg, so one direction is never kept alive alone. Legs with
`live:false` or no `pair` (load generator) are sunk (`Sink`), never rung through to a phone.

The gateway process (`app.py`) turns the actions into sender and receiver legs; this module has
no I/O and no clock of its own, so every rule here is tested without a relay or a phone.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

WAIT_PHONE_S = 60.0  # a meet phone waits this long for the far side, then is hung up
WAIT_LEG_S = 30.0  # an incoming leg waits this long for a phone, then gets hangup

Mode = Literal["call", "meet"]


@dataclass(frozen=True)
class Route:
    """This gateway's extension: `call` dials `dial` at the far gateway, `meet` waits for it."""

    extension: str
    mode: Mode
    dial: str | None = None


# --- actions -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Dial:
    """Start the outbound leg of a new pair (with `dial`); the phone hears ringback meanwhile."""

    pair: str
    phone: str
    dial: str | None
    kadem: bool
    live: bool


@dataclass(frozen=True)
class Answer:
    """Play inbound leg `in_call` into `phone` and start the reverse outbound leg (no `dial`)."""

    pair: str
    phone: str
    in_call: str
    kadem: bool
    live: bool


@dataclass(frozen=True)
class Listen:
    """The reverse leg of a pair this gateway dialled arrived: play it into `phone`."""

    pair: str
    phone: str
    in_call: str


@dataclass(frozen=True)
class Reject:
    """Send `hangup` on an inbound leg this gateway will not take."""

    call_id: str


@dataclass(frozen=True)
class Sink:
    """Count and drop an inbound leg's frames (`live:false` or no pair)."""

    call_id: str


@dataclass(frozen=True)
class End:
    """Pair over: hang up the outbound leg and the phone (after a busy tone if `busy`), stop
    playing, and send `hangup` on `hangup_in` when the inbound leg is still up."""

    pair: str
    phone: str | None
    hangup_in: str | None
    busy: bool = False


@dataclass(frozen=True)
class HangupPhone:
    """A waiting phone gave up: hang it up."""

    phone: str


Action = Dial | Answer | Listen | Reject | Sink | End | HangupPhone


# --- state ---------------------------------------------------------------------------------------


@dataclass
class Pair:
    pair_id: str
    phone: str | None = None
    out_call: str | None = None  # this gateway's outbound leg, once started
    in_call: str | None = None  # the far gateway's leg toward this one, once it arrived
    kadem: bool = True
    live: bool = True
    since: float = 0.0  # when an incoming leg began to wait for a phone


def clock_id(name: str) -> str:
    """`a-153402-7f3c9a1e`: the gateway's name, the local time and a random suffix.

    The seal derives its key from the pair id and its nonce from direction and seq, so a pair id
    must never repeat; the time alone repeats every day and within one second.
    """
    return f"{name}-{time.strftime('%H%M%S')}-{secrets.token_hex(4)}"


class Pairing:
    """Pair state of one gateway `name` talking to the far gateway `far` (names like `a`, `b`)."""

    def __init__(
        self,
        name: str,
        far: str,
        route: Route,
        *,
        kadem: bool = True,
        live: bool = True,
        new_id: Callable[[str], str] = clock_id,
    ) -> None:
        if name == far:
            raise ValueError("a gateway cannot pair with itself")
        if route.mode == "call" and not route.dial:
            raise ValueError("a call route needs the far extension to dial")
        self.name, self.far, self.route = name, far, route
        self.out_dir, self.in_dir = f"{name}-{far}", f"{far}-{name}"
        self.kadem, self.live = kadem, live
        self.pairs: dict[str, Pair] = {}
        self.waiting: dict[str, float] = {}  # meet phones with no leg yet -> since
        self.sinks: set[str] = set()
        self._new_id = new_id
        self._used: set[str] = set()  # pair ids already given out, so a call_id is never reused

    # --- queries -------------------------------------------------------------------------------

    def pair_of_phone(self, phone: str) -> Pair | None:
        return next((p for p in self.pairs.values() if p.phone == phone), None)

    def pair_of_call(self, call_id: str) -> Pair | None:
        return next((p for p in self.pairs.values() if call_id in (p.out_call, p.in_call)), None)

    # --- events --------------------------------------------------------------------------------

    def phone_up(self, phone: str, now: float) -> list[Action]:
        """A phone reached this gateway's extension."""
        if phone in self.waiting or self.pair_of_phone(phone) is not None:
            return []
        if self.route.mode == "call":
            pair = Pair(self._fresh_id(), phone=phone, kadem=self.kadem, live=self.live)
            pair.out_call = f"{pair.pair_id}-{self.out_dir}"
            self.pairs[pair.pair_id] = pair
            return [Dial(pair.pair_id, phone, self.route.dial, pair.kadem, pair.live)]
        orphan = next((p for p in self.pairs.values() if p.phone is None), None)
        if orphan is not None:
            return self._answer(orphan, phone)
        self.waiting[phone] = now
        return []

    def phone_down(self, phone: str) -> list[Action]:
        """The phone hung up (or its connection dropped)."""
        if self.waiting.pop(phone, None) is not None:
            return []
        pair = self.pair_of_phone(phone)
        return [] if pair is None else [self._end(pair)]

    def incoming(self, msg: dict[str, Any], now: float) -> list[Action]:
        """A `call_incoming` from the relay."""
        call_id = str(msg.get("call_id", ""))
        pair_id = msg.get("pair")
        if not msg.get("live", False) or not isinstance(pair_id, str) or not pair_id:
            self.sinks.add(call_id)
            return [Sink(call_id)]
        if msg.get("dir") != self.in_dir or call_id != f"{pair_id}-{self.in_dir}":
            return [Reject(call_id)]
        pair = self.pairs.get(pair_id)
        if pair is not None:  # the reverse leg of a pair this gateway dialled
            if pair.in_call is None and pair.phone is not None and msg.get("dial") is None:
                pair.in_call = call_id
                return [Listen(pair_id, pair.phone, call_id)]
            return [Reject(call_id)]  # a second leg for a pair that is already up
        if self.route.mode != "meet" or msg.get("dial") != self.route.extension:
            return [Reject(call_id)]
        if self.pairs or pair_id in self._used:  # the extension is already paired
            return [Reject(call_id)]
        self._used.add(pair_id)
        pair = Pair(pair_id, in_call=call_id, kadem=bool(msg.get("kadem", True)), since=now)
        self.pairs[pair_id] = pair
        phone = next(iter(self.waiting), None)  # the phone that has waited longest
        return [] if phone is None else self._answer(pair, phone)

    def out_ended(self, pair_id: str, *, busy: bool = False) -> list[Action]:
        """This gateway's outbound leg is over (far hangup, busy, or relay error)."""
        pair = self.pairs.get(pair_id)
        return [] if pair is None else [self._end(pair, busy=busy)]

    def in_hangup(self, call_id: str) -> list[Action]:
        """`hangup` on an inbound leg."""
        if call_id in self.sinks:
            self.sinks.discard(call_id)
            return []
        pair = next((p for p in self.pairs.values() if p.in_call == call_id), None)
        if pair is None:
            return []
        if pair.phone is None:  # it never met a phone: nothing else is up
            del self.pairs[pair.pair_id]
            return []
        return [self._end(pair, in_gone=True)]

    def tick(self, now: float) -> list[Action]:
        """Time out waiting phones and incoming legs that found no phone."""
        actions: list[Action] = []
        for phone, since in list(self.waiting.items()):
            if now - since >= WAIT_PHONE_S:
                del self.waiting[phone]
                actions.append(HangupPhone(phone))
        for pair in list(self.pairs.values()):
            if pair.phone is None and pair.in_call is not None and now - pair.since >= WAIT_LEG_S:
                del self.pairs[pair.pair_id]
                actions.append(Reject(pair.in_call))
        return actions

    def reset(self) -> list[Action]:
        """The relay connection is gone: every pair is over; waiting phones keep waiting."""
        actions: list[Action] = [
            End(p.pair_id, p.phone, None) for p in self.pairs.values() if p.phone is not None
        ]
        self.pairs.clear()
        self.sinks.clear()
        return actions

    # --- helpers -------------------------------------------------------------------------------

    def _answer(self, pair: Pair, phone: str) -> list[Action]:
        assert pair.in_call is not None
        self.waiting.pop(phone, None)
        pair.phone = phone
        pair.out_call = f"{pair.pair_id}-{self.out_dir}"
        return [Answer(pair.pair_id, phone, pair.in_call, pair.kadem, pair.live)]

    def _end(self, pair: Pair, *, busy: bool = False, in_gone: bool = False) -> End:
        del self.pairs[pair.pair_id]
        return End(pair.pair_id, pair.phone, None if in_gone else pair.in_call, busy)

    def _fresh_id(self) -> str:
        base = self._new_id(self.name)
        pair_id, n = base, 1
        while pair_id in self._used or pair_id in self.pairs:
            n += 1
            pair_id = f"{base}-{n}"
        self._used.add(pair_id)
        return pair_id
