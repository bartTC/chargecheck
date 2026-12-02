# Changelog

All notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-02

First release.

### Added

- Shows what the charger negotiated over USB-C (watts, volts, amps) next to what actually arrives at the Mac, with a bar for the share of the negotiated power.
- Flags a sagging voltage (below 85 % of the negotiated one), a battery draining while plugged in, and a charger that is connected but delivers nothing.
- Port in use, labelled left or right on the 14" and 16" MacBook Pro.
- System load, battery current and power, charge level and state.
- Battery health: maximum capacity, cycle count against the design cycles and Apple's own condition.
- `--watch` keeps sampling and lists every change until Ctrl-C, `--interval` sets the seconds between samples.
- Exit status 0 ok, 1 problem found, 2 on battery, for scripts.

[Unreleased]: https://github.com/bartTC/chargecheck/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/bartTC/chargecheck/releases/tag/v0.1.0
