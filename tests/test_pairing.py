"""Gateway pairing state machine (contract 8.3): meet-me in both orders, hangup, busy, sink."""

import re
import time
from typing import Any

import pytest

from kadem.gateway.pairing import (
    WAIT_LEG_S,
    WAIT_PHONE_S,
    Answer,
    Dial,
    End,
    HangupPhone,
    Listen,
    Pairing,
    Reject,
    Route,
    Sink,
    clock_id,
)

PAIR = "a-153402"
A_B = f"{PAIR}-a-b"
B_A = f"{PAIR}-b-a"


def gw_a(**kw: Any) -> Pairing:
    return Pairing("a", "b", Route("201", "call", dial="202"), new_id=lambda _: PAIR, **kw)


def gw_b() -> Pairing:
    return Pairing("b", "a", Route("202", "meet"))


def incoming(call_id: str, **fields: Any) -> dict[str, Any]:
    """`call_incoming` as the relay forwards it (`call_request` fields plus link and time)."""
    msg = {"type": "call_incoming", "call_id": call_id, "to": "gw-b", "tier": 1}
    return msg | {"kadem": True, "live": True, "link": "a-b", "t_ms": 1} | fields


def first_leg(**fields: Any) -> dict[str, Any]:
    return incoming(A_B, pair=PAIR, dir="a-b", dial="202", **fields)


def reverse_leg(**fields: Any) -> dict[str, Any]:
    return incoming(B_A, to="gw-a", pair=PAIR, dir="b-a", link="b-a", **fields)


# --- routes ------------------------------------------------------------------------------------


def test_directions_follow_the_names() -> None:
    a, b = gw_a(), gw_b()
    assert (a.out_dir, a.in_dir) == ("a-b", "b-a")
    assert (b.out_dir, b.in_dir) == ("b-a", "a-b")


def test_bad_routes_are_refused() -> None:
    with pytest.raises(ValueError):
        Pairing("a", "b", Route("201", "call"))  # nothing to dial
    with pytest.raises(ValueError):
        Pairing("a", "a", Route("201", "meet"))


# --- meet-me, both orders ----------------------------------------------------------------------


def test_caller_dials_the_far_extension_when_its_phone_arrives() -> None:
    a = gw_a()
    assert a.phone_up("p1", 0.0) == [Dial(PAIR, "p1", "202", kadem=True, live=True)]
    pair = a.pair_of_phone("p1")
    assert pair is not None and pair.out_call == A_B and pair.in_call is None
    assert a.pair_of_call(A_B) is pair


def test_kadem_off_gateway_dials_with_kadem_off() -> None:
    a = gw_a(kadem=False)
    assert a.phone_up("p1", 0.0) == [Dial(PAIR, "p1", "202", kadem=False, live=True)]


def test_phone_waiting_first_then_the_leg_arrives() -> None:
    b = gw_b()
    assert b.phone_up("p2", 0.0) == []
    assert "p2" in b.waiting
    actions = b.incoming(first_leg(), 5.0)
    assert actions == [Answer(PAIR, "p2", A_B, kadem=True, live=True)]
    pair = b.pair_of_phone("p2")
    assert pair is not None and pair.out_call == B_A and pair.in_call == A_B
    assert b.waiting == {}


def test_leg_first_then_the_phone_arrives() -> None:
    b = gw_b()
    assert b.incoming(first_leg(), 0.0) == []  # held for a phone; its audio is dropped meanwhile
    pair = b.pair_of_call(A_B)
    assert pair is not None and pair.phone is None
    assert b.phone_up("p2", 10.0) == [Answer(PAIR, "p2", A_B, kadem=True, live=True)]


def test_answer_keeps_the_first_legs_kadem() -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.incoming(first_leg(kadem=False), 1.0) == [
        Answer(PAIR, "p2", A_B, kadem=False, live=True)
    ]


def test_the_longest_waiting_phone_is_answered() -> None:
    b = gw_b()
    b.phone_up("early", 0.0)
    b.phone_up("late", 1.0)
    assert b.incoming(first_leg(), 2.0) == [Answer(PAIR, "early", A_B, kadem=True, live=True)]
    assert list(b.waiting) == ["late"]


def test_the_reverse_leg_is_played_into_the_dialling_phone() -> None:
    a = gw_a()
    a.phone_up("p1", 0.0)
    assert a.incoming(reverse_leg(), 1.0) == [Listen(PAIR, "p1", B_A)]
    pair = a.pair_of_phone("p1")
    assert pair is not None and pair.in_call == B_A


def test_full_pair_on_both_gateways() -> None:
    a, b = gw_a(), gw_b()
    b.phone_up("p2", 0.0)
    (dial,) = a.phone_up("p1", 1.0)
    assert isinstance(dial, Dial)
    (answer,) = b.incoming(incoming(A_B, pair=dial.pair, dir="a-b", dial=dial.dial), 1.1)
    assert isinstance(answer, Answer)
    (listen,) = a.incoming(reverse_leg(), 1.2)
    assert isinstance(listen, Listen)
    pa, pb = a.pairs[PAIR], b.pairs[PAIR]
    assert (pa.out_call, pa.in_call) == (pb.in_call, pb.out_call) == (A_B, B_A)


def test_a_phone_twice_is_one_pair() -> None:
    a = gw_a()
    a.phone_up("p1", 0.0)
    assert a.phone_up("p1", 0.1) == []
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.phone_up("p2", 0.1) == []


def test_pair_ids_are_never_reused() -> None:
    a = gw_a()
    a.phone_up("p1", 0.0)
    a.phone_down("p1")
    (dial,) = a.phone_up("p3", 0.5)  # same second, same clock id
    assert isinstance(dial, Dial) and dial.pair == f"{PAIR}-2"
    assert a.pair_of_phone("p3") is not None and a.pairs[dial.pair].out_call == f"{PAIR}-2-a-b"


# --- refused and sunk legs ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"live": False, "pair": PAIR, "dir": "a-b", "dial": "202"},  # load generator
        {"live": False},
        {"live": True},  # no pair: not a gateway leg
        {"live": True, "pair": ""},
    ],
)
def test_synthetic_legs_are_sunk(fields: dict[str, Any]) -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.incoming(incoming("gen-7", **fields), 1.0) == [Sink("gen-7")]
    assert "p2" in b.waiting  # the waiting phone is not rung through
    assert b.in_hangup("gen-7") == []
    assert b.sinks == set()


def test_second_leg_for_a_pair_that_is_up_is_rejected() -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    b.incoming(first_leg(), 1.0)
    assert b.incoming(first_leg(), 2.0) == [Reject(A_B)]
    a = gw_a()
    a.phone_up("p1", 0.0)
    a.incoming(reverse_leg(), 1.0)
    assert a.incoming(reverse_leg(), 2.0) == [Reject(B_A)]


def test_second_pair_for_a_paired_extension_is_rejected() -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    b.phone_up("p3", 0.0)
    b.incoming(first_leg(), 1.0)
    other = "a-160000"
    msg = incoming(f"{other}-a-b", pair=other, dir="a-b", dial="202")
    assert b.incoming(msg, 2.0) == [Reject(f"{other}-a-b")]
    assert "p3" in b.waiting


def test_ended_pair_id_is_rejected_when_it_comes_back() -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    b.incoming(first_leg(), 1.0)
    b.phone_down("p2")
    b.phone_up("p3", 2.0)
    assert b.incoming(first_leg(), 3.0) == [Reject(A_B)]


@pytest.mark.parametrize(
    "msg",
    [
        incoming(A_B, pair=PAIR, dir="a-b", dial="999"),  # another extension
        incoming(A_B, pair=PAIR, dir="b-a", dial="202"),  # wrong direction for this gateway
        incoming("x-1", pair=PAIR, dir="a-b", dial="202"),  # call_id is not <pair>-<dir>
        incoming(A_B, pair=PAIR, dir="a-b"),  # first leg without dial
    ],
)
def test_meet_gateway_rejects_legs_that_are_not_for_it(msg: dict[str, Any]) -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.incoming(msg, 1.0) == [Reject(msg["call_id"])]
    assert b.pairs == {} and "p2" in b.waiting


def test_call_gateway_rejects_new_pairs_and_unknown_reverse_legs() -> None:
    a = gw_a()
    assert a.incoming(reverse_leg(), 0.0) == [Reject(B_A)]  # no pair of ours (e.g. it just ended)
    first = incoming("b-1-b-a", pair="b-1", dir="b-a", dial="201")
    assert a.incoming(first, 0.0) == [Reject("b-1-b-a")]  # a call route does not meet
    a.phone_up("p1", 1.0)
    assert a.incoming(reverse_leg(dial="201"), 1.5) == [Reject(B_A)]  # reverse leg has no dial


# --- hangup tears down both directions ---------------------------------------------------------


def up_pair() -> tuple[Pairing, Pairing]:
    a, b = gw_a(), gw_b()
    b.phone_up("p2", 0.0)
    a.phone_up("p1", 0.0)
    b.incoming(first_leg(), 0.1)
    a.incoming(reverse_leg(), 0.2)
    return a, b


def test_phone_hangup_ends_the_pair_and_both_legs() -> None:
    a, b = up_pair()
    assert a.phone_down("p1") == [End(PAIR, "p1", hangup_in=B_A)]
    assert a.pairs == {}
    # B sees hangup on its inbound leg: its outbound leg and phone go; no hangup sent back on a-b.
    assert b.in_hangup(A_B) == [End(PAIR, "p2", hangup_in=None)]
    assert b.pairs == {}
    assert a.in_hangup(B_A) == []  # B's reverse hangup arrives after A already ended


def test_far_hangup_on_the_outbound_leg_ends_the_pair() -> None:
    _, b = up_pair()
    assert b.out_ended(PAIR) == [End(PAIR, "p2", hangup_in=A_B)]
    assert b.phone_down("p2") == []  # the phone going down afterwards is nothing new


def test_far_hangup_on_the_inbound_leg_ends_the_pair() -> None:
    a, _ = up_pair()
    assert a.in_hangup(B_A) == [End(PAIR, "p1", hangup_in=None)]
    assert a.out_ended(PAIR) == []


def test_dialler_hangs_up_before_the_reverse_leg() -> None:
    a = gw_a()
    a.phone_up("p1", 0.0)
    assert a.phone_down("p1") == [End(PAIR, "p1", hangup_in=None)]


def test_leg_with_no_phone_hung_up_leaves_nothing() -> None:
    b = gw_b()
    b.incoming(first_leg(), 0.0)
    assert b.in_hangup(A_B) == []
    assert b.pairs == {}
    assert b.phone_up("p2", 1.0) == [] and "p2" in b.waiting


def test_waiting_phone_hangup_is_forgotten() -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.phone_down("p2") == []
    assert b.incoming(first_leg(), 1.0) == []  # held for the next phone


def test_relay_loss_ends_every_pair() -> None:
    a, b = up_pair()
    assert a.reset() == [End(PAIR, "p1", hangup_in=None)]
    assert a.pairs == {}
    b.phone_up("p9", 1.0)
    assert b.reset() == [End(PAIR, "p2", hangup_in=None)]
    assert "p9" in b.waiting  # waiting phones keep waiting for the relay to come back


# --- busy --------------------------------------------------------------------------------------


def test_busy_outbound_leg_plays_busy_and_hangs_up_the_other_leg() -> None:
    """Kadem off and the line full: busy tone, phone down, hangup on the inbound leg (8.3)."""
    a, b = up_pair()
    assert b.out_ended(PAIR, busy=True) == [End(PAIR, "p2", hangup_in=A_B, busy=True)]
    assert a.in_hangup(B_A) == [End(PAIR, "p1", hangup_in=None)]


def test_busy_first_leg_ends_the_dialling_phone() -> None:
    a = gw_a(kadem=False)
    a.phone_up("p1", 0.0)
    assert a.out_ended(PAIR, busy=True) == [End(PAIR, "p1", hangup_in=None, busy=True)]


# --- timeouts ----------------------------------------------------------------------------------


def test_waiting_phone_times_out() -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.tick(WAIT_PHONE_S - 0.1) == []
    assert b.tick(WAIT_PHONE_S) == [HangupPhone("p2")]
    assert b.waiting == {}
    assert b.phone_down("p2") == []


def test_leg_without_phone_times_out() -> None:
    b = gw_b()
    b.incoming(first_leg(), 100.0)
    assert b.tick(100.0 + WAIT_LEG_S - 0.1) == []
    assert b.tick(100.0 + WAIT_LEG_S) == [Reject(A_B)]
    assert b.pairs == {}


def test_paired_legs_do_not_time_out() -> None:
    a, b = up_pair()
    assert a.tick(1e6) == [] and b.tick(1e6) == []
    assert PAIR in a.pairs and PAIR in b.pairs


# --- malformed input and leftovers -------------------------------------------------------------


@pytest.mark.parametrize(
    "msg",
    [
        {},
        {"type": "call_incoming"},
        {"call_id": A_B, "live": True, "pair": 5, "dir": "a-b", "dial": "202"},
        {"call_id": A_B, "live": "yes", "dir": "a-b", "dial": "202"},
    ],
)
def test_malformed_incoming_is_sunk_not_rung(msg: dict[str, Any]) -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    actions = b.incoming(msg, 1.0)
    assert len(actions) == 1 and isinstance(actions[0], Sink)
    assert b.pairs == {} and "p2" in b.waiting


@pytest.mark.parametrize("dial", [202, None, ""])
def test_first_leg_with_a_bad_dial_is_rejected(dial: Any) -> None:
    b = gw_b()
    b.phone_up("p2", 0.0)
    assert b.incoming(first_leg() | {"dial": dial}, 1.0) == [Reject(A_B)]
    assert b.pairs == {} and "p2" in b.waiting


def test_hangup_on_a_sunk_leg_is_forgotten() -> None:
    b = gw_b()
    b.incoming(incoming("load-1", live=False), 0.0)
    assert b.in_hangup("load-1") == [] and b.sinks == set()
    assert b.in_hangup("load-1") == []


def test_timed_out_leg_is_not_answered_by_a_later_phone() -> None:
    b = gw_b()
    b.incoming(first_leg(), 0.0)
    b.tick(WAIT_LEG_S)
    assert b.phone_up("p2", WAIT_LEG_S + 1) == [] and "p2" in b.waiting
    assert b.incoming(first_leg(), WAIT_LEG_S + 2) == [Reject(A_B)]  # same pair id, already used


def test_relay_loss_drops_a_leg_that_had_no_phone() -> None:
    b = gw_b()
    b.incoming(first_leg(), 0.0)
    assert b.reset() == [] and b.pairs == {}
    assert b.tick(WAIT_LEG_S) == []


def test_two_pairs_in_the_same_second_get_different_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "strftime", lambda _fmt: "153402")  # same second, any day
    ids = {clock_id("a") for _ in range(100)}
    assert len(ids) == 100
    assert all(re.fullmatch(r"a-153402-[0-9a-f]{8}", i) for i in ids)


def test_fresh_gateways_do_not_repeat_a_pair_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "strftime", lambda _fmt: "153402")
    route = Route("201", "call", dial="202")
    dials = [Pairing("a", "b", route).phone_up("201", 0.0)[0] for _ in range(2)]
    assert isinstance(dials[0], Dial) and isinstance(dials[1], Dial)
    assert dials[0].pair != dials[1].pair
