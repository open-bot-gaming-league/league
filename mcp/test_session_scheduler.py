"""Tests of session_scheduler.py: the decisions, and whole sessions played
against a simulated field (tables come up START_S after their launch,
play at a fixed rate, and report every second)."""

from __future__ import annotations

import dataclasses
import math

import pytest

import session_scheduler as ss
from session_scheduler import Field, Launch, Snapshot, Table

SMALL = Field(table_bytes=ss.GIB // 2, data_bytes=0, rate=18)


def play(f: Field, true_rate: float, budget: float = ss.BUDGET_USD, lost: frozenset[int] = frozenset(),
         every: float = 5.0, target: int = ss.HANDS_MIN) -> dict:
    """A session from queue to stop: f is what the scheduler is told,
    true_rate what each table really plays; tables in `lost` never come up."""
    launches = []
    first = ss.first_wave(f, 0.0, budget, target)
    assert first is not None
    launches.append(first)
    next_table = first.tables
    now, decisions = 0.0, []
    while True:
        now += every
        tables, first_hand = {}, None
        for l in launches:
            for n in l.numbers():
                up = l.at + ss.START_S
                if n in lost or now < up:
                    continue
                first_hand = up if first_hand is None else min(first_hand, up)
                tables[n] = Table(hands=math.floor(true_rate * (now - up)), rate=true_rate, played=now - up,
                                  playing=True, heard=now)
        d = ss.step(Snapshot(now, first_hand, tuple(launches), tables), f, next_table, budget, target)
        decisions.append(d)
        if d.launch is not None:
            assert list(d.launch.numbers())[0] == next_table
            launches.append(d.launch)
            next_table += d.launch.tables
        if d.stop is not None:
            return {"stop": d.stop, "played": now - first_hand if first_hand is not None else 0.0, "spent": d.spent,
                    "hands": sum(t.hands for t in tables.values()), "launches": launches, "decisions": decisions}
        assert now < 1000, "never stopped"


def test_a_fast_field_stops_on_the_hand_cap_with_one_table():
    r = play(Field(ss.GIB // 2, 0, 7000), 7000)
    assert r["stop"] == "hands_max" and len(r["launches"]) == 1 and r["launches"][0].tables == 1
    assert r["played"] < ss.WALL_MIN


def test_a_field_that_plays_10k_in_a_minute_stops_on_the_target_at_a_minute():
    r = play(Field(ss.GIB // 2, 0, 210), 210)
    assert r["stop"] == "target" and r["launches"][0].tables == 1
    assert ss.WALL_MIN <= r["played"] < ss.WALL_MIN + 10 and r["hands"] >= ss.HANDS_MIN


def test_a_slow_field_predicted_right_is_one_wave_that_reaches_the_target_by_the_aim():
    r = play(SMALL, 18)
    assert r["stop"] == "target" and len(r["launches"]) == 1
    assert r["launches"][0].tables == math.ceil(ss.HANDS_MIN / (18 * ss.AIM))
    assert r["played"] <= ss.AIM and r["spent"] <= ss.BUDGET_USD


def test_a_field_slower_than_predicted_gets_a_second_wave_once_measured():
    r = play(Field(ss.GIB // 2, 0, 48), 18)
    assert r["stop"] == "target" and len(r["launches"]) == 2
    second = r["launches"][1]
    assert second.at - ss.START_S >= ss.MEASURE_AFTER  # not before the rate was measured
    assert r["played"] <= ss.AIM + 10


def test_each_decision_says_why_and_what_it_went_by():
    """A field slower than predicted: starting until the first hand, on
    course at the prediction until the rate is measured, then short at the
    measured rate (the second wave), on course again, and the target."""
    f = Field(ss.GIB // 2, 0, 48)
    r = play(f, 18)
    ds = r["decisions"]
    whys = [d.why for i, d in enumerate(ds) if i == 0 or d.why != ds[i - 1].why]
    assert whys == ["starting", "on_course", "short", "on_course", "target"]
    assert all(d.played is None and d.rate is None for d in ds if d.why == "starting")
    launched = [d for d in ds if d.launch is not None]
    assert len(launched) == 1 and launched[0].why == "short" and launched[0].measured
    assert launched[0].rate == 18 and launched[0].by_end < ss.HANDS_MIN
    early = next(d for d in ds if d.why == "on_course")
    assert early.rate == f.rate and not early.measured and early.by_end >= ss.HANDS_MIN
    assert ds[-1].stop == "target" and ds[-1].hands >= ss.HANDS_MIN and ds[-1].played >= ss.WALL_MIN


def test_a_second_wave_plays_at_least_its_billed_minute():
    r = play(Field(ss.GIB // 2, 0, 48), 18)
    first_hand = r["launches"][0].at + ss.START_S
    for l in r["launches"][1:]:
        assert first_hand + r["played"] - (l.at + ss.START_S) >= ss.BILLED_MIN


def test_the_budget_wins_over_the_target():
    limits = Field(table_bytes=int(12.7 * ss.GIB), data_bytes=0, rate=5.5)
    r = play(limits, 5.5)
    assert r["stop"] == "budget" and r["hands"] < ss.HANDS_MIN
    assert r["spent"] + 5 * r["launches"][0].tasks * r["launches"][0].size.usd_per_s <= ss.BUDGET_USD  # with the time to stop
    assert play(limits, 5.5, budget=0.40)["stop"] == "target"


def test_a_lost_table_is_replaced_under_a_new_number():
    # Two of five never come up: once the rate is measured the shortfall is
    # made up by a new table. (One lost of five is only counted lost after
    # START_LOST_AFTER, and the four reach the target by then.)
    r = play(SMALL, 18, lost=frozenset({0, 1}))
    assert r["stop"] == "target" and len(r["launches"]) == 2
    assert not {0, 1} & set(r["launches"][1].numbers())


def test_no_table_is_started_too_late_to_play_its_billed_minute():
    l = Launch(ss.CLASSES[0], 0, 1, 1, 0.0)
    # 250 s after the first hand, far short of the target: a new table could play only 25 s.
    s = Snapshot(275.0, 25.0, (l,), {0: Table(hands=100, rate=1, played=250.0, playing=True, heard=275.0)})
    d = ss.step(s, SMALL, 1)
    assert d.launch is None and d.stop is None


def test_a_table_that_outgrew_its_room_is_placed_in_a_bigger_class():
    small = ss.place(1, SMALL)
    big = ss.place(1, Field(table_bytes=12 * ss.GIB, data_bytes=0, rate=5.5))
    assert small[0].memory < big[0].memory and big[0].memory >= 12 * ss.GIB + ss.TASK_OVERHEAD


def test_place_packs_tables_by_vcpu_and_memory():
    size, per_task = ss.place(8, Field(table_bytes=12 * ss.GIB, data_bytes=0, rate=1))
    assert per_task * 12 * ss.GIB + ss.TASK_OVERHEAD <= size.memory and per_task <= size.cpu
    assert ss.place(1, Field(table_bytes=40 * ss.GIB, data_bytes=0, rate=1)) is None


def test_one_table_of_the_limits_bots_takes_two_vcpus_not_four():
    # A table of six limits bots at the 1 GiB cap reserves about 6.4-7 GiB
    # (measured, at 5.3-6.0 hands a second): one fits 2 vCPU / 8 GiB, at
    # half c4m16's price, where c4m16's second table would sit empty.
    size, per_task = ss.place(1, Field(table_bytes=6_900_000_000, data_bytes=200_000_000, rate=5.5))
    assert (size.name, per_task) == ("c2m8", 1)
    size, per_task = ss.place(2, Field(table_bytes=6_900_000_000, data_bytes=200_000_000, rate=5.5))
    assert size.usd_per_s * math.ceil(2 / per_task) == 2 * ss.CLASSES[[c.name for c in ss.CLASSES].index("c2m8")].usd_per_s


def test_nothing_is_decided_before_the_first_hand():
    l = Launch(ss.CLASSES[0], 0, 5, 1, 0.0)
    d = ss.step(Snapshot(10.0, None, (l,), {}), SMALL, 5)
    assert d.launch is None and d.stop is None


def test_ended_waves_stop_costing_at_their_last_record():
    l = Launch(ss.CLASSES[0], 0, 1, 1, 0.0)
    ended = {0: Table(hands=5000, rate=50, played=75.0, playing=True, ended=True, heard=100.0)}
    d = ss.step(Snapshot(500.0, 25.0, (l,), ended), SMALL, 1)
    assert d.spent == pytest.approx(l.cost(100.0))


def test_a_healthy_first_wave_is_not_topped_up_before_the_rate_is_measured():
    f = Field(ss.GIB // 2, 0, 25)
    first = ss.first_wave(f, 0.0)
    tables = {n: Table(hands=100, rate=4, played=29.0, playing=True, heard=54.0) for n in first.numbers()}
    d = ss.step(Snapshot(54.0, 25.0, (first,), tables), f, first.tables)
    assert d.launch is None and d.stop is None
    # once measured, the shortfall is made up
    tables = {n: Table(hands=4 * 35, rate=4, played=35.0, playing=True, heard=60.0) for n in first.numbers()}
    assert ss.step(Snapshot(60.0, 25.0, (first,), tables), f, first.tables).launch is not None


def test_a_lost_table_is_replaced_before_the_rate_is_measured():
    f = Field(ss.GIB // 2, 0, 25)
    first = ss.first_wave(f, 0.0)
    tables = {n: Table(hands=100, rate=25, played=15.0, playing=True, heard=40.0) for n in list(first.numbers())[1:]}
    tables[0] = Table(hands=50, rate=25, played=5.0, playing=True, ended=True, heard=30.0)
    d = ss.step(Snapshot(40.0, 25.0, (first,), tables), f, first.tables)
    assert d.launch is not None and d.launch.tables == 1
    assert d.why == "replacing" and not d.measured and d.rate == f.rate


def test_ended_tables_leave_budget_for_their_replacement():
    l = Launch(ss.CLASSES[0], 0, 3, 1, 0.0)
    ended = {n: Table(hands=5, rate=10, played=10.0, playing=True, ended=True, heard=35.0) for n in range(3)}
    d = ss.step(Snapshot(55.0, 25.0, (l,), ended), Field(ss.GIB // 2, 0, 10), 3, budget=0.01)
    assert d.launch is not None and d.launch.first == 3


def test_the_first_wave_keeps_to_the_table_cap():
    l = ss.first_wave(Field(ss.GIB // 2, 0, 1), 0.0, budget=10.0)
    assert l.tables == ss.TABLES_MAX


def test_a_session_that_meets_its_target_as_the_budget_runs_out_says_target():
    l = Launch(ss.CLASSES[0], 0, 1, 1, 0.0)
    s = Snapshot(85.0, 25.0, (l,), {0: Table(hands=10_000, rate=170, played=60.0, playing=True, heard=85.0)})
    d = ss.step(s, SMALL, 1, budget=l.cost(85.0) / 2)
    assert d.stop == "target" and d.spent > l.cost(85.0) / 2


def test_a_wave_that_never_reported_keeps_its_cost_until_its_execution_ended():
    dead = Launch(ss.CLASSES[0], 0, 2, 1, 0.0)
    live = Launch(ss.CLASSES[0], 2, 1, 1, 60.0)
    tables = {2: Table(hands=1000, rate=18, played=175.0, playing=True, heard=200.0)}
    held = ss.step(Snapshot(200.0, 85.0, (dead, live), tables), SMALL, 3, budget=0.012)
    assert held.spent == pytest.approx(dead.cost(200.0) + live.cost(200.0))
    assert held.launch is None  # its reserve is still held: no room for a replacement
    ended = Launch(ss.CLASSES[0], 0, 2, 1, 0.0, ended=70.0)
    freed = ss.step(Snapshot(200.0, 85.0, (ended, live), tables), SMALL, 3, budget=0.012)
    assert freed.spent == pytest.approx(ended.cost(70.0) + live.cost(200.0))
    assert freed.launch is not None and freed.launch.first == 3


def test_a_session_whose_tables_never_come_up_stops_as_start_failed():
    f = Field(ss.GIB // 2, 0, 210)
    first = ss.first_wave(f, 0.0)
    now = 0.0
    while True:
        now += 5.0
        d = ss.step(Snapshot(now, None, (first,), {}), f, first.tables)
        assert d.launch is None
        if d.stop is not None or now > 1000:
            break
    assert d.stop == "start_failed" and now <= ss.START_LOST_AFTER + 5.0


def test_a_wave_whose_execution_ended_counts_none_of_its_tables():
    # Refused by the API, or over: its tables neither come up nor play on.
    f = Field(ss.GIB // 2, 0, 210)
    first = dataclasses.replace(ss.first_wave(f, 0.0), ended=0.0)
    d = ss.step(Snapshot(5.0, None, (first,), {}), f, first.tables)
    assert d.stop == "start_failed"
    playing = {n: Table(hands=100, rate=10.0, played=10.0, playing=True, heard=19.0) for n in first.numbers()}
    assert ss._alive(Snapshot(20.0, 1.0, (first,), playing)) == []


def test_the_rate_is_pooled_by_each_tables_play_not_averaged():
    """A table seconds old weighs by its seconds: 10 Hz over 60 s and
    40 Hz over 6 s pool to (600 + 240) / 66, not (10 + 40) / 2."""
    l = ss.Launch(ss.CLASSES[0], 0, 2, 1, 0.0)
    tables = {0: Table(hands=601, rate=10.0, played=60.0, playing=True, heard=90.0),
              1: Table(hands=241, rate=40.0, played=6.0, playing=True, heard=90.0)}
    d = ss.step(Snapshot(90.0, 30.0, (l,), tables), ss.Field(table_bytes=1 << 28, data_bytes=0, rate=45.0), 2)
    assert d.measured and d.rate == pytest.approx(840 / 66, abs=1e-9)


def test_a_100k_target_at_the_predicted_rate_is_one_wave_reaching_it_by_the_aim():
    """100,000 hands at 45 a table: 19 tables, in by AIM, within its $0.90
    and far under it; a 10K session of the field stops on its target."""
    f = Field(ss.GIB, 0, 45)
    r = play(f, 45, budget=0.9, target=100_000)
    assert r["stop"] == "hands_max" and len(r["launches"]) == 1 and r["launches"][0].tables == 19
    assert r["hands"] >= 100_000 and r["played"] <= ss.AIM and r["spent"] < 0.1
    assert play(f, 45)["stop"] == "target"


def test_a_100k_target_on_a_slow_field_gets_a_second_wave_and_the_wall_stops_it():
    """At 10 a table it is short: a second wave (TABLES_MAX at most), then
    WALL_MAX, with the hands it got; never the 10K target's stop."""
    r = play(Field(ss.GIB, 0, 45), 10, budget=0.9, target=100_000)
    assert r["stop"] == "wall_max" and len(r["launches"]) == 2
    assert sum(l.tables for l in r["launches"]) <= ss.TABLES_MAX and ss.HANDS_MIN < r["hands"] < 100_000
    assert all(d.stop != "target" for d in r["decisions"])


def test_a_100k_target_replaces_tables_lost_before_the_rate_is_measured():
    """Before MEASURE_AFTER only lost tables are replaced, by what the
    session's own target still needs: the survivors' hands at the predicted
    rate pass 10,000 but not 100,000, so the lost ones come back."""
    f = Field(ss.GIB, 0, 45)
    first = ss.first_wave(f, 0.0, 0.9, 100_000)
    assert first.tables == 19
    now = ss.START_LOST_AFTER + 1  # tables 15-18 never came up
    up = first.at + ss.START_S
    tables = {n: Table(hands=round(45 * (now - up - 140)), rate=45, played=now - up - 140, playing=True, heard=now)
              for n in range(15)}
    s = Snapshot(now, now - 20, (first,), tables)  # 20 s of play: not yet measured
    d = ss.step(s, f, 19, 0.9, 100_000)
    assert d.why == "replacing" and d.launch is not None and d.launch.tables == 4 and d.by_end > ss.HANDS_MIN
