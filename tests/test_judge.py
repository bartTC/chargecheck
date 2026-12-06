"""The verdict on a reading. No Mac needed: samples are built by hand."""

from dataclasses import replace

import pytest
from rich.console import Console

from chargecheck import (
    OK,
    ON_BATTERY,
    PROBLEM,
    TAPER_FROM,
    Health,
    Sample,
    judge,
    negotiated_text,
    power_split,
    report,
    signed,
)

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


@pytest.mark.parametrize(
    ("percent", "short"),
    [(TAPER_FROM - 1, "ok"), (TAPER_FROM, "tapering"), (95, "tapering")],
)
def test_tapering_near_full(percent, short):
    verdict = judge(replace(GOOD, percent=percent, battery_ma=1_500))
    assert (verdict.code, verdict.short) == (OK, short)


def test_full_battery():
    verdict = judge(replace(GOOD, percent=100, battery_ma=0, charging=False, full=True))
    assert (verdict.code, verdict.short) == (OK, "full")


def test_sagging_beats_tapering():
    # A bad contact stays a problem even when the battery is nearly full.
    assert judge(replace(GOOD, percent=95, vin_mv=5_000)).short == "sagging"


def split(sample):
    return {label: round(watts, 1) for label, watts, _ in power_split(sample)}


def test_power_split_charging():
    # 22 W for the Mac, 60.5 W into the battery, the rest of 100 W unused.
    assert split(GOOD) == {"Mac": 22.0, "Battery": 60.5, "unused": 17.5}


def test_power_split_draining():
    # The charger covers 12 of the Mac's 20 W, the battery the other 8.
    sample = replace(GOOD, load_mw=20_000, battery_ma=-800, battery_mv=10_000)
    assert split(sample) == {"Mac": 12.0, "from battery": 8.0, "unused": 80.0}


def test_power_split_over_capacity():
    # Using more than negotiated stretches the scale instead of overflowing.
    sample = replace(GOOD, watts=30, load_mw=20_000, battery_ma=2_000, battery_mv=10_000)
    assert split(sample) == {"Mac": 20.0, "Battery": 20.0}


def test_battery_watts():
    assert GOOD.battery_w == pytest.approx(60.5)


@pytest.mark.parametrize(
    ("raw", "value"),
    [(None, None), (0, 0), (1_500, 1_500), (2**64 - 1_500, -1_500)],
)
def test_signed(raw, value):
    assert signed(raw) == value


@pytest.mark.parametrize(
    ("changes", "plain"),
    [
        ({}, "100 W  20.0 V × 5.00 A"),
        ({"adapter_ma": None}, "100 W  20.0 V"),
        ({"adapter_mv": None, "adapter_ma": None}, "100 W"),
        ({"watts": None, "adapter_mv": None, "adapter_ma": None}, "unknown"),
    ],
)
def test_negotiated_text_with_missing_adapter_details(changes, plain):
    assert negotiated_text(replace(GOOD, **changes)).plain == plain


def test_report_renders_without_adapter_details():
    # Some chargers connect without reporting voltage or current.
    sample = replace(GOOD, adapter_mv=None, adapter_ma=None)
    health = Health(max_capacity=90, cycles=100, design_cycles=1000, condition="Good")
    console = Console(file=None, record=True, width=80)
    console.print(report(sample, judge(sample), health))
    assert "100 W" in console.export_text()
