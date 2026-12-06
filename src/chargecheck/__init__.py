"""Show what the charger negotiated over USB-C and what actually reaches the Mac.

The PD handshake runs over its own CC wire, so a worn port, dirty contact or
broken cable can still negotiate 100 W while the power pins sag under load:
macOS then says "charging" while only a few watts arrive and the battery
drains. The numbers come from the battery controller, which refreshes them
only every 20-30 s.

Exit status: 0 ok, 1 problem found, 2 on battery.
"""

import argparse
import json
import plistlib
import subprocess
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

OK, PROBLEM, ON_BATTERY = 0, 1, 2
STYLES = {OK: "green", PROBLEM: "bold red", ON_BATTERY: "yellow"}
ICONS = {OK: "✅", PROBLEM: "❌", ON_BATTERY: "🔋"}

# Below this share of the negotiated voltage, resistance in the contact or
# cable is eating the power. A healthy 5 m cable still delivers about 94 %.
SAG_LIMIT = 0.85

# From about this charge level macOS lowers the charging current to spare the
# battery, so the Mac draws well below what the charger offers.
TAPER_FROM = 80

# The single-check panel has a fixed width so a long verdict wraps instead of
# stretching the box. The bar fills the value column next to the labels.
PANEL_WIDTH = 70
BAR_WIDTH = 46


def ioreg(*args: str) -> list[dict]:
    """Query the I/O Registry and return the matching entries as plain dicts.

    ``ioreg -a`` prints a plist archive, which ``plistlib`` reads straight into
    Python types, so there is no text output to scrape. A query that matches
    nothing prints nothing and comes back as an empty list. A failing
    ``ioreg`` raises ``CalledProcessError`` instead of yielding partial data.
    Each call spawns a process, so watch mode pays this cost every sample.
    """
    out = subprocess.run(["ioreg", "-a", *args], capture_output=True, check=True).stdout
    return plistlib.loads(out) if out.strip() else []


def signed(value: int | None) -> int | None:
    """Undo ioreg's unsigned encoding of negative numbers.

    ioreg hands negative values, such as the current of a draining battery,
    over as unsigned 64-bit integers, so -1500 mA arrives as 2**64 - 1500.
    Values in the upper half of that range are mapped back to their negative
    counterpart; everything else, including ``None``, passes through.
    """
    if value is not None and value >= 2**63:
        return value - 2**64
    return value


def active_ports() -> tuple[str, ...]:
    """List the ports with something plugged in, labelled with their side where known.

    Labels are the registry's port names made readable, e.g. "USB-C 3" for
    ``Port-USB-C@3``. A port counts as active when the USB-PD controller
    reports a connection, which covers any device, not just chargers, so a
    plugged-in display or drive shows up too.

    On the 14"/16" MacBook Pro (MagSafe plus three USB-C) USB-C 1 and 2 sit on
    the left next to MagSafe, USB-C 3 on the right next to HDMI. macOS doesn't
    say so itself; this is read off the port layout. The layout is recognised
    by the presence of both a MagSafe port and a third USB-C port; on other
    models the labels carry no side rather than a guessed one.

    The result is a tuple so it can live in the frozen, comparable ``Sample``.
    """
    ports = ioreg("-r", "-d1", "-c", "AppleHPMInterface")
    names = [p.get("PortDescription", "") for p in ports]
    pro_layout = "Port-USB-C@3" in names and any(n.startswith("Port-MagSafe") for n in names)
    labels = []
    for port in ports:
        if not port.get("ConnectionActive"):
            continue
        name = port.get("PortDescription", "?")
        label = name.removeprefix("Port-").replace("@", " ")
        if pro_layout:
            label += " (right)" if name == "Port-USB-C@3" else " (left)"
        labels.append(label)
    return tuple(labels)


@dataclass(frozen=True)
class Sample:
    """One reading of the charger, power input and battery at a single moment.

    It holds the raw integers the battery controller reports (milliwatts,
    millivolts, milliamps) and leaves formatting to the renderers and
    judgement to ``judge``. The adapter fields describe what was negotiated
    over USB-PD; the ``vin``/``iin``/``pin`` fields describe what is measured
    at the Mac's input. Comparing the two is the point of the tool.

    Battery current is signed: positive charges the battery, negative drains
    it. The adapter fields are ``None`` when no charger is connected.

    Frozen so watch mode can skip repeats by comparing samples: the controller
    refreshes only every 20-30 s, so most consecutive reads are equal.
    """

    connected: bool
    watts: int | None
    adapter_mv: int | None
    adapter_ma: int | None
    vin_mv: int
    iin_ma: int
    pin_mw: int
    load_mw: int
    battery_ma: int
    battery_mv: int
    percent: int
    charging: bool
    full: bool
    not_charging_reason: int
    ports: tuple[str, ...]

    @classmethod
    def read(cls) -> Sample:
        """Take a fresh reading from the I/O Registry.

        Reads the ``AppleSmartBattery`` entry plus the port list, which costs
        two ``ioreg`` calls but stays fast enough to repeat every few seconds.
        Missing telemetry keys default to zero rather than failing, so an
        incomplete entry still yields a reading for ``judge``. On a Mac without
        a battery there is no ``AppleSmartBattery`` entry and this raises
        ``IndexError``.
        """
        battery = ioreg("-r", "-n", "AppleSmartBattery")[0]
        adapter = battery.get("AdapterDetails", {})
        telemetry = battery.get("PowerTelemetryData", {})
        connected = bool(battery.get("ExternalConnected"))
        return cls(
            connected=connected,
            # A disconnected adapter leaves its last details behind.
            watts=adapter.get("Watts") if connected else None,
            adapter_mv=adapter.get("AdapterVoltage") if connected else None,
            adapter_ma=adapter.get("Current") if connected else None,
            vin_mv=telemetry.get("SystemVoltageIn", 0),
            iin_ma=telemetry.get("SystemCurrentIn", 0),
            pin_mw=telemetry.get("SystemPowerIn", 0),
            load_mw=signed(telemetry.get("SystemLoad", 0)),
            battery_ma=signed(battery.get("InstantAmperage", 0)),
            battery_mv=battery.get("Voltage", 0),
            # On Apple Silicon this is already a percentage; mAh is in AppleRawCurrentCapacity.
            percent=battery.get("CurrentCapacity", 0),
            charging=bool(battery.get("IsCharging")),
            full=bool(battery.get("FullyCharged")),
            not_charging_reason=battery.get("ChargerData", {}).get("NotChargingReason", 0),
            ports=active_ports(),
        )

    @property
    def voltage_share(self) -> float | None:
        """Share of the negotiated voltage that actually arrives at the Mac.

        This is the main health signal: a bad contact or cable loses voltage
        under load while the negotiated value stays put. It is ``None`` when
        nothing is connected or no voltage was negotiated, so callers can tell
        "unknown" apart from "zero arriving".
        """
        if not self.adapter_mv or not self.connected:
            return None
        return self.vin_mv / self.adapter_mv

    @property
    def battery_w(self) -> float:
        """Power flowing into (positive) or out of (negative) the battery, in watts."""
        return self.battery_ma * self.battery_mv / 1_000_000


@dataclass(frozen=True)
class Health:
    """Battery wear: remaining capacity, cycle count and Apple's own verdict.

    Kept out of Sample since it doesn't change while watching, and because
    reading it needs ``system_profiler``, which takes noticeably longer than
    ``ioreg``. It is read once for the single-check report and not at all in
    watch mode.
    """

    max_capacity: int | None
    cycles: int
    design_cycles: int | None
    condition: str

    @classmethod
    def read(cls) -> Health:
        """Collect battery wear from ioreg and system_profiler.

        The capacity percentage prefers system_profiler's figure so it matches
        what System Settings shows. If that is missing or not a number, it
        falls back to the nominal over design capacity from ioreg, and to
        ``None`` when neither is available. A missing condition reads as
        "unknown". Fails with ``CalledProcessError`` if either tool does.
        """
        battery = ioreg("-r", "-n", "AppleSmartBattery")[0]
        data = battery.get("BatteryData", {})
        # system_profiler carries Apple's own verdict ("Good", "Service
        # Recommended") and the rounded capacity System Settings shows.
        profile = json.loads(
            subprocess.run(
                ["system_profiler", "-json", "SPPowerDataType"], capture_output=True, check=True
            ).stdout
        )
        info = next(
            (e["sppower_battery_health_info"] for e in profile.get("SPPowerDataType", [])
             if "sppower_battery_health_info" in e),
            {},
        )
        capacity = info.get("sppower_battery_health_maximum_capacity", "").removesuffix(" %")
        if not capacity.isdigit() and data.get("DesignCapacity"):
            # Same ratio System Settings rounds to, should system_profiler fall short.
            capacity = str(round(100 * data["NominalChargeCapacity"] / data["DesignCapacity"]))
        return cls(
            max_capacity=int(capacity) if capacity.isdigit() else None,
            cycles=battery.get("CycleCount", 0),
            design_cycles=battery.get("DesignCycleCount9C"),
            condition=info.get("sppower_battery_health", "unknown"),
        )


@dataclass(frozen=True)
class Verdict:
    """The outcome of judging a sample, in the forms each output needs.

    ``code`` is one of ``OK``, ``PROBLEM`` or ``ON_BATTERY`` and doubles as the
    process exit status. ``short`` is the one-word status for the watch
    table. The single-check panel shows ``headline`` and, dimmed below it,
    ``detail`` with the reason or what to do, if there is one.
    """

    code: int
    short: str
    headline: str
    detail: str = ""


def judge(s: Sample) -> Verdict:  # noqa: PLR0911 one return per verdict keeps the priority order readable
    """Decide whether a reading shows a charging problem.

    The checks run from the most basic to the most specific, and the first
    match wins, so each verdict names the root cause rather than a symptom:
    a sagging voltage usually also drains the battery, but "sagging" is what
    points at the cable or port.

    - No charger connected is reported as on battery, not as a problem.
    - A charger with no input voltage is a problem, though it is normal for
      the first seconds after plugging in, before the controller refreshes.
    - Less than ``SAG_LIMIT`` of the negotiated voltage arriving means
      resistance in a contact or the cable.
    - The battery losing more than 100 mA while plugged in means the charger
      can't cover the load. The margin absorbs measurement noise, and a full
      battery is exempt because macOS lets it drift down before topping up.
    - A battery that isn't charging with a reason code from macOS is shown as
      paused but still counts as OK.
    - A full battery, or one above ``TAPER_FROM`` where macOS slows charging,
      is OK too, with a message saying why so little power arrives.

    This is a pure function of the sample, which keeps it testable without a
    Mac.
    """
    if not s.connected:
        return Verdict(ON_BATTERY, "battery", "On battery", "No charger connected")
    if not s.vin_mv:
        return Verdict(
            PROBLEM,
            "no power",
            "No power arriving",
            "A charger is connected but nothing arrives. Right after plugging in "
            "that's normal; check again in 30 s.",
        )
    if s.voltage_share is not None and s.voltage_share < SAG_LIMIT:
        return Verdict(
            PROBLEM,
            "sagging",
            f"Only {s.vin_mv / 1000:.1f} V of the {s.adapter_mv / 1000:.0f} V negotiated arrive",
            "Bad contact, port or cable",
        )
    if s.battery_ma < -100 and not s.full:
        return Verdict(
            PROBLEM,
            "draining",
            "Battery draining while plugged in",
            "The charger can't cover the load",
        )
    # A paused battery still reads a few mA either way, hence 50 rather than 0.
    if s.battery_ma <= 50 and not s.full and s.not_charging_reason:
        # Optimised charging and the charge limit land here too, so this is
        # informational only.
        return Verdict(
            OK,
            "paused",
            f"Not charging at {s.percent} %",
            f"macOS reason code {s.not_charging_reason}, e.g. optimised charging "
            "or the charge limit",
        )
    # Both cases leave the power bar mostly empty, which looks like a fault
    # unless the verdict says why.
    if s.full:
        return Verdict(OK, "full", "All good", "Battery full, the Mac only draws what it uses")
    if s.percent >= TAPER_FROM:
        return Verdict(
            OK,
            "tapering",
            "All good",
            f"Above {TAPER_FROM} % the Mac charges slower to spare the battery",
        )
    return Verdict(OK, "ok", "All good")


def signed_text(value: float, unit: str, decimals: int, plugged_in: bool) -> Text:
    """Format a signed value with an explicit sign, coloured by direction.

    Positive values are green. Negative ones turn red only while plugged in,
    because a draining battery is expected on battery power and only alarming
    when a charger should be covering the load.
    """
    style = "green" if value > 0 else "red" if value < 0 and plugged_in else ""
    return Text(f"{value:+.{decimals}f} {unit}", style=style)


def voltage_style(s: Sample) -> str:
    """Pick the colour for the arriving voltage: green when healthy, red when it sags."""
    share = s.voltage_share
    if share is None:
        return ""
    return "green" if share >= SAG_LIMIT else "bold red"


def power_split(s: Sample) -> list[tuple[str, float, str]]:
    """Split the charger's capacity into where the power goes, in watts.

    Returns ``(label, watts, style)`` segments that add up to the scale of
    the bar: the Mac's own load covered by the charger, power from the
    battery when the charger falls short, power charging the battery, and
    what's left unused. Segments that are zero are dropped.

    The scale is the negotiated wattage, or more if the Mac is using more
    than that (it then draws the difference from the battery). The system
    load macOS reports already includes the charger's conversion losses, so
    load plus battery power matches the arriving power closely.
    """
    load = max(s.load_mw / 1000, 0)
    charge = max(s.battery_w, 0)
    drain = max(-s.battery_w, 0) if s.connected else load
    scale = max(s.watts or 0, load + charge, 1)
    segments = [
        ("Mac", load - drain, "blue"),
        ("from battery", drain, "red"),
        ("Battery", charge, "green"),
    ]
    used = sum(w for _, w, _ in segments)
    segments.append(("unused", scale - used, "bright_black"))
    return [(label, w, style) for label, w, style in segments if w >= 0.05]


def power_bar(s: Sample) -> Group:
    """Draw ``power_split`` as a stacked bar with a legend underneath.

    Segment edges are rounded from the running total rather than per
    segment, so the bar is always exactly ``BAR_WIDTH`` cells wide. Unused
    capacity is drawn with a lighter shade so the used part stands out.
    """
    segments = power_split(s)
    scale = sum(w for _, w, _ in segments)
    bar, legend = Text(), Text()
    total, edge = 0.0, 0
    for label, watts, style in segments:
        total += watts
        next_edge = round(total / scale * BAR_WIDTH)
        bar.append(("░" if label == "unused" else "█") * (next_edge - edge), style=style)
        edge = next_edge
        if legend:
            legend.append("  ")
        legend.append("■ ", style=style)
        legend.append(f"{label} {watts:.0f} W", style="dim" if label == "unused" else "")
    return Group(bar, legend)


def health_text(h: Health) -> Text:
    """Render battery wear as one line: capacity, cycles and Apple's condition.

    Capacity is left out when it couldn't be determined, and the design cycle
    count only appears when the battery reports one. Anything other than a
    "Good" or "Normal" condition is highlighted.
    """
    text = Text()
    if h.max_capacity is not None:
        # Apple recommends service once capacity drops below 80 %.
        style = "green" if h.max_capacity >= 80 else "yellow"
        text.append(f"{h.max_capacity} %", style=f"bold {style}")
        text.append(" capacity  ")
    text.append(f"{h.cycles}")
    text.append(f" / {h.design_cycles} cycles  " if h.design_cycles else " cycles  ", style="dim")
    text.append(h.condition, style="green" if h.condition in ("Good", "Normal") else "yellow")
    return text


def negotiated_text(s: Sample) -> Text:
    """Render what the charger negotiated: watts, then volts × amps.

    Some chargers (and docks or displays passing power through) leave out
    the voltage, the current or even the wattage in ``AdapterDetails``, so
    each part is shown only when it was reported, and "unknown" when none was.
    """
    text = Text()
    if s.watts is not None:
        text.append(f"{s.watts} W", style="bold")
    if s.adapter_mv is not None and s.adapter_ma is not None:
        text.append(f"  {s.adapter_mv / 1000:.1f} V × {s.adapter_ma / 1000:.2f} A")
    elif s.adapter_mv is not None:
        text.append(f"  {s.adapter_mv / 1000:.1f} V")
    return text if text.plain else Text("unknown", style="dim")


def report(s: Sample, v: Verdict, h: Health) -> Panel:
    """Build the single-check panel: negotiated versus arriving power, battery and verdict.

    The negotiated and arriving rows and the power bar only appear when a
    charger is connected. The bar shows where the charger's capacity goes
    (see ``power_split``) and is rarely full, since the Mac only draws what it
    needs. The panel border takes the verdict's colour so the outcome reads
    at a glance, and its fixed width makes a long verdict wrap.
    """
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim", justify="right")
    grid.add_column()
    grid.add_row("Port", ", ".join(s.ports) or "-")
    if s.connected:
        grid.add_row(
            "Negotiated",
            negotiated_text(s),
        )
        arriving = Text.assemble(
            (f"{s.pin_mw / 1000:.1f} W", "bold"),
            "  ",
            (f"{s.vin_mv / 1000:.2f} V", voltage_style(s)),
            f" × {s.iin_ma / 1000:.2f} A",
        )
        if s.voltage_share is not None:
            arriving.append(f"  ({s.voltage_share:.0%} of the voltage)", style="dim")
        grid.add_row("Arriving", arriving)
    grid.add_row("System load", f"{s.load_mw / 1000:.1f} W")
    state = "full" if s.full else "charging" if s.charging else "not charging"
    battery = signed_text(s.battery_ma / 1000, "A", 2, s.connected)
    battery.append(f"  ({s.battery_w:+.1f} W)  ")
    battery.append(f"{s.percent} %", style="bold")
    battery.append(f"  {state}", style="dim")
    grid.add_row("Battery", battery)
    grid.add_row("Health", health_text(h))
    if s.connected:
        grid.add_row("", "")
        grid.add_row("Power", power_bar(s))

    verdict = [Text(f"{ICONS[v.code]} {v.headline}", style=STYLES[v.code])]
    if v.detail:
        # Indented past the icon so a wrapped detail lines up under the headline.
        verdict.append(Padding(Text(v.detail, style="dim"), (0, 0, 0, 3)))
    return Panel(
        Group(grid, Text(), *verdict),
        title="⚡ Charger",
        title_align="left",
        border_style=STYLES[v.code].removeprefix("bold "),
        box=box.ROUNDED,
        width=PANEL_WIDTH,
        padding=(1, 2),
    )


def watch(console: Console, interval: int) -> int:
    """Sample every ``interval`` seconds and list each change until Ctrl-C.

    Only samples that differ from the previous one become a row, because the
    battery controller refreshes every 20-30 s and most reads repeat. The
    caption still shows the time of the latest check, so the display doesn't
    look frozen while nothing changes. The history keeps as many rows as fit
    the terminal height at startup, at least five, and drops the oldest.

    Battery health is not shown here since it doesn't change while watching.
    Ctrl-C ends the loop cleanly and the exit status is always ``OK``: a
    watch session reports changes over time, not one verdict.
    """
    # Leave room for title, header and a possibly wrapped caption so Live never
    # has to crop; the height is read once, so resizing later doesn't adjust it.
    rows: deque[tuple[datetime, Sample, Verdict]] = deque(maxlen=max(console.height - 10, 5))
    last_check = datetime.now()

    def render() -> Table:
        """Rebuild the table from the current rows and the latest check time."""
        table = Table(
            box=box.SIMPLE_HEAD,
            title="⚡ Charger",
            title_justify="left",
            caption=(
                f"Checked {last_check:%H:%M:%S} · every {interval} s · repeats hidden, "
                "macOS refreshes every 20-30 s · Ctrl-C to stop"
            ),
            caption_justify="left",
        )
        for name in ("Time", "Port", "Agreed", "Volts", "Amps", "In", "Load", "Battery", "%", "Status"):
            justify = "left" if name in ("Time", "Port", "Status") else "right"
            table.add_column(name, justify=justify)
        for at, s, v in rows:
            table.add_row(
                f"{at:%H:%M:%S}",
                ", ".join(s.ports) or "-",
                f"{s.watts} W" if s.watts is not None else "-",
                Text(f"{s.vin_mv / 1000:.2f} V", style=voltage_style(s)),
                f"{s.iin_ma / 1000:.2f} A",
                f"{s.pin_mw / 1000:.1f} W",
                f"{s.load_mw / 1000:.0f} W",
                signed_text(s.battery_ma / 1000, "A", 2, s.connected),
                str(s.percent),
                Text(f"{ICONS[v.code]} {v.short}", style=STYLES[v.code]),
            )
        return table

    # Redraw only after each sample: nothing changes in between, and Live's
    # default 4 Hz auto refresh would just burn CPU.
    with Live(render(), console=console, auto_refresh=False) as live:
        try:
            while True:
                sample = Sample.read()
                # render() reads this through its closure, so the caption moves on
                # even when the sample is a repeat and no row is added.
                last_check = datetime.now()
                # The row time is when we noticed the change, which can trail
                # macOS's own refresh by up to one interval.
                if not rows or rows[-1][1] != sample:
                    rows.append((last_check, sample, judge(sample)))
                live.update(render(), refresh=True)
                time.sleep(interval)
        except KeyboardInterrupt:
            # Ctrl-C is the normal way out; Live leaves the last table on screen.
            pass
    return OK


def main() -> int:
    """Run the command line interface and return the process exit status.

    Without options it takes one sample, prints the report panel and returns
    the verdict's code, so scripts can act on the exit status. With
    ``--watch`` it hands over to ``watch``. The caller (``__main__`` or the
    console script entry point) passes the result to ``sys.exit``.
    """
    parser = argparse.ArgumentParser(
        description="Show what the charger negotiated over USB-C and what really arrives.",
        epilog="Exit status: 0 ok, 1 problem found, 2 on battery.",
    )
    parser.add_argument(
        "-w", "--watch", action="store_true", help="keep sampling and list every change until Ctrl-C"
    )
    parser.add_argument(
        "-i", "--interval", type=int, default=5, metavar="SECONDS", help="seconds between samples (default 5)"
    )
    args = parser.parse_args()
    console = Console()
    if args.watch:
        return watch(console, args.interval)
    sample = Sample.read()
    verdict = judge(sample)
    console.print()
    console.print(report(sample, verdict, Health.read()))
    return verdict.code

