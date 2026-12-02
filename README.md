# chargecheck

Shows what a USB-C charger negotiated with your Mac and how much power actually arrives.

The USB Power Delivery handshake runs over its own wire, so a worn port, a dirty contact or a broken cable can still negotiate 100 W while the power pins sag under load. macOS then says "charging" while only a few watts arrive and the battery drains. chargecheck puts the negotiated numbers next to the measured ones and says when they don't match.

```
╭─ ⚡ Charger ───────────────────────────────────────────────────────╮
│                                                                    │
│         Port  USB-C 3 (right)                                      │
│   Negotiated  100 W  20.0 V × 5.00 A                               │
│     Arriving  83.2 W  18.82 V × 4.42 A  (94% of the voltage)       │
│  System load  15.9 W                                               │
│      Battery  +5.56 A  (+67.1 W)  35 %  charging                   │
│       Health  86 % capacity  482 / 1000 cycles  Good               │
│                                                                    │
│        Power  ██████████████████████████████████████░░░░░░░░       │
│               ■ Mac 16 W  ■ Battery 67 W  ■ unused 17 W            │
│                                                                    │
│  ✅ All good                                                       │
│                                                                    │
╰────────────────────────────────────────────────────────────────────╯
```

## Install

macOS only, Python ≥ 3.15 (uv fetches it for `uvx` if needed). It reads `ioreg` and `system_profiler`, no admin rights needed.

```sh
uvx chargecheck            # run without installing
uv tool install chargecheck
pipx install chargecheck
```

## Usage

```sh
chargecheck                # check once
chargecheck --watch        # keep sampling, list every change until Ctrl-C
chargecheck -w -i 2        # sample every 2 seconds
```

| Option | Default | Effect |
|---|---|---|
| `-w`, `--watch` | off | Keep sampling and add a row whenever the reading changes. Repeats are hidden. |
| `-i`, `--interval SECONDS` | 5 | Seconds between samples in watch mode. |

The battery controller refreshes its numbers only every 20–30 s, so right after plugging in, or when switching ports, give it half a minute.

### Exit status

| Code | Meaning |
|---|---|
| `0` | All good, or charging paused on purpose (optimised charging, charge limit). |
| `1` | A problem: voltage sagging, battery draining while plugged in, or no power arriving. |
| `2` | On battery, no charger connected. |

## What it shows

- **Port:** the port with something plugged in. On the 14" and 16" MacBook Pro, USB-C 1 and 2 are on the left next to MagSafe, USB-C 3 on the right next to HDMI. macOS doesn't say so itself, chargecheck reads it off the port layout.
- **Negotiated:** what charger and Mac agreed on over USB-PD.
- **Arriving:** the voltage, current and power measured at the Mac's input, and the share of the negotiated voltage.
- **System load:** what the Mac uses right now.
- **Battery:** current and power into (+) or out of (−) the battery, charge level and state.
- **Health:** maximum capacity (yellow below 80 %, where Apple recommends service), cycle count against the cycles the battery was designed for, and Apple's own condition.
- **Power:** where the negotiated watts go: to the Mac itself (blue), into the battery (green), and what's left unused. When the charger falls short, the part of the Mac's load the battery has to cover shows in red. The bar is rarely full: the Mac only draws what it needs.

## What counts as a problem

- **Sagging:** less than 85 % of the negotiated voltage arrives. Resistance in a contact or the cable is eating the power. A healthy 5 m cable still delivers about 94 %.
- **Draining:** the battery loses more than 100 mA while plugged in and isn't full. The charger can't cover the load.
- **No power:** a charger is connected but nothing arrives. Normal for a few seconds after plugging in.

The battery not charging while the charger delivers is not a problem: optimised charging and the charge limit do that on purpose. chargecheck shows it as paused, with macOS's reason code.

Little power arriving near full is not a problem either. From about 80 % macOS lowers the charging current to spare the battery, and a full battery only draws what the Mac uses, so the bar stays mostly empty. chargecheck says so in the verdict ("tapering" or "full" in the watch table).

## Development

```sh
just run                  # check once from the repo
just watch                # watch mode
just test                 # pytest
just lint                 # ruff with all rules (config in pyproject.toml)
just build                # sdist and wheel into dist/
```

Releases go out through GitHub Actions: `git tag v0.1.0 && git push --tags` runs ruff and the tests and publishes to PyPI with Trusted Publishing. The tag has to match the version in `pyproject.toml`.

## License

MIT
