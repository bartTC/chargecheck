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
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

OK, PROBLEM, ON_BATTERY = 0, 1, 2
STYLES = {OK: "green", PROBLEM: "bold red", ON_BATTERY: "yellow"}
ICONS = {OK: "✅", PROBLEM: "❌", ON_BATTERY: "🔋"}

# Below this share of the negotiated voltage, resistance in the contact or
# cable is eating the power. A healthy 5 m cable still delivers about 94 %.
SAG_LIMIT = 0.85


def ioreg(*args: str) -> list[dict]:
    out = subprocess.run(["ioreg", "-a", *args], capture_output=True, check=True).stdout
    return plistlib.loads(out) if out.strip() else []


def signed(value: int | None) -> int | None:
    # ioreg hands negative values (a draining battery) over as unsigned 64-bit.
    if value is not None and value >= 2**63:
        return value - 2**64
    return value


def active_ports() -> tuple[str, ...]:
    """Ports with something plugged in, labelled with their side where known.

    On the 14"/16" MacBook Pro (MagSafe plus three USB-C) USB-C 1 and 2 sit on
    the left next to MagSafe, USB-C 3 on the right next to HDMI. macOS doesn't
    say so itself; this is read off the port layout.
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
    """One reading. Frozen so watch mode can skip repeats by comparing samples."""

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
            percent=battery.get("CurrentCapacity", 0),
            charging=bool(battery.get("IsCharging")),
            full=bool(battery.get("FullyCharged")),
            not_charging_reason=battery.get("ChargerData", {}).get("NotChargingReason", 0),
            ports=active_ports(),
        )

    @property
    def voltage_share(self) -> float | None:
        if not self.adapter_mv or not self.connected:
            return None
        return self.vin_mv / self.adapter_mv

    @property
    def battery_w(self) -> float:
        return self.battery_ma * self.battery_mv / 1_000_000


@dataclass(frozen=True)
class Health:
    """Battery wear. Kept out of Sample since it doesn't change while watching."""

    max_capacity: int | None
    cycles: int
    design_cycles: int | None
    condition: str

    @classmethod
    def read(cls) -> Health:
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
    code: int
    short: str
    message: str


def judge(s: Sample) -> Verdict:
    if not s.connected:
        return Verdict(ON_BATTERY, "battery", "On battery, no charger connected")
    if not s.vin_mv:
        return Verdict(
            PROBLEM,
            "no power",
            "Charger connected but no power arriving. Right after plugging in "
            "that's normal; check again in 30 s.",
        )
    if s.voltage_share is not None and s.voltage_share < SAG_LIMIT:
        return Verdict(
            PROBLEM,
            "sagging",
            f"Only {s.vin_mv / 1000:.1f} V of the {s.adapter_mv / 1000:.0f} V negotiated "
            "arrive: bad contact, port or cable",
        )
    if s.battery_ma < -100 and not s.full:
        return Verdict(
            PROBLEM, "draining", "Battery draining while plugged in: the charger can't cover the load"
        )
    if s.battery_ma <= 50 and not s.full and s.not_charging_reason:
        # Optimised charging and the charge limit land here too, so this is
        # informational only.
        return Verdict(
            OK,
            "paused",
            f"Not charging at {s.percent} % (reason code {s.not_charging_reason}), "
            "e.g. optimised charging or the charge limit",
        )
    return Verdict(OK, "ok", "All good")


def signed_text(value: float, unit: str, decimals: int, plugged_in: bool) -> Text:
    style = "green" if value > 0 else "red" if value < 0 and plugged_in else ""
    return Text(f"{value:+.{decimals}f} {unit}", style=style)


def voltage_style(s: Sample) -> str:
    share = s.voltage_share
    if share is None:
        return ""
    return "green" if share >= SAG_LIMIT else "bold red"


def health_text(h: Health) -> Text:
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


def report(s: Sample, v: Verdict, h: Health) -> Panel:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim", justify="right")
    grid.add_column()
    grid.add_row("Port", ", ".join(s.ports) or "-")
    if s.connected:
        grid.add_row(
            "Negotiated",
            Text.assemble(
                (f"{s.watts} W", "bold"),
                f"  {s.adapter_mv / 1000:.1f} V × {s.adapter_ma / 1000:.2f} A",
            ),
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
        bar_style = "green" if v.code == OK else "red"
        grid.add_row(
            "",
            ProgressBar(
                total=s.watts or 1,
                completed=s.pin_mw / 1000,
                width=40,
                complete_style=bar_style,
                finished_style=bar_style,
            ),
        )
    grid.add_row("System load", f"{s.load_mw / 1000:.1f} W")
    state = "full" if s.full else "charging" if s.charging else "not charging"
    battery = signed_text(s.battery_ma / 1000, "A", 2, s.connected)
    battery.append(f"  ({s.battery_w:+.1f} W)  ")
    battery.append(f"{s.percent} %", style="bold")
    battery.append(f"  {state}", style="dim")
    grid.add_row("Battery", battery)
    grid.add_row("Health", health_text(h))

    verdict = Text(f"{ICONS[v.code]} {v.message}", style=STYLES[v.code])
    return Panel(
        Group(grid, Text(), verdict),
        title="⚡ Charger",
        title_align="left",
        border_style=STYLES[v.code].removeprefix("bold "),
        box=box.ROUNDED,
        expand=False,
        padding=(1, 2),
    )


def watch(console: Console, interval: int) -> int:
    rows: deque[tuple[datetime, Sample, Verdict]] = deque(maxlen=max(console.height - 10, 5))
    last_check = datetime.now()

    def render() -> Table:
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
                f"{s.watts} W" if s.connected else "-",
                Text(f"{s.vin_mv / 1000:.2f} V", style=voltage_style(s)),
                f"{s.iin_ma / 1000:.2f} A",
                f"{s.pin_mw / 1000:.1f} W",
                f"{s.load_mw / 1000:.0f} W",
                signed_text(s.battery_ma / 1000, "A", 2, s.connected),
                str(s.percent),
                Text(f"{ICONS[v.code]} {v.short}", style=STYLES[v.code]),
            )
        return table

    with Live(render(), console=console, auto_refresh=False) as live:
        try:
            while True:
                sample = Sample.read()
                last_check = datetime.now()
                if not rows or rows[-1][1] != sample:
                    rows.append((last_check, sample, judge(sample)))
                live.update(render(), refresh=True)
                time.sleep(interval)
        except KeyboardInterrupt:
            pass
    return OK


def main() -> int:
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

