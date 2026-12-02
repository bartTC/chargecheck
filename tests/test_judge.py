"""The verdict on a reading. No Mac needed: samples are built by hand."""

from dataclasses import replace

import pytest

from chargecheck import OK, ON_BATTERY, PROBLEM, Sample, judge, signed

# A 100 W charger on a healthy cable, charging.
GOOD = Sample(
    connected=True,
    watts=100,
    adapter_mv=20_000,
    adapter_ma=5_000,
    vin_mv=18_800,
    iin_ma=4_400,
    pin_mw=83_000,
    load_mw=22_000,
    battery_ma=5_000,
    battery_mv=12_100,
    percent=44,
    charging=True,
    full=False,
    not_charging_reason=0,
    ports=("USB-C 3 (right)",),
)


def test_all_good():
    assert judge(GOOD).code == OK
    assert judge(GOOD).short == "ok"


def test_on_battery():
    sample = replace(GOOD, connected=False, watts=None, adapter_mv=None, battery_ma=-1_500)
    assert judge(sample).code == ON_BATTERY
    assert sample.voltage_share is None


def test_connected_without_power():
    assert judge(replace(GOOD, vin_mv=0)).short == "no power"


@pytest.mark.parametrize(
    ("vin_mv", "short"),
    [(17_000, "ok"), (16_999, "sagging"), (5_000, "sagging")],
)
def test_sagging_voltage(vin_mv, short):
    # 85 % of the negotiated 20 V is the line.
    assert judge(replace(GOOD, vin_mv=vin_mv)).short == short


def test_draining_while_plugged_in():
    verdict = judge(replace(GOOD, battery_ma=-800, charging=False))
    assert (verdict.code, verdict.short) == (PROBLEM, "draining")


def test_draining_when_full_is_fine():
    assert judge(replace(GOOD, battery_ma=-800, full=True)).code == OK


def test_paused_charging_is_not_a_problem():
    verdict = judge(replace(GOOD, battery_ma=0, charging=False, not_charging_reason=4))
    assert (verdict.code, verdict.short) == (OK, "paused")


def test_battery_watts():
    assert GOOD.battery_w == pytest.approx(60.5)


@pytest.mark.parametrize(
    ("raw", "value"),
    [(None, None), (0, 0), (1_500, 1_500), (2**64 - 1_500, -1_500)],
)
def test_signed(raw, value):
    assert signed(raw) == value
